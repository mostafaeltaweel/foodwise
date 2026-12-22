"""Real-data ETL: Ingest Egyptian grocery products from Open Food Facts API v2.

Enforces `AGENTS.md` §5 & §6:
- Zero synthetic or invented products, names, allergens, or prices.
- Stores raw fetched snapshot under `data/raw/open_food_facts_egypt.json` with SHA-256.
- Registers provenance in `public.data_sources` (ODbL / CC BY-SA attribution).
- Uses `Decimal` exclusively (never `float`) for pack sizes and nutrition per 100g.
- Flags all imported SKUs, allergens, and nutrition as `is_verified=False` (and
  `is_estimated=True` on SKUs/nutrition); NEVER fabricates `free_of` allergen tags.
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
import sys
import time
from typing import Any

import httpx
import psycopg
from psycopg.rows import dict_row

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.services.barcode import (  # noqa: E402
    USER_AGENT,
    normalize_barcode,
    parse_off_pack_size,
)

RAW_OUTPUT_PATH = ROOT_DIR / "data" / "raw" / "open_food_facts_egypt.json"
DEFAULT_EG_OFF_BASE_URL = "https://eg.openfoodfacts.org"
SOURCE_NAME = "open_food_facts_egypt"
SOURCE_LICENSE = "ODbL 1.0 (Database) / CC BY-SA 3.0 (Images)"
SEARCH_FIELDS = ",".join(
    [
        "code",
        "product_name",
        "product_name_ar",
        "product_name_en",
        "generic_name",
        "generic_name_ar",
        "brands",
        "categories_tags",
        "categories",
        "quantity",
        "product_quantity",
        "product_quantity_unit",
        "image_front_url",
        "image_url",
        "allergens_tags",
        "traces_tags",
        "nutriscore_grade",
        "nutriments",
        "unique_scans_n",
    ]
)

_NUTRITION_QUANT = Decimal("0.01")
_MAX_NUTRITION_VALUE = Decimal("999999.99")
_VALID_NUTRI_SCORES = frozenset({"a", "b", "c", "d", "e"})

# Open Food Facts taxonomy tags -> canonical EU-14 allergen_code values
_OFF_ALLERGEN_MAP: dict[str, str] = {
    "gluten": "gluten",
    "wheat": "gluten",
    "barley": "gluten",
    "rye": "gluten",
    "oats": "gluten",
    "crustaceans": "crustaceans",
    "shrimp": "crustaceans",
    "eggs": "eggs",
    "egg": "eggs",
    "fish": "fish",
    "peanuts": "peanuts",
    "peanut": "peanuts",
    "soybeans": "soybeans",
    "soy": "soybeans",
    "soya": "soybeans",
    "milk": "milk",
    "dairy": "milk",
    "lactose": "milk",
    "nuts": "tree_nuts",
    "tree-nuts": "tree_nuts",
    "almonds": "tree_nuts",
    "hazelnuts": "tree_nuts",
    "walnuts": "tree_nuts",
    "cashews": "tree_nuts",
    "pistachios": "tree_nuts",
    "celery": "celery",
    "mustard": "mustard",
    "sesame-seeds": "sesame",
    "sesame": "sesame",
    "sulphur-dioxide-and-sulphites": "sulphites",
    "sulfites": "sulphites",
    "sulphites": "sulphites",
    "lupin": "lupin",
    "molluscs": "molluscs",
}


@dataclass(frozen=True)
class ParsedOffProduct:
    barcode: str
    name_ar: str
    name_en: str | None
    brand: str | None
    category: str
    pack_size_value: Decimal
    pack_size_unit: str
    pack_size_canonical_g_ml: Decimal | None
    image_url: str | None
    source_url: str
    allergens: dict[str, str]  # allergen_code -> 'contains' | 'may_contain'
    nutrition: dict[str, Any] | None


def _clean_text(value: Any, *, max_len: int | None = None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len] if max_len is not None else text


def _clean_https_url(value: Any) -> str | None:
    text = _clean_text(value)
    if text and text.startswith("https://"):
        return text
    return None


def _extract_category(product_data: Mapping[str, Any]) -> str:
    tags = product_data.get("categories_tags")
    if isinstance(tags, list):
        for tag in tags:
            cleaned = _clean_text(tag)
            if not cleaned:
                continue
            if ":" in cleaned:
                cleaned = cleaned.split(":", 1)[1].strip()
            if cleaned:
                return cleaned[:120]

    raw_categories = _clean_text(product_data.get("categories"))
    if raw_categories:
        first = raw_categories.split(",", 1)[0].strip()
        if first:
            return first[:120]
    return "uncategorized"


def _to_decimal_nutrient(raw: Any, *, multiplier: Decimal = Decimal("1")) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = Decimal(str(raw).strip()) * multiplier
    except (InvalidOperation, ValueError):
        return None
    if val.is_nan() or val.is_infinite() or val < Decimal("0") or val > _MAX_NUTRITION_VALUE:
        return None
    return val.quantize(_NUTRITION_QUANT, rounding=ROUND_HALF_UP)


def _map_allergen_tags(raw_tags: Any) -> set[str]:
    codes: set[str] = set()
    if not isinstance(raw_tags, list):
        return codes
    for tag in raw_tags:
        cleaned = _clean_text(tag)
        if not cleaned:
            continue
        slug = cleaned.split(":", 1)[1].strip().lower() if ":" in cleaned else cleaned.lower()
        mapped = _OFF_ALLERGEN_MAP.get(slug)
        if mapped:
            codes.add(mapped)
    return codes


def _parse_allergens(product_data: Mapping[str, Any]) -> dict[str, str]:
    """Extract only explicit contains/may_contain tags (NEVER fabricates free_of)."""
    result: dict[str, str] = {}
    for code in _map_allergen_tags(product_data.get("traces_tags")):
        result[code] = "may_contain"
    # Explicit `contains` overrides `may_contain`
    for code in _map_allergen_tags(product_data.get("allergens_tags")):
        result[code] = "contains"
    return result


def _parse_nutrition(product_data: Mapping[str, Any]) -> dict[str, Any] | None:
    nutriments = product_data.get("nutriments")
    nut_map = nutriments if isinstance(nutriments, Mapping) else {}

    raw_score = _clean_text(product_data.get("nutriscore_grade"))
    nutri_score = raw_score.lower() if raw_score and raw_score.lower() in _VALID_NUTRI_SCORES else None

    nutrition: dict[str, Any] = {
        "calories_100g": _to_decimal_nutrient(nut_map.get("energy-kcal_100g")),
        "protein_100g": _to_decimal_nutrient(nut_map.get("proteins_100g")),
        "carbs_100g": _to_decimal_nutrient(nut_map.get("carbohydrates_100g")),
        "fat_100g": _to_decimal_nutrient(nut_map.get("fat_100g")),
        "sugar_100g": _to_decimal_nutrient(nut_map.get("sugars_100g")),
        "fiber_100g": _to_decimal_nutrient(nut_map.get("fiber_100g")),
        "sodium_mg_100g": _to_decimal_nutrient(
            nut_map.get("sodium_100g"),
            multiplier=Decimal("1000"),
        ),
        "nutri_score": nutri_score,
    }
    if all(value is None for value in nutrition.values()):
        return None
    return nutrition


def _is_usable_product_name(value: str | None, barcode: str) -> bool:
    """Reject missing names, barcode-echoed names, and digits-only strings."""
    if not value:
        return False
    if value == barcode:
        return False
    return any(ch.isalpha() for ch in value)


def _first_usable_name(candidates: list[Any], barcode: str) -> str | None:
    for raw_value in candidates:
        cleaned = _clean_text(raw_value, max_len=255)
        if _is_usable_product_name(cleaned, barcode):
            return cleaned
    return None


def parse_off_product(
    raw: Mapping[str, Any],
    *,
    base_url: str,
    require_image: bool = True,
    egypt_prefix_only: bool = False,
) -> ParsedOffProduct | None:
    """Validate and normalize one Open Food Facts product record (returns None on low quality)."""
    raw_code = _clean_text(raw.get("code"))
    if not raw_code:
        return None
    try:
        barcode = normalize_barcode(raw_code)
    except ValueError:
        return None

    if egypt_prefix_only and not barcode.startswith("622"):
        return None

    name_ar = _first_usable_name(
        [
            raw.get("product_name_ar"),
            raw.get("product_name"),
            raw.get("product_name_en"),
            raw.get("generic_name_ar"),
            raw.get("generic_name"),
        ],
        barcode,
    )
    if not name_ar:
        return None

    name_en = _first_usable_name(
        [
            raw.get("product_name_en"),
            raw.get("product_name"),
            raw.get("generic_name"),
        ],
        barcode,
    )

    image_url = _clean_https_url(raw.get("image_front_url")) or _clean_https_url(
        raw.get("image_url")
    )
    if require_image and not image_url:
        return None

    raw_brands = _clean_text(raw.get("brands"))
    brand = raw_brands.split(",", 1)[0].strip()[:120] if raw_brands else None
    pack_value, pack_unit, pack_canonical = parse_off_pack_size(raw)

    return ParsedOffProduct(
        barcode=barcode,
        name_ar=name_ar,
        name_en=name_en,
        brand=brand,
        category=_extract_category(raw),
        pack_size_value=pack_value,
        pack_size_unit=pack_unit,
        pack_size_canonical_g_ml=pack_canonical,
        image_url=image_url,
        source_url=f"{base_url.rstrip('/')}/product/{barcode}",
        allergens=_parse_allergens(raw),
        nutrition=_parse_nutrition(raw),
    )


def _get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, str],
    max_attempts: int = 3,
) -> httpx.Response:
    """Retry transient 502/503/504 responses and read timeouts from Open Food Facts search."""
    last_response: httpx.Response | None = None
    last_timeout: httpx.TimeoutException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = client.get(url, params=params)
        except httpx.TimeoutException as exc:
            last_timeout = exc
            if attempt < max_attempts:
                time.sleep(2.0 * attempt)
                continue
            raise
        if response.status_code not in (502, 503, 504):
            response.raise_for_status()
            return response
        last_response = response
        if attempt < max_attempts:
            time.sleep(2.0 * attempt)
    if last_response is not None:
        last_response.raise_for_status()
        return last_response
    assert last_timeout is not None
    raise last_timeout


def fetch_egypt_products(
    *,
    base_url: str,
    limit: int,
    timeout_seconds: float,
    require_image: bool = True,
    egypt_prefix_only: bool = False,
) -> tuple[list[dict[str, Any]], list[ParsedOffProduct], str]:
    """Fetch real most-scanned products tagged `egypt` from Open Food Facts API v2."""
    endpoint = f"{base_url.rstrip('/')}/api/v2/search"
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    page_size = 50
    max_pages = max(14, (limit // 5) + 4) if egypt_prefix_only else max(3, (limit // 20) + 2)

    raw_collected: list[dict[str, Any]] = []
    parsed: list[ParsedOffProduct] = []
    seen_barcodes: set[str] = set()

    with httpx.Client(timeout=timeout_seconds, headers=headers) as client:
        for page in range(1, max_pages + 1):
            if len(parsed) >= limit:
                break
            if page > 1:
                time.sleep(1.0)

            params = {
                "countries_tags_en": "egypt",
                "sort_by": "unique_scans_n",
                "page_size": str(page_size),
                "page": str(page),
                "fields": SEARCH_FIELDS,
            }
            response = _get_with_retry(client, endpoint, params=params)
            payload = response.json()
            products = payload.get("products")
            if not isinstance(products, list) or not products:
                break

            for raw_item in products:
                if not isinstance(raw_item, dict):
                    continue
                raw_collected.append(raw_item)
                candidate = parse_off_product(
                    raw_item,
                    base_url=base_url,
                    require_image=require_image,
                    egypt_prefix_only=egypt_prefix_only,
                )
                if candidate is None or candidate.barcode in seen_barcodes:
                    continue
                seen_barcodes.add(candidate.barcode)
                parsed.append(candidate)
                if len(parsed) >= limit:
                    break

    return raw_collected, parsed, f"{endpoint}?countries_tags_en=egypt&sort_by=unique_scans_n"


def save_raw_snapshot(
    raw_items: list[dict[str, Any]],
    *,
    source_url: str,
    retrieved_at: datetime,
    output_path: Path = RAW_OUTPUT_PATH,
) -> str:
    """Persist raw API snapshot under `data/raw/` and return its SHA-256 hex digest."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    envelope = {
        "source_name": SOURCE_NAME,
        "source_url": source_url,
        "license": SOURCE_LICENSE,
        "retrieved_at": retrieved_at.isoformat(),
        "raw_count": len(raw_items),
        "products": raw_items,
    }
    encoded = json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    output_path.write_bytes(encoded)
    return hashlib.sha256(encoded).hexdigest()


def load_into_supabase(
    items: list[ParsedOffProduct],
    *,
    database_url: str,
    source_url: str,
    retrieved_at: datetime,
    checksum: str,
) -> dict[str, int]:
    """Upsert provenance, products, allergens, and nutrition in one ACID transaction."""
    source_version = f"v2-{retrieved_at.strftime('%Y-%m-%d')}-{checksum[:12]}"
    counts = {
        "products_upserted": 0,
        "allergens_upserted": 0,
        "nutrition_upserted": 0,
    }

    with psycopg.connect(
        database_url,
        row_factory=dict_row,
        prepare_threshold=None,
    ) as conn:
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
                    source_url,
                    SOURCE_LICENSE,
                    retrieved_at,
                    source_version,
                    checksum,
                    f"Fetched {len(items)} Egyptian products from Open Food Facts API v2",
                ),
            ).fetchone()
            data_source_id = ds_row["id"]

            for item in items:
                prod_row = conn.execute(
                    """
                    INSERT INTO public.products (
                        barcode, name_ar, name_en, brand, category,
                        pack_size_value, pack_size_unit, pack_size_canonical_g_ml,
                        is_perishable, image_url, data_source_id, data_source,
                        source_url, is_estimated, is_verified
                    )
                    VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s,
                        false, %s, %s, 'off',
                        %s, true, false
                    )
                    ON CONFLICT (barcode) DO UPDATE SET
                        name_ar = EXCLUDED.name_ar,
                        name_en = EXCLUDED.name_en,
                        brand = EXCLUDED.brand,
                        category = EXCLUDED.category,
                        pack_size_value = EXCLUDED.pack_size_value,
                        pack_size_unit = EXCLUDED.pack_size_unit,
                        pack_size_canonical_g_ml = EXCLUDED.pack_size_canonical_g_ml,
                        image_url = EXCLUDED.image_url,
                        data_source_id = EXCLUDED.data_source_id,
                        source_url = EXCLUDED.source_url,
                        is_estimated = true
                    WHERE public.products.is_verified = false
                    RETURNING id
                    """,
                    (
                        item.barcode,
                        item.name_ar,
                        item.name_en,
                        item.brand,
                        item.category,
                        item.pack_size_value,
                        item.pack_size_unit,
                        item.pack_size_canonical_g_ml,
                        item.image_url,
                        data_source_id,
                        item.source_url,
                    ),
                ).fetchone()

                if prod_row is None:
                    # Existing verified row skipped by WHERE guard; fetch its id for child rows
                    prod_row = conn.execute(
                        "SELECT id FROM public.products WHERE barcode = %s LIMIT 1",
                        (item.barcode,),
                    ).fetchone()
                else:
                    counts["products_upserted"] += 1

                product_id = prod_row["id"]

                for allergen_code, relation_type in item.allergens.items():
                    alg_row = conn.execute(
                        """
                        INSERT INTO public.product_allergens (
                            product_id, allergen_code, relation_type,
                            data_source_id, source, is_verified, notes
                        )
                        VALUES (%s, %s, %s, %s, 'off', false, 'Imported from Open Food Facts tags')
                        ON CONFLICT (product_id, allergen_code) DO UPDATE SET
                            relation_type = EXCLUDED.relation_type,
                            data_source_id = EXCLUDED.data_source_id,
                            source = 'off',
                            notes = EXCLUDED.notes
                        WHERE public.product_allergens.is_verified = false
                        RETURNING product_id
                        """,
                        (product_id, allergen_code, relation_type, data_source_id),
                    ).fetchone()
                    if alg_row is not None:
                        counts["allergens_upserted"] += 1

                if item.nutrition is not None:
                    nut = item.nutrition
                    nut_row = conn.execute(
                        """
                        INSERT INTO public.product_nutrition (
                            product_id, ingredient_id, state,
                            calories_100g, protein_100g, carbs_100g, fat_100g,
                            sugar_100g, fiber_100g, sodium_mg_100g, nutri_score,
                            data_source_id, source, source_url, is_estimated, is_verified
                        )
                        VALUES (
                            %s, NULL, 'as_sold',
                            %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, 'off', %s, true, false
                        )
                        ON CONFLICT (product_id, state) WHERE product_id IS NOT NULL DO UPDATE SET
                            calories_100g = EXCLUDED.calories_100g,
                            protein_100g = EXCLUDED.protein_100g,
                            carbs_100g = EXCLUDED.carbs_100g,
                            fat_100g = EXCLUDED.fat_100g,
                            sugar_100g = EXCLUDED.sugar_100g,
                            fiber_100g = EXCLUDED.fiber_100g,
                            sodium_mg_100g = EXCLUDED.sodium_mg_100g,
                            nutri_score = EXCLUDED.nutri_score,
                            data_source_id = EXCLUDED.data_source_id,
                            source = 'off',
                            source_url = EXCLUDED.source_url,
                            is_estimated = true
                        WHERE public.product_nutrition.is_verified = false
                        RETURNING id
                        """,
                        (
                            product_id,
                            nut["calories_100g"],
                            nut["protein_100g"],
                            nut["carbs_100g"],
                            nut["fat_100g"],
                            nut["sugar_100g"],
                            nut["fiber_100g"],
                            nut["sodium_mg_100g"],
                            nut["nutri_score"],
                            data_source_id,
                            item.source_url,
                        ),
                    ).fetchone()
                    if nut_row is not None:
                        counts["nutrition_upserted"] += 1

    return counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest real Egyptian products from Open Food Facts API v2 into Supabase."
    )
    parser.add_argument("--limit", type=int, default=50, help="Target product count (1..500).")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch, save raw snapshot, and print summary without writing to PostgreSQL.",
    )
    parser.add_argument(
        "--allow-missing-image",
        action="store_true",
        help="Include valid products that lack an HTTPS product photo.",
    )
    parser.add_argument(
        "--egypt-prefix-only",
        action="store_true",
        help="Keep only authentic Egyptian GS1 barcodes starting with 622.",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_EG_OFF_BASE_URL,
        help=f"Open Food Facts search host (default: {DEFAULT_EG_OFF_BASE_URL}).",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 500:
        parser.error("--limit must be between 1 and 500")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    base_url = str(args.base_url)
    retrieved_at = datetime.now(timezone.utc)

    raw_items, parsed_items, source_url = fetch_egypt_products(
        base_url=base_url,
        limit=args.limit,
        timeout_seconds=max(settings.http_timeout_seconds, 30.0),
        require_image=not args.allow_missing_image,
        egypt_prefix_only=args.egypt_prefix_only,
    )
    checksum = save_raw_snapshot(raw_items, source_url=source_url, retrieved_at=retrieved_at)

    with_images = sum(1 for item in parsed_items if item.image_url)
    with_allergens = sum(1 for item in parsed_items if item.allergens)
    with_nutrition = sum(1 for item in parsed_items if item.nutrition is not None)
    total_allergen_rows = sum(len(item.allergens) for item in parsed_items)

    print(f"RAW_SNAPSHOT: {RAW_OUTPUT_PATH}")
    print(f"SHA256: {checksum}")
    print(f"RAW_FETCHED: {len(raw_items)}")
    print(f"QUALIFIED_PRODUCTS: {len(parsed_items)}")
    print(f"WITH_HTTPS_IMAGE: {with_images}/{len(parsed_items)}")
    print(f"WITH_NUTRITION: {with_nutrition}/{len(parsed_items)}")
    print(f"WITH_ALLERGEN_TAGS: {with_allergens}/{len(parsed_items)} ({total_allergen_rows} rows)")

    for sample in parsed_items[:5]:
        print(
            f"  - {sample.barcode} | {sample.name_ar} | brand={sample.brand!r} | "
            f"pack={sample.pack_size_value}{sample.pack_size_unit} | "
            f"allergens={sample.allergens} | has_nutrition={sample.nutrition is not None}"
        )

    if args.dry_run:
        print("MODE: DRY_RUN (no database writes)")
        return 0

    if not parsed_items:
        print("ABORT: zero qualified products fetched; nothing written to DB")
        return 1

    counts = load_into_supabase(
        parsed_items,
        database_url=settings.database_url.get_secret_value(),
        source_url=source_url,
        retrieved_at=retrieved_at,
        checksum=checksum,
    )
    print(
        f"LOADED_SUPABASE: products={counts['products_upserted']} "
        f"allergens={counts['allergens_upserted']} "
        f"nutrition={counts['nutrition_upserted']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
