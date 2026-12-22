"""Real-data ETL: Ingest attributed recipes from TheMealDB API + Gemini 768-dim embeddings.

Enforces `AGENTS.md` §5 & §6:
- Zero synthetic recipes, images, instructions, or guessed gram conversions.
- Stores raw fetched meals in `data/raw/themealdb_recipes.json` (SHA-256 checksum)
  and caches embeddings in `data/raw/themealdb_embeddings.json`.
- Registers provenance in `public.data_sources` (`source_name='themealdb'`).
- Never drops an ingredient from allergen safety: unverified household measures
  (`cup`, `tbsp`, `tsp`, `to taste`, `pinch`) are preserved with an explicit
  `[UNVERIFIED_UNIT]` prefix on `display_note` so SQL fail-closed allergen checks
  see 100% of required ingredients while cost/deduction engines block unverified math.
- Uses `Decimal` exclusively (never `float`) for parsed quantities.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

from google import genai
from google.genai import types
import httpx
import psycopg
from psycopg.rows import dict_row

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.services.barcode import USER_AGENT  # noqa: E402

THEMEALDB_BASE = "https://www.themealdb.com/api/json/v1/1"
RECIPES_RAW_PATH = ROOT_DIR / "data" / "raw" / "themealdb_recipes.json"
EMBEDDINGS_CACHE_PATH = ROOT_DIR / "data" / "raw" / "themealdb_embeddings.json"
SOURCE_NAME = "themealdb"
SOURCE_LICENSE = "TheMealDB Public API (free tier; non-commercial review required)"
DEFAULT_AREAS = ("Egyptian", "Lebanese", "Syrian", "Moroccan", "Tunisian", "Turkish", "Italian")
UNVERIFIED_PREFIX = "[UNVERIFIED_UNIT] "

_QTY_QUANT = Decimal("0.001")
_MIN_QTY = Decimal("0.001")
_EMBED_BATCH_SIZE = 15

# Authentic Arabic names ONLY for the 8 Egyptian classics on TheMealDB
_EGYPTIAN_ARABIC_TITLES: dict[str, str] = {
    "Egyptian Fatteh": "فتة مصرية",
    "Feteer Meshaltet": "فطير مشلتت",
    "Ful Medames": "فول مدمس",
    "Koshari": "كشري مصري",
    "Mulukhiyah": "ملوخية",
    "Shakshuka": "شكشوكة",
    "Shawarma": "شاورما",
    "Tamiya": "طعمية",
}

# Exact mapping of common TheMealDB ingredient strings -> existing 20 canonical slugs
_CANONICAL_SLUG_MAP: dict[str, str] = {
    "chicken": "chicken_breast",
    "chicken breast": "chicken_breast",
    "chicken breasts": "chicken_breast",
    "boneless skinless chicken breasts": "chicken_breast",
    "beef": "ground_beef",
    "ground beef": "ground_beef",
    "minced beef": "ground_beef",
    "egg": "eggs",
    "eggs": "eggs",
    "milk": "milk_whole",
    "whole milk": "milk_whole",
    "yogurt": "yogurt_plain",
    "greek yogurt": "yogurt_plain",
    "plain yogurt": "yogurt_plain",
    "feta": "white_cheese",
    "feta cheese": "white_cheese",
    "white cheese": "white_cheese",
    "butter": "butter",
    "ghee": "butter",
    "rice": "white_rice",
    "white rice": "white_rice",
    "basmati rice": "white_rice",
    "brown lentils": "red_lentils",
    "red lentils": "red_lentils",
    "lentils": "red_lentils",
    "chickpeas": "chickpeas",
    "garbanzo beans": "chickpeas",
    "fava beans": "fava_beans",
    "broad beans": "fava_beans",
    "flour": "wheat_flour",
    "plain flour": "wheat_flour",
    "all purpose flour": "wheat_flour",
    "all-purpose flour": "wheat_flour",
    "pasta": "pasta_dry",
    "macaroni": "pasta_dry",
    "spaghetti": "pasta_dry",
    "pita bread": "baladi_bread",
    "pitta bread": "baladi_bread",
    "baladi bread": "baladi_bread",
    "flatbread": "baladi_bread",
    "tahini": "tahini",
    "olive oil": "olive_oil",
    "extra virgin olive oil": "olive_oil",
    "tomato": "tomato",
    "tomatoes": "tomato",
    "chopped tomatoes": "tomato",
    "onion": "onion",
    "onions": "onion",
    "red onion": "onion",
    "yellow onion": "onion",
    "garlic": "garlic",
    "garlic clove": "garlic",
    "garlic cloves": "garlic",
    "minced garlic": "garlic",
    "potato": "potato",
    "potatoes": "potato",
}

_UNICODE_FRACTIONS = {
    "½": " 1/2 ",
    "¼": " 1/4 ",
    "¾": " 3/4 ",
    "⅓": " 1/3 ",
    "⅔": " 2/3 ",
    "⅛": " 1/8 ",
}

# Exact universal mass/volume conversions (never guesses cup/tbsp/tsp grams)
_EXACT_MASS_TO_G: dict[str, Decimal] = {
    "g": Decimal("1"),
    "gram": Decimal("1"),
    "grams": Decimal("1"),
    "kg": Decimal("1000"),
    "kilogram": Decimal("1000"),
    "lb": Decimal("453.592"),
    "lbs": Decimal("453.592"),
    "pound": Decimal("453.592"),
    "oz": Decimal("28.3495"),
    "ounce": Decimal("28.3495"),
    "ounces": Decimal("28.3495"),
}
_EXACT_VOL_TO_ML: dict[str, Decimal] = {
    "ml": Decimal("1"),
    "milliliter": Decimal("1"),
    "l": Decimal("1000"),
    "liter": Decimal("1000"),
    "litre": Decimal("1000"),
}

_NUMBER_RE = re.compile(
    r"^\s*(?:(\d+)\s+(\d+)/(\d+)|(\d+)/(\d+)|(\d+(?:\.\d+)?))(?:\s*[-–to]+\s*\d+(?:\.\d+)?)?\s*(.*)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedIngredient:
    slug: str
    name_en: str
    quantity: Decimal
    unit: str
    canonical_qty: Decimal
    canonical_unit: str
    display_note: str | None
    is_verified_unit: bool


@dataclass(frozen=True)
class ParsedRecipe:
    meal_id: str
    slug: str
    title_ar: str
    title_en: str
    cuisine: str
    instructions_en: str | None
    image_url: str | None
    source_url: str
    youtube_query: str | None
    tags: list[str]
    ingredients: list[ParsedIngredient]

    def embedding_text(self) -> str:
        ing_names = ", ".join(item.name_en for item in self.ingredients)
        parts = [
            self.title_ar,
            self.title_en,
            f"cuisine: {self.cuisine}",
            f"ingredients: {ing_names}",
        ]
        if self.tags:
            parts.append(f"tags: {', '.join(self.tags)}")
        return " | ".join(parts)


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_https_url(value: Any) -> str | None:
    text = _clean_text(value)
    if text and text.startswith("https://"):
        return text
    return None


def _parse_decimal_measure(raw_measure: str | None) -> tuple[Decimal, str, Decimal, str, bool]:
    """Return `(quantity, unit, canonical_qty, canonical_unit, is_verified_unit)` using Decimal."""
    cleaned = (raw_measure or "").strip()
    if not cleaned:
        return Decimal("1.000"), "unspec", Decimal("1.000"), "pcs", False

    normalized = cleaned
    for sym, rep in _UNICODE_FRACTIONS.items():
        normalized = normalized.replace(sym, rep)
    normalized = re.sub(r"\s+", " ", normalized).strip()

    match = _NUMBER_RE.match(normalized)
    if not match:
        return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), "pcs", False

    try:
        if match.group(1) and match.group(2) and match.group(3):
            denom = Decimal(match.group(3))
            if denom == 0:
                return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), "pcs", False
            value = Decimal(match.group(1)) + (Decimal(match.group(2)) / denom)
        elif match.group(4) and match.group(5):
            denom = Decimal(match.group(5))
            if denom == 0:
                return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), "pcs", False
            value = Decimal(match.group(4)) / denom
        else:
            value = Decimal(match.group(6))
    except InvalidOperation:
        return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), "pcs", False

    if value <= Decimal("0"):
        return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), "pcs", False

    qty = max(_MIN_QTY, value.quantize(_QTY_QUANT, rounding=ROUND_HALF_UP))
    rest = (match.group(7) or "").strip().lower()
    first_unit_tok = re.split(r"[\s,;()]+", rest, maxsplit=1)[0] if rest else ""

    if not first_unit_tok:
        return qty, "pcs", qty, "pcs", True

    if first_unit_tok in _EXACT_MASS_TO_G:
        grams = max(
            _MIN_QTY,
            (value * _EXACT_MASS_TO_G[first_unit_tok]).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP),
        )
        return qty, first_unit_tok[:32], grams, "g", True

    if first_unit_tok in _EXACT_VOL_TO_ML:
        ml = max(
            _MIN_QTY,
            (value * _EXACT_VOL_TO_ML[first_unit_tok]).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP),
        )
        return qty, first_unit_tok[:32], ml, "ml", True

    # Household / freeform unit (cup, tbsp, tsp, pinch, clove, etc.) — never guess grams!
    return qty, first_unit_tok[:32], Decimal("1.000"), "pcs", False


def _parse_meal(meal: Mapping[str, Any]) -> ParsedRecipe | None:
    meal_id = _clean_text(meal.get("idMeal"))
    title_en = _clean_text(meal.get("strMeal"))
    if not meal_id or not title_en:
        return None

    area = (_clean_text(meal.get("strArea")) or "international").lower()
    title_ar = _EGYPTIAN_ARABIC_TITLES.get(title_en, title_en)
    raw_tags = _clean_text(meal.get("strTags")) or ""
    tags = [t.strip().lower() for t in raw_tags.split(",") if t.strip()]
    category = _clean_text(meal.get("strCategory"))
    if category and category.lower() not in tags:
        tags.append(category.lower())

    source_url = _clean_https_url(meal.get("strSource")) or (
        f"https://www.themealdb.com/meal/{meal_id}"
    )
    image_url = _clean_https_url(meal.get("strMealThumb"))
    youtube_url = _clean_https_url(meal.get("strYoutube"))
    youtube_query = youtube_url or f"{title_ar} {title_en} recipe"

    ingredients: list[ParsedIngredient] = []
    for idx in range(1, 21):
        ing_name = _clean_text(meal.get(f"strIngredient{idx}"))
        if not ing_name:
            continue
        raw_measure = _clean_text(meal.get(f"strMeasure{idx}"))
        lower_name = ing_name.lower()
        slug = _CANONICAL_SLUG_MAP.get(lower_name) or _slugify(ing_name)
        if not slug:
            continue

        qty, unit, canon_qty, canon_unit, is_verified = _parse_decimal_measure(raw_measure)
        note_base = f"{raw_measure} {ing_name}".strip() if raw_measure else ing_name
        display_note = note_base if is_verified else f"{UNVERIFIED_PREFIX}{note_base}"

        ingredients.append(
            ParsedIngredient(
                slug=slug[:120],
                name_en=ing_name[:150],
                quantity=qty,
                unit=unit,
                canonical_qty=canon_qty,
                canonical_unit=canon_unit,
                display_note=display_note[:255],
                is_verified_unit=is_verified,
            )
        )

    if not ingredients:
        return None

    return ParsedRecipe(
        meal_id=meal_id,
        slug=f"themealdb_{meal_id}_{_slugify(title_en)}"[:120],
        title_ar=title_ar,
        title_en=title_en,
        cuisine=area,
        instructions_en=_clean_text(meal.get("strInstructions")),
        image_url=image_url,
        source_url=source_url,
        youtube_query=youtube_query,
        tags=tags,
        ingredients=ingredients,
    )


def fetch_or_load_themealdb(
    *,
    areas: tuple[str, ...],
    limit: int,
    use_cache: bool,
    timeout_seconds: float,
) -> tuple[list[dict[str, Any]], list[ParsedRecipe], str]:
    """Fetch real meals from TheMealDB API v1 (or load raw cache) prioritizing Egyptian classics."""
    raw_meals: list[dict[str, Any]] = []
    if use_cache and RECIPES_RAW_PATH.exists():
        loaded = json.loads(RECIPES_RAW_PATH.read_text(encoding="utf-8"))
        cached = loaded.get("meals", []) if isinstance(loaded, dict) else []
        if len(cached) >= limit:
            raw_meals = cached[:limit]

    if not raw_meals:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        seen_ids: set[str] = set()
        with httpx.Client(timeout=timeout_seconds, headers=headers) as client:
            for area in areas:
                if len(raw_meals) >= limit:
                    break
                r_list = client.get(f"{THEMEALDB_BASE}/filter.php", params={"a": area})
                r_list.raise_for_status()
                stubs = r_list.json().get("meals") or []
                for stub in stubs:
                    if len(raw_meals) >= limit:
                        break
                    meal_id = _clean_text(stub.get("idMeal"))
                    if not meal_id or meal_id in seen_ids:
                        continue
                    seen_ids.add(meal_id)
                    time.sleep(0.15)
                    r_detail = client.get(f"{THEMEALDB_BASE}/lookup.php", params={"i": meal_id})
                    r_detail.raise_for_status()
                    details = r_detail.json().get("meals") or []
                    if details and isinstance(details[0], dict):
                        raw_meals.append(details[0])

        RECIPES_RAW_PATH.parent.mkdir(parents=True, exist_ok=True)
        envelope = {
            "source_name": SOURCE_NAME,
            "source_url": f"{THEMEALDB_BASE}/filter.php",
            "license": SOURCE_LICENSE,
            "areas": list(areas),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "meals": raw_meals,
        }
        encoded = json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        RECIPES_RAW_PATH.write_bytes(encoded)
        checksum = hashlib.sha256(encoded).hexdigest()
    else:
        checksum = hashlib.sha256(RECIPES_RAW_PATH.read_bytes()).hexdigest()

    parsed: list[ParsedRecipe] = []
    for meal in raw_meals:
        rec = _parse_meal(meal)
        if rec is not None:
            parsed.append(rec)
    return raw_meals, parsed, checksum


def generate_or_load_embeddings(
    recipes: list[ParsedRecipe],
    *,
    api_key: str,
    model_name: str,
    dimensions: int,
    use_cache: bool,
) -> dict[str, list[float]]:
    """Generate/cache 768-dim Gemini embeddings for every recipe."""
    cached: dict[str, list[float]] = {}
    if use_cache and EMBEDDINGS_CACHE_PATH.exists():
        loaded = json.loads(EMBEDDINGS_CACHE_PATH.read_text(encoding="utf-8"))
        raw_map = loaded.get("embeddings", {}) if isinstance(loaded, dict) else {}
        cached = {
            k: v
            for k, v in raw_map.items()
            if isinstance(v, list) and len(v) == dimensions
        }

    missing = [rec for rec in recipes if rec.slug not in cached]
    if missing:
        client = genai.Client(api_key=api_key)
        try:
            for start in range(0, len(missing), _EMBED_BATCH_SIZE):
                batch = missing[start : start + _EMBED_BATCH_SIZE]
                texts = [rec.embedding_text() for rec in batch]
                resp = client.models.embed_content(
                    model=model_name,
                    contents=texts,
                    config=types.EmbedContentConfig(output_dimensionality=dimensions),
                )
                if not resp.embeddings or len(resp.embeddings) != len(batch):
                    raise RuntimeError(
                        f"Expected {len(batch)} embeddings, got {len(resp.embeddings or [])}"
                    )
                for rec, emb_obj in zip(batch, resp.embeddings, strict=True):
                    vec = list(emb_obj.values)
                    if len(vec) != dimensions:
                        raise RuntimeError(
                            f"Embedding dim mismatch for {rec.slug}: expected {dimensions}, got {len(vec)}"
                        )
                    cached[rec.slug] = vec
        finally:
            EMBEDDINGS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            EMBEDDINGS_CACHE_PATH.write_text(
                json.dumps(
                    {
                        "model": model_name,
                        "dimensions": dimensions,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "embeddings": cached,
                    }
                ),
                encoding="utf-8",
            )
    return {rec.slug: cached[rec.slug] for rec in recipes if rec.slug in cached}


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


def load_into_supabase(
    recipes: list[ParsedRecipe],
    embeddings: dict[str, list[float]],
    *,
    database_url: str,
    checksum: str,
    retrieved_at: datetime,
) -> dict[str, int]:
    """Load provenance, new canonical ingredients, recipes (pgvector), and recipe_ingredients."""
    source_version = f"v1-{retrieved_at.strftime('%Y-%m-%d')}-{checksum[:12]}"
    counts = {
        "new_ingredients": 0,
        "recipes_upserted": 0,
        "recipe_ingredients_inserted": 0,
    }

    with psycopg.connect(database_url, row_factory=dict_row, prepare_threshold=None) as conn:
        with conn.transaction():
            ds_row = conn.execute(
                """
                INSERT INTO public.data_sources (
                    source_name, source_url, license, retrieved_at,
                    source_version, checksum, verification_status, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'needs_review', %s)
                ON CONFLICT (source_name, source_version) DO UPDATE SET
                    checksum = EXCLUDED.checksum,
                    retrieved_at = EXCLUDED.retrieved_at,
                    notes = EXCLUDED.notes
                RETURNING id
                """,
                (
                    SOURCE_NAME,
                    f"{THEMEALDB_BASE}/filter.php",
                    SOURCE_LICENSE,
                    retrieved_at,
                    source_version,
                    checksum,
                    f"Fetched {len(recipes)} attributed recipes from TheMealDB API v1",
                ),
            ).fetchone()
            ds_id = ds_row["id"]

            # Ensure every referenced ingredient slug exists (never fabricates allergens!)
            existing_rows = conn.execute("SELECT id, slug FROM public.ingredients").fetchall()
            slug_to_id: dict[str, Any] = {row["slug"]: row["id"] for row in existing_rows}

            for rec in recipes:
                for ing in rec.ingredients:
                    if ing.slug in slug_to_id:
                        continue
                    inserted = conn.execute(
                        """
                        INSERT INTO public.ingredients (
                            slug, name_en, name_ar, category,
                            canonical_unit, is_perishable, default_storage, is_active
                        )
                        VALUES (%s, %s, %s, 'general', %s, false, 'pantry', true)
                        ON CONFLICT (slug) DO NOTHING
                        RETURNING id
                        """,
                        (ing.slug, ing.name_en, ing.name_en, ing.canonical_unit),
                    ).fetchone()
                    if inserted is not None:
                        slug_to_id[ing.slug] = inserted["id"]
                        counts["new_ingredients"] += 1
                    else:
                        found = conn.execute(
                            "SELECT id FROM public.ingredients WHERE slug = %s LIMIT 1",
                            (ing.slug,),
                        ).fetchone()
                        slug_to_id[ing.slug] = found["id"]

            for rec in recipes:
                vec = embeddings.get(rec.slug)
                vec_str = _vector_literal(vec) if vec is not None else None
                rec_row = conn.execute(
                    """
                    INSERT INTO public.recipes (
                        slug, title_ar, title_en, cuisine, servings,
                        instructions_en, tags, data_source_id, source,
                        source_url, image_url, license_status, youtube_query,
                        embedding, is_verified
                    )
                    VALUES (
                        %s, %s, %s, %s, 4,
                        %s, %s, %s, 'themealdb',
                        %s, %s, 'needs_review', %s,
                        %s::extensions.vector(768), false
                    )
                    ON CONFLICT (slug) DO UPDATE SET
                        title_ar = EXCLUDED.title_ar,
                        title_en = EXCLUDED.title_en,
                        cuisine = EXCLUDED.cuisine,
                        instructions_en = EXCLUDED.instructions_en,
                        tags = EXCLUDED.tags,
                        data_source_id = EXCLUDED.data_source_id,
                        source_url = EXCLUDED.source_url,
                        image_url = EXCLUDED.image_url,
                        youtube_query = EXCLUDED.youtube_query,
                        embedding = COALESCE(EXCLUDED.embedding, public.recipes.embedding)
                    RETURNING id
                    """,
                    (
                        rec.slug,
                        rec.title_ar,
                        rec.title_en,
                        rec.cuisine,
                        rec.instructions_en,
                        rec.tags,
                        ds_id,
                        rec.source_url,
                        rec.image_url,
                        rec.youtube_query,
                        vec_str,
                    ),
                ).fetchone()
                recipe_id = rec_row["id"]
                counts["recipes_upserted"] += 1

                conn.execute(
                    "DELETE FROM public.recipe_ingredients WHERE recipe_id = %s",
                    (recipe_id,),
                )
                for ing in rec.ingredients:
                    conn.execute(
                        """
                        INSERT INTO public.recipe_ingredients (
                            recipe_id, ingredient_id, quantity, unit,
                            canonical_qty, canonical_unit, preparation_state,
                            is_optional, display_note
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'raw', false, %s)
                        """,
                        (
                            recipe_id,
                            slug_to_id[ing.slug],
                            ing.quantity,
                            ing.unit,
                            ing.canonical_qty,
                            ing.canonical_unit,
                            ing.display_note,
                        ),
                    )
                    counts["recipe_ingredients_inserted"] += 1

    return counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest real recipes from TheMealDB API + Gemini 768-dim embeddings."
    )
    parser.add_argument("--limit", type=int, default=30, help="Target recipe count (1..100).")
    parser.add_argument(
        "--areas",
        default=",".join(DEFAULT_AREAS),
        help="Comma-separated TheMealDB cuisine areas.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Fetch & embed without DB writes.")
    parser.add_argument("--use-cache", action="store_true", help="Reuse cached raw JSON/embeddings.")
    parser.add_argument("--skip-embeddings", action="store_true", help="Skip Gemini embedding calls.")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    retrieved_at = datetime.now(timezone.utc)
    areas = tuple(a.strip() for a in args.areas.split(",") if a.strip())

    raw_meals, parsed_recipes, checksum = fetch_or_load_themealdb(
        areas=areas,
        limit=args.limit,
        use_cache=args.use_cache,
        timeout_seconds=max(settings.http_timeout_seconds, 20.0),
    )

    embeddings: dict[str, list[float]] = {}
    if not args.skip_embeddings:
        if settings.gemini_api_key is None:
            raise SystemExit("GEMINI_API_KEY missing in .env (or pass --skip-embeddings)")
        embeddings = generate_or_load_embeddings(
            parsed_recipes,
            api_key=settings.gemini_api_key.get_secret_value(),
            model_name=settings.gemini_embedding_model,
            dimensions=settings.embedding_dimensions,
            use_cache=args.use_cache,
        )

    total_ings = sum(len(r.ingredients) for r in parsed_recipes)
    verified_units = sum(
        1 for r in parsed_recipes for i in r.ingredients if i.is_verified_unit
    )
    unverified_units = total_ings - verified_units
    with_images = sum(1 for r in parsed_recipes if r.image_url)

    print(f"RAW_SNAPSHOT: {RECIPES_RAW_PATH}")
    print(f"SHA256: {checksum}")
    print(f"RAW_FETCHED: {len(raw_meals)} | PARSED_RECIPES: {len(parsed_recipes)}")
    print(f"WITH_HTTPS_IMAGE: {with_images}/{len(parsed_recipes)}")
    print(f"EMBEDDINGS_768D: {len(embeddings)}/{len(parsed_recipes)}")
    print(
        f"INGREDIENT_ROWS: {total_ings} "
        f"(verified_units={verified_units}, unverified_units={unverified_units})"
    )

    for rec in parsed_recipes[:10]:
        print(
            f"  - {rec.cuisine} | {rec.title_ar} ({rec.title_en}) | "
            f"ings={len(rec.ingredients)} | img={bool(rec.image_url)} | src={rec.source_url}"
        )

    if args.dry_run:
        print("MODE: DRY_RUN (no database writes)")
        return 0

    counts = load_into_supabase(
        parsed_recipes,
        embeddings,
        database_url=settings.database_url.get_secret_value(),
        checksum=checksum,
        retrieved_at=retrieved_at,
    )
    print(
        f"LOADED_SUPABASE: new_ingredients={counts['new_ingredients']} "
        f"recipes={counts['recipes_upserted']} "
        f"recipe_ingredients={counts['recipe_ingredients_inserted']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
