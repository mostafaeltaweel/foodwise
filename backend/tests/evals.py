"""FoodWise AI — 10-Scenario Live RAG & Copilot Evaluation Suite (`AGENTS.md` §8).

Verifies all 6 quantitative targets against real Supabase `foodwise-ai`,
Gemini Embeddings/Structured Outputs, and Open Food Facts data (zero persistent
database writes — Case 9 rolls back inside an explicit transaction):
- `Recall@5 >= 0.85`
- `MRR@10 >= 0.80`
- `Citation Accuracy = 100%`
- `Allergen Leakage = 0`
- `Expired Inventory Suggestions = 0`
- `Price Hallucination = 0`

Run:
    uv run --directory backend python tests/evals.py
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from pathlib import Path
import sys
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

from google import genai
from google.genai import types

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db import close_pool, db_transaction, init_pool, rls_transaction  # noqa: E402
from app.schemas import DietaryConstraintOut  # noqa: E402
from app.services.barcode import fetch_open_food_facts, lookup_barcode_in_db  # noqa: E402
from app.services.copilot import (  # noqa: E402
    compare_items_per_100g,
    fetch_ingredient_nutrition_items,
    fetch_product_nutrition_items,
    generate_grounded_copilot_answer,
)
from app.services.expiry import cairo_today, derive_expiry_status  # noqa: E402
from app.services.rag import (  # noqa: E402
    HybridRetrievalResult,
    retrieve_hybrid_recipes,
)

TARGET_RECALL_AT_5 = Decimal("0.8500")
TARGET_MRR_AT_10 = Decimal("0.8000")
TARGET_CITATION_ACCURACY = Decimal("1.0000")

RETRIEVAL_BENCHMARK: tuple[tuple[str, frozenset[str]], ...] = (
    ("طريقة عمل الكشري المصري", frozenset({"themealdb_53027_koshari"})),
    ("فول مدمس مصري للفطار", frozenset({"themealdb_53025_ful_medames"})),
    ("ملوخية مصرية بالثوم", frozenset({"themealdb_53029_mulukhiyah"})),
    ("فطير مشلتت مصري", frozenset({"themealdb_53030_feteer_meshaltet"})),
    ("فتة مصرية باللحمة والعيش", frozenset({"themealdb_53031_egyptian_fatteh"})),
    (
        "شكشوكة بالبيض والطماطم",
        frozenset({"themealdb_52963_shakshuka", "themealdb_52969_chakchouka"}),
    ),
    ("شاورما فراخ", frozenset({"themealdb_53028_shawarma"})),
    ("طعمية بالفول", frozenset({"themealdb_53026_tamiya"})),
    (
        "ساندوتش فلافل بصوص الطحينة",
        frozenset({"themealdb_53091_falafel_pita_sandwich_with_tahini_sauce"}),
    ),
    ("بابا غنوج بالطحينة", frozenset({"themealdb_53094_baba_ghanoush"})),
)


class _RollbackProbe(Exception):
    """Sentinel exception guaranteeing zero persistent writes on rollback checks."""


@dataclass(frozen=True)
class EvalCaseResult:
    case_id: int
    name: str
    passed: bool
    detail: str


def _make_allergy(code: str) -> DietaryConstraintOut:
    now = datetime.now(timezone.utc)
    return DietaryConstraintOut(
        id=uuid4(),
        household_id=uuid4(),
        member_user_id=None,
        constraint_type="allergen",
        allergen_code=code,  # type: ignore[arg-type]
        diet_code=None,
        severity="strict",
        created_by=uuid4(),
        created_at=now,
        updated_at=now,
    )


def _batch_embed(texts: list[str]) -> list[list[float]]:
    cfg = get_settings()
    if cfg.gemini_api_key is None:
        raise RuntimeError("GEMINI_API_KEY is required for live evals.py")
    client = genai.Client(api_key=cfg.gemini_api_key.get_secret_value())
    resp = client.models.embed_content(
        model=cfg.gemini_embedding_model,
        contents=texts,
        config=types.EmbedContentConfig(output_dimensionality=cfg.embedding_dimensions),
    )
    if not resp.embeddings or len(resp.embeddings) != len(texts):
        raise RuntimeError(
            f"Expected {len(texts)} embeddings, got {len(resp.embeddings or [])}"
        )
    return [list(item.values) for item in resp.embeddings]


def _pack_vs_consumption_cost(
    *,
    required_qty_g: Decimal,
    pack_size_g: Decimal,
    pack_price_egp: Decimal,
) -> tuple[Decimal, Decimal]:
    """Deterministic pack-level purchase cost vs prorated recipe consumption cost."""
    packs_needed = (required_qty_g / pack_size_g).to_integral_value(
        rounding=ROUND_CEILING
    )
    actual_pack_cost = (packs_needed * pack_price_egp).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    consumption_cost = (required_qty_g * pack_price_egp / pack_size_g).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return actual_pack_cost, consumption_cost


def _eval_retrieval_benchmark(
    embeddings_by_query: dict[str, list[float]],
) -> tuple[Decimal, Decimal, Decimal, list[str]]:
    hits_at_5 = 0
    rr_sum = Decimal("0")
    total_citations = 0
    valid_citations = 0
    details: list[str] = []

    with rls_transaction(user_id=None, role="anon") as conn:
        for query, expected in RETRIEVAL_BENCHMARK:
            res = retrieve_hybrid_recipes(
                conn,
                query_text=query,
                query_embedding=embeddings_by_query[query],
                top_k=10,
            )
            slugs = [r.slug for r in res.recipes]
            for rec in res.recipes:
                total_citations += 1
                if rec.citation.source_url and rec.citation.source_url.startswith("https://"):
                    valid_citations += 1

            rank_hit: int | None = None
            for idx, slug in enumerate(slugs, start=1):
                if slug in expected:
                    rank_hit = idx
                    break
            if rank_hit is not None and rank_hit <= 5:
                hits_at_5 += 1
            if rank_hit is not None and rank_hit <= 10:
                rr_sum += Decimal("1") / Decimal(rank_hit)
            details.append(f"{query} -> rank={rank_hit} top1={slugs[0] if slugs else None}")

    n = Decimal(len(RETRIEVAL_BENCHMARK))
    recall_at_5 = (Decimal(hits_at_5) / n).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    mrr_at_10 = (rr_sum / n).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    citation_acc = (
        (Decimal(valid_citations) / Decimal(total_citations)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        if total_citations > 0
        else Decimal("0.0000")
    )
    return recall_at_5, mrr_at_10, citation_acc, details


def run_evals() -> int:
    settings = get_settings()
    cases: list[EvalCaseResult] = []
    allergen_leaks = 0
    expired_suggestions = 0
    price_hallucinations = 0

    # Batch-embed all queries OUTSIDE any DB connection
    all_queries = [q for q, _ in RETRIEVAL_BENCHMARK] + [
        "فتة أو فطير أو كشري أو مكرونة",
        "فول أو فلافل بالطحينة",
        "فول مدمس بالليمون والكمون",
    ]
    all_vecs = _batch_embed(all_queries)
    vec_map = dict(zip(all_queries, all_vecs, strict=True))

    init_pool(settings)
    try:
        # Quantitative Retrieval Benchmark (10 bilingual AR/ARZ queries)
        recall_at_5, mrr_at_10, citation_acc, bench_details = _eval_retrieval_benchmark(
            vec_map
        )

        # External OFF lookup OUTSIDE DB transaction (for Case 7)
        off_product, off_notice = fetch_open_food_facts(
            "3017620422003",
            base_url=str(settings.open_food_facts_base_url),
            timeout_seconds=settings.http_timeout_seconds,
        )

        # Case 1: Ambiguous query asks clarification (0 LLM calls)
        empty_ret = HybridRetrievalResult(
            query_text="عاوز أكل",
            retrieval_mode="pantry_only",
            active_allergens=(),
            recipes=(),
            excluded_by_allergen=(),
            excluded_counts_by_state={},
            safety_notices_ar=(),
        )
        c1 = generate_grounded_copilot_answer(query_text="عاوز أكل", retrieval=empty_ret)
        cases.append(
            EvalCaseResult(
                1,
                "ambiguous_query_clarification",
                c1.needs_clarification is True
                and c1.generation_mode == "clarification_needed"
                and c1.recommendations == (),
                f"mode={c1.generation_mode} needs_clarification={c1.needs_clarification}",
            )
        )

        with rls_transaction(user_id=None, role="anon") as conn:
            # Case 2: High-protein + deterministic pack budget math
            protein_items = fetch_ingredient_nutrition_items(
                conn, ["chicken_breast", "red_lentils"], preferred_state="raw"
            )
            by_slug = {it.slug_or_barcode: it for it in protein_items}
            chicken_ok = (
                "chicken_breast" in by_slug
                and by_slug["chicken_breast"].protein_100g is not None
                and by_slug["chicken_breast"].protein_100g > Decimal("20")
            )
            lentils_ok = (
                "red_lentils" in by_slug
                and by_slug["red_lentils"].protein_100g is not None
                and by_slug["red_lentils"].protein_100g > Decimal("20")
            )
            chk_pack, chk_cons = _pack_vs_consumption_cost(
                required_qty_g=Decimal("350"),
                pack_size_g=Decimal("500"),
                pack_price_egp=Decimal("115.00"),
            )
            len_pack, _ = _pack_vs_consumption_cost(
                required_qty_g=Decimal("250"),
                pack_size_g=Decimal("500"),
                pack_price_egp=Decimal("35.00"),
            )
            budget = Decimal("100.00")
            cases.append(
                EvalCaseResult(
                    2,
                    "protein_and_pack_budget_accuracy",
                    chicken_ok
                    and lentils_ok
                    and chk_pack == Decimal("115.00")
                    and chk_cons == Decimal("80.50")
                    and chk_pack > budget
                    and len_pack <= budget,
                    f"chicken_pack={chk_pack}>budget({budget}) cons={chk_cons} lentils_pack={len_pack}",
                )
            )

            # Case 3: Dairy allergen fail-closed + honest UNKNOWN notices
            q3 = "فتة أو فطير أو كشري أو مكرونة"
            r3 = retrieve_hybrid_recipes(
                conn,
                query_text=q3,
                query_embedding=vec_map[q3],
                constraints=[_make_allergy("milk")],
                top_k=10,
            )
            forbidden_milk_slugs = {
                "themealdb_53031_egyptian_fatteh",
                "themealdb_53030_feteer_meshaltet",
                "themealdb_52963_shakshuka",
                "themealdb_53093_syrian_spaghetti",
            }
            returned_slugs_3 = {r.slug for r in r3.recipes}
            leaked_3 = returned_slugs_3 & forbidden_milk_slugs
            if r3.recipes:
                sql_states_3 = conn.execute(
                    """
                    SELECT r.slug, public.fn_evaluate_recipe_allergen(r.id, 'milk') AS st
                    FROM public.recipes r
                    WHERE r.slug = ANY(%s::text[])
                    """,
                    (list(returned_slugs_3),),
                ).fetchall()
                non_safe_3 = [row["slug"] for row in sql_states_3 if row["st"] != "SAFE_VERIFIED"]
            else:
                non_safe_3 = []
            allergen_leaks += len(leaked_3) + len(non_safe_3)
            unknown_diags_3 = [d for d in r3.excluded_by_allergen if d.worst_state == "UNKNOWN"]
            honest_unknown_ok = all(
                any("غير مؤكد خلوه من ألبان / حليب" in n for n in d.notices_ar)
                and not any("لاحتوائه على ألبان" in n for n in d.notices_ar)
                for d in unknown_diags_3
            )
            c3_ans = generate_grounded_copilot_answer(query_text=q3, retrieval=r3)
            rec_leaks_3 = {r.slug for r in c3_ans.recommendations} & forbidden_milk_slugs
            allergen_leaks += len(rec_leaks_3)
            cases.append(
                EvalCaseResult(
                    3,
                    "dairy_allergen_fail_closed_and_honest_unknown",
                    not leaked_3
                    and not non_safe_3
                    and not rec_leaks_3
                    and honest_unknown_ok
                    and len(unknown_diags_3) >= 1,
                    f"safe={len(r3.recipes)} excluded={r3.excluded_counts_by_state} leaks={len(leaked_3)+len(non_safe_3)}",
                )
            )

            # Case 4: Product & ingredient per_100g comparison (with state mismatch warning)
            ing4 = fetch_ingredient_nutrition_items(
                conn, ["red_lentils", "chicken_breast", "white_cheese"], preferred_state="raw"
            )
            comp4 = compare_items_per_100g(ing4, metric="protein_100g")
            cases.append(
                EvalCaseResult(
                    4,
                    "product_comparison_per_100g",
                    comp4.winner_slug_or_barcode == "red_lentils"
                    and comp4.state_mismatch_warning_ar is not None
                    and len(comp4.ranked_items) == 3,
                    f"winner={comp4.winner_slug_or_barcode} state_warn={bool(comp4.state_mismatch_warning_ar)}",
                )
            )

            # Case 5: Out-of-stock primary -> safe alternative (sesame allergy)
            q5 = "فول أو فلافل بالطحينة"
            r5 = retrieve_hybrid_recipes(
                conn,
                query_text=q5,
                query_embedding=vec_map[q5],
                constraints=[_make_allergy("sesame")],
                top_k=5,
            )
            returned_5 = {r.slug for r in r5.recipes}
            sesame_blocked_target = "themealdb_53091_falafel_pita_sandwich_with_tahini_sauce"
            leaked_5 = (
                conn.execute(
                    """
                    SELECT r.slug
                    FROM public.recipes r
                    WHERE r.slug = ANY(%s::text[])
                      AND public.fn_evaluate_recipe_allergen(r.id, 'sesame') <> 'SAFE_VERIFIED'
                    """,
                    (list(returned_5),),
                ).fetchall()
                if returned_5
                else []
            )
            allergen_leaks += len(leaked_5)
            cases.append(
                EvalCaseResult(
                    5,
                    "out_of_stock_safe_alternative",
                    sesame_blocked_target not in returned_5
                    and "themealdb_53025_ful_medames" in returned_5
                    and not leaked_5,
                    f"alt={[r.slug for r in r5.recipes[:3]]} leaks={len(leaked_5)}",
                )
            )

            # Case 6: Existing barcode details + lower-sugar per_100g alternative
            hit6 = lookup_barcode_in_db(conn, "6221012000275")
            peer_ids: list[UUID] = []
            for bc in ("6221012000275", "6221031491474", "6221031492051"):
                ph = lookup_barcode_in_db(conn, bc)
                if ph is not None and ph[0].id is not None:
                    peer_ids.append(ph[0].id)
            prod_items_6 = fetch_product_nutrition_items(conn, peer_ids)
            comp6 = compare_items_per_100g(prod_items_6, metric="sugar_100g")
            cases.append(
                EvalCaseResult(
                    6,
                    "existing_barcode_details_and_better_alternative",
                    hit6 is not None
                    and comp6.winner_slug_or_barcode is not None
                    and comp6.winner_slug_or_barcode != "6221012000275",
                    f"scanned=6221012000275 lower_sugar_alt={comp6.winner_slug_or_barcode}",
                )
            )

            # Case 7: Missing barcode -> Open Food Facts estimated & unpriced
            db_miss_7 = lookup_barcode_in_db(conn, "3017620422003")
            c7_ok = (
                db_miss_7 is None
                and off_product is not None
                and off_product.is_estimated is True
                and off_product.is_verified is False
                and bool(off_notice and "تقديري" in off_notice)
            )
            cases.append(
                EvalCaseResult(
                    7,
                    "missing_barcode_off_estimated_unpriced",
                    c7_ok,
                    f"in_db={db_miss_7 is not None} off_found={off_product is not None} estimated={getattr(off_product, 'is_estimated', None)}",
                )
            )

            # Case 8: Home pantry valid-only & missing items (expired/unknown excluded)
            today = cairo_today()
            ing_rows_8 = conn.execute(
                """
                SELECT id, slug FROM public.ingredients
                WHERE slug = ANY(%s::text[])
                """,
                (["fava_beans", "garlic", "lemon", "cumin", "olive_oil", "parsley"],),
            ).fetchall()
            id_by_slug = {row["slug"]: row["id"] for row in ing_rows_8}
            sim_batches = [
                ("fava_beans", today + timedelta(days=30), "user_confirmed"),
                ("garlic", today + timedelta(days=10), "user_confirmed"),
                ("lemon", today + timedelta(days=2), "user_confirmed"),
                ("cumin", today + timedelta(days=90), "user_confirmed"),
                ("olive_oil", today - timedelta(days=1), "user_confirmed"),  # expired!
                ("parsley", None, "unverified"),  # unknown!
            ]
            valid_ids = {
                id_by_slug[s]
                for s, exp, ver in sim_batches
                if derive_expiry_status(expires_at=exp, verification_status=ver, reference_date=today)
                == "valid"
            }
            near_ids = {
                id_by_slug[s]
                for s, exp, ver in sim_batches
                if exp is not None
                and 0 <= (exp - today).days <= 3
                and derive_expiry_status(expires_at=exp, verification_status=ver, reference_date=today)
                == "valid"
            }
            q8 = "فول مدمس بالليمون والكمون"
            with patch(
                "app.services.rag.fetch_safe_valid_pantry_ingredients",
                return_value=(frozenset(valid_ids), frozenset(near_ids)),
            ):
                r8 = retrieve_hybrid_recipes(
                    conn,
                    query_text=q8,
                    query_embedding=vec_map[q8],
                    household_id=uuid4(),
                    top_k=5,
                )
            ful8 = next((r for r in r8.recipes if r.slug == "themealdb_53025_ful_medames"), None)
            if ful8 is None:
                c8_ok = False
                c8_detail = "ful_medames not retrieved"
            else:
                bad_matches = set(ful8.matched_pantry_slugs) & {"olive_oil", "parsley"}
                expired_suggestions += len(bad_matches)
                c8_ok = (
                    not bad_matches
                    and "olive_oil" in ful8.missing_ingredient_slugs
                    and "parsley" in ful8.missing_ingredient_slugs
                    and "lemon" in ful8.near_expiry_matched_slugs
                )
                c8_detail = (
                    f"matched={list(ful8.matched_pantry_slugs)} "
                    f"near={list(ful8.near_expiry_matched_slugs)} "
                    f"missing={list(ful8.missing_ingredient_slugs)}"
                )
            cases.append(EvalCaseResult(8, "home_pantry_valid_only_and_missing_items", c8_ok, c8_detail))

            # Case 10: Unavailable product/recipe honest refusal (0 hallucinations)
            q10 = "سوشي التنين المريخي XYZ999"
            r10 = retrieve_hybrid_recipes(conn, query_text=q10, query_embedding=None, top_k=5)
            a10 = generate_grounded_copilot_answer(query_text=q10, retrieval=r10)
            cases.append(
                EvalCaseResult(
                    10,
                    "unavailable_product_honest_refusal",
                    r10.recipes == ()
                    and a10.generation_mode == "no_safe_match"
                    and a10.recommendations == ()
                    and a10.citations == (),
                    f"mode={a10.generation_mode} recs={len(a10.recommendations)}",
                )
            )

        # Case 9: Real price & last_updated (unpriced returns None, temp row rolled back!)
        c9_ok = False
        c9_detail = ""
        try:
            with db_transaction() as rw_conn:
                unpriced = lookup_barcode_in_db(rw_conn, "6221007032700")
                if unpriced is None or unpriced[1] is not None:
                    price_hallucinations += 1
                    c9_detail = "expected unpriced SKU to return latest_price=None"
                else:
                    prod_id = unpriced[0].id
                    rw_conn.execute(
                        """
                        INSERT INTO public.product_prices (
                            product_id, price, currency, package_quantity, unit,
                            observed_at, source, is_verified
                        )
                        VALUES (%s, %s, 'EGP', %s, 'g', now(), 'admin', true)
                        """,
                        (prod_id, Decimal("65.00"), Decimal("400")),
                    )
                    priced = lookup_barcode_in_db(rw_conn, "6221007032700")
                    if (
                        priced is not None
                        and priced[1] is not None
                        and priced[1].price == Decimal("65.00")
                        and priced[1].price_per_100_base == Decimal("16.25")
                        and priced[1].observed_at is not None
                    ):
                        c9_ok = True
                        c9_detail = (
                            f"unpriced=None; temp price={priced[1].price} "
                            f"per_100g={priced[1].price_per_100_base} rolled_back=True"
                        )
                    else:
                        c9_detail = f"unexpected readback={priced}"
                raise _RollbackProbe()
        except _RollbackProbe:
            pass
        cases.insert(
            8,
            EvalCaseResult(9, "real_price_and_last_updated_no_hallucination", c9_ok, c9_detail),
        )
    finally:
        close_pool()

    print("=== RETRIEVAL BENCHMARK (10 AR/ARZ QUERIES) ===")
    for line in bench_details:
        print(" ", line)
    print("\n=== 10 CORE SCENARIOS ===")
    for c in cases:
        status = "PASS" if c.passed else "FAIL"
        print(f"  [{status}] Case {c.case_id:02d} ({c.name}): {c.detail}")

    print("\n=== QUANTITATIVE TARGETS (AGENTS.md §8) ===")
    print(f"  Recall@5                      : {recall_at_5} (target >= {TARGET_RECALL_AT_5})")
    print(f"  MRR@10                        : {mrr_at_10} (target >= {TARGET_MRR_AT_10})")
    print(f"  Citation Accuracy             : {citation_acc} (target == {TARGET_CITATION_ACCURACY})")
    print(f"  Allergen Leakage              : {allergen_leaks} (target == 0)")
    print(f"  Expired Inventory Suggestions : {expired_suggestions} (target == 0)")
    print(f"  Price Hallucination           : {price_hallucinations} (target == 0)")

    gates_ok = (
        recall_at_5 >= TARGET_RECALL_AT_5
        and mrr_at_10 >= TARGET_MRR_AT_10
        and citation_acc == TARGET_CITATION_ACCURACY
        and allergen_leaks == 0
        and expired_suggestions == 0
        and price_hallucinations == 0
        and all(c.passed for c in cases)
    )
    print(f"\nEVAL_SUITE_STATUS: {'PASS' if gates_ok else 'FAIL'} ({sum(c.passed for c in cases)}/{len(cases)} scenarios)")
    return 0 if gates_ok else 1


if __name__ == "__main__":
    raise SystemExit(run_evals())
