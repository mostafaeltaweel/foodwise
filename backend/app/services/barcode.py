"""Barcode resolution service (PostgreSQL catalog + Open Food Facts fallback).

Enforces `AGENTS.md` §5 & §6:
- Validates barcodes strictly (digits only, 8..32 chars) to prevent path injection.
- Looks up local `public.products` + latest `public.product_prices` first.
- Falls back to Open Food Facts flagged `is_estimated=True, is_verified=False` and
  NEVER auto-priced (`latest_price=None`), with explicit `source_url` attribution.
- Handles Open Food Facts timeouts, HTTP 5xx, and invalid JSON gracefully without crashing.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.schemas import (
    BarcodeLookupResponse,
    CanonicalUnit,
    ProductOut,
    ProductPriceOut,
)

USER_AGENT = "FoodWiseAI/0.1 (Egyptian Smart Grocery Copilot)"
OFF_ESTIMATED_NOTICE = (
    "تقديري - غير مسعّر (بيانات من Open Food Facts؛ يلزم تأكيد السعر وتاريخ الصلاحية)"
)
OFF_UNAVAILABLE_NOTICE = "تعذر الاتصال بـ Open Food Facts حالياً؛ يرجى المحاولة لاحقاً"
OFF_INCOMPLETE_NOTICE = "وجدنا المنتج في Open Food Facts لكن بياناته الأساسية غير مكتملة"

_BARCODE_RE = re.compile(r"^\d{8,32}$")
_QTY_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l|pcs|pc|pieces?)\b", re.IGNORECASE)
_PACK_QUANT = Decimal("0.01")


def normalize_barcode(raw_barcode: str) -> str:
    """Strip whitespace and require an 8-32 digit EAN/UPC/GTIN barcode."""
    cleaned = raw_barcode.strip()
    if not _BARCODE_RE.fullmatch(cleaned):
        raise ValueError("Barcode must contain 8 to 32 ASCII digits only")
    return cleaned


def _quantize_pack(value: Decimal) -> Decimal:
    return value.quantize(_PACK_QUANT, rounding=ROUND_HALF_UP)


def _to_canonical_pack(
    value: Decimal,
    raw_unit: str,
) -> tuple[Decimal, CanonicalUnit, Decimal | None]:
    unit = raw_unit.strip().lower()
    if unit == "kg":
        grams = _quantize_pack(value * Decimal("1000"))
        return grams, "g", grams
    if unit == "g":
        grams = _quantize_pack(value)
        return grams, "g", grams
    if unit == "l":
        ml = _quantize_pack(value * Decimal("1000"))
        return ml, "ml", ml
    if unit == "ml":
        ml = _quantize_pack(value)
        return ml, "ml", ml
    return _quantize_pack(value), "pcs", None


def parse_off_pack_size(
    product_data: Mapping[str, Any],
) -> tuple[Decimal, CanonicalUnit, Decimal | None]:
    """Parse Open Food Facts pack quantity safely with Decimal (never float)."""
    raw_qty = product_data.get("product_quantity")
    raw_unit = str(product_data.get("product_quantity_unit") or "").strip().lower()
    if raw_qty is not None and raw_unit in {"g", "kg", "ml", "l", "pcs", "pc", "piece", "pieces"}:
        try:
            value = Decimal(str(raw_qty).strip().replace(",", "."))
            if value > Decimal("0"):
                return _to_canonical_pack(value, raw_unit)
        except InvalidOperation:
            pass

    qty_text = str(product_data.get("quantity") or "")
    match = _QTY_RE.search(qty_text)
    if match:
        try:
            value = Decimal(match.group(1).replace(",", "."))
            if value > Decimal("0"):
                return _to_canonical_pack(value, match.group(2))
        except InvalidOperation:
            pass

    return Decimal("1.00"), "pcs", None


def _clean_text(value: Any, *, max_len: int | None = None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len] if max_len is not None else text


def _clean_https_url(value: Any) -> str | None:
    url = _clean_text(value)
    if not url:
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    return url


def _extract_tags(product_data: Mapping[str, Any], field: str) -> list[str]:
    raw_tags = product_data.get(field)
    if not isinstance(raw_tags, list):
        return []
    return [cleaned for tag in raw_tags if (cleaned := _clean_text(tag))]


def _extract_selected_image_url(
    product_data: Mapping[str, Any],
    image_type: str,
) -> str | None:
    selected_images = product_data.get("selected_images")
    image = selected_images.get(image_type) if isinstance(selected_images, Mapping) else None
    if isinstance(image, Mapping):
        for size in ("display", "small", "thumb"):
            localized_urls = image.get(size)
            if not isinstance(localized_urls, Mapping):
                continue
            for language in ("ar", "en"):
                url = _clean_https_url(localized_urls.get(language))
                if url:
                    return url
            for candidate in localized_urls.values():
                url = _clean_https_url(candidate)
                if url:
                    return url

    # Keep compatibility with older OFF response shapes without synthesizing URLs.
    for field in (f"image_{image_type}_url", "image_url" if image_type == "front" else ""):
        if field:
            url = _clean_https_url(product_data.get(field))
            if url:
                return url
    return None


def _has_source_pack_size(product_data: Mapping[str, Any]) -> bool:
    raw_qty = product_data.get("product_quantity")
    raw_unit = str(product_data.get("product_quantity_unit") or "").strip().lower()
    if raw_qty is not None and raw_unit in {"g", "kg", "ml", "l", "pcs", "pc", "piece", "pieces"}:
        try:
            if Decimal(str(raw_qty).strip().replace(",", ".")) > Decimal("0"):
                return True
        except InvalidOperation:
            pass

    match = _QTY_RE.search(str(product_data.get("quantity") or ""))
    if match:
        try:
            return Decimal(match.group(1).replace(",", ".")) > Decimal("0")
        except InvalidOperation:
            pass
    return False


def _extract_category(product_data: Mapping[str, Any]) -> str:
    tags = product_data.get("categories_tags")
    if isinstance(tags, list):
        for tag in tags:
            cleaned = _clean_text(tag)
            if cleaned:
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


def barcode_lookup_variants(barcode: str) -> list[str]:
    """Return canonical equivalent EAN/UPC/GTIN forms (exact match first)."""
    candidates = [barcode]
    if len(barcode) == 12:
        candidates.append("0" + barcode)
    elif len(barcode) == 13 and barcode.startswith("0"):
        candidates.append(barcode[1:])
    elif len(barcode) == 14 and barcode.startswith("0"):
        ean13 = barcode[1:]
        candidates.append(ean13)
        if ean13.startswith("0"):
            candidates.append(ean13[1:])
    return candidates


_barcode_candidates = barcode_lookup_variants


def lookup_barcode_in_db(
    conn: Any,
    barcode: str,
) -> tuple[ProductOut, ProductPriceOut | None] | None:
    """Fetch a catalog product (matching exact or leading-zero UPC/EAN) and latest price."""
    candidates = _barcode_candidates(barcode)
    product_row = conn.execute(
        """
        SELECT
            id, barcode, name_ar, name_en, brand, category,
            pack_size_value, pack_size_unit, pack_size_canonical_g_ml,
            is_perishable, image_url, data_source, source_url,
            is_estimated, is_verified
        FROM public.products
        WHERE barcode = ANY(%s)
        ORDER BY (barcode = %s) DESC
        LIMIT 1
        """,
        (candidates, barcode),
    ).fetchone()

    if not product_row:
        return None

    product = ProductOut.model_validate(product_row)
    price_row = conn.execute(
        """
        SELECT
            id, product_id, store_id, price, currency,
            package_quantity, unit, price_per_100_base,
            observed_at, source, submitted_by, is_verified, created_at
        FROM public.product_prices
        WHERE product_id = %s
        ORDER BY observed_at DESC, created_at DESC
        LIMIT 1
        """,
        (product.id,),
    ).fetchone()

    latest_price = ProductPriceOut.model_validate(price_row) if price_row else None
    return product, latest_price


_OFF_FIELDS = ",".join(
    (
        "product_name",
        "product_name_ar",
        "product_name_en",
        "product_name_fr",
        "generic_name",
        "generic_name_ar",
        "generic_name_en",
        "brands",
        "categories",
        "categories_tags",
        "product_quantity",
        "product_quantity_unit",
        "quantity",
        "ingredients_text",
        "ingredients_text_ar",
        "ingredients_text_en",
        "ingredients_lc",
        "additives_tags",
        "allergens_tags",
        "traces_tags",
        "selected_images",
        "image_front_url",
        "image_url",
        "photographers_tags",
    )
)


def _parse_off_product(
    barcode: str,
    payload: Any,
    *,
    clean_base: str,
) -> tuple[ProductOut | None, str | None]:
    if not isinstance(payload, Mapping):
        return None, None

    status_value = payload.get("status")
    if status_value != 1 and status_value not in {
        "success",
        "success_with_warnings",
        "success_with_errors",
    }:
        return None, None

    product_data = payload.get("product")
    if not isinstance(product_data, Mapping):
        return None, None

    source_name = (
        _clean_text(product_data.get("product_name_ar"), max_len=255)
        or _clean_text(product_data.get("product_name"), max_len=255)
        or _clean_text(product_data.get("product_name_en"), max_len=255)
        or _clean_text(product_data.get("product_name_fr"), max_len=255)
        or _clean_text(product_data.get("generic_name_ar"), max_len=255)
        or _clean_text(product_data.get("generic_name"), max_len=255)
        or _clean_text(product_data.get("generic_name_en"), max_len=255)
    )
    if not source_name:
        return None, OFF_INCOMPLETE_NOTICE

    name_ar = source_name
    name_en = (
        _clean_text(product_data.get("product_name_en"), max_len=255)
        or _clean_text(product_data.get("product_name"), max_len=255)
        or _clean_text(product_data.get("product_name_fr"), max_len=255)
    )
    raw_brands = _clean_text(product_data.get("brands"))
    brand = raw_brands.split(",", 1)[0].strip() if raw_brands else None
    image_front_url = _extract_selected_image_url(product_data, "front")
    image_ingredients_url = _extract_selected_image_url(product_data, "ingredients")
    image_nutrition_url = _extract_selected_image_url(product_data, "nutrition")
    if _has_source_pack_size(product_data):
        pack_value, pack_unit, pack_canonical = parse_off_pack_size(product_data)
    else:
        pack_value, pack_unit, pack_canonical = None, None, None
    ingredients_text = (
        _clean_text(product_data.get("ingredients_text_ar"))
        or _clean_text(product_data.get("ingredients_text"))
        or _clean_text(product_data.get("ingredients_text_en"))
    )
    ingredients_language = _clean_text(product_data.get("ingredients_lc"), max_len=2)
    photographers = _extract_tags(product_data, "photographers_tags")

    product = ProductOut(
        id=None,
        barcode=barcode,
        name_ar=name_ar,
        name_en=name_en,
        brand=brand,
        category=_extract_category(product_data),
        pack_size_value=pack_value,
        pack_size_unit=pack_unit,
        pack_size_canonical_g_ml=pack_canonical,
        is_perishable=None,
        image_url=image_front_url,
        image_front_url=image_front_url,
        image_ingredients_url=image_ingredients_url,
        image_nutrition_url=image_nutrition_url,
        image_license="CC BY-SA" if any(
            (image_front_url, image_ingredients_url, image_nutrition_url)
        ) else None,
        image_attribution=(
            ", ".join(photographers) if photographers else "Open Food Facts contributors"
        )
        if any((image_front_url, image_ingredients_url, image_nutrition_url))
        else None,
        ingredients_text=ingredients_text,
        ingredients_text_en=_clean_text(product_data.get("ingredients_text_en"))
        or (ingredients_text if ingredients_language == "en" else None),
        ingredients_text_ar=_clean_text(product_data.get("ingredients_text_ar"))
        or (ingredients_text if ingredients_language == "ar" else None),
        source_additives_tags=_extract_tags(product_data, "additives_tags"),
        source_allergens_tags=_extract_tags(product_data, "allergens_tags"),
        source_traces_tags=_extract_tags(product_data, "traces_tags"),
        data_source="off",
        source_url=f"{clean_base}/product/{barcode}",
        is_estimated=True,
        is_verified=False,
    )
    return product, OFF_ESTIMATED_NOTICE


def _get_off_json(
    endpoint: str,
    *,
    params: dict[str, str],
    timeout_seconds: float,
    client: httpx.Client | None,
) -> tuple[Any | None, bool, str | None]:
    """Fetch JSON from OFF. Returns `(payload, found_flag, error_notice)`."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        if client is not None:
            response = client.get(endpoint, headers=headers, params=params, timeout=timeout_seconds)
        else:
            with httpx.Client(timeout=timeout_seconds) as managed_client:
                response = managed_client.get(endpoint, headers=headers, params=params)
        if response.status_code == 404:
            return None, False, None
        response.raise_for_status()
        return response.json(), True, None
    except (httpx.HTTPError, ValueError):
        return None, False, OFF_UNAVAILABLE_NOTICE


def fetch_open_food_facts(
    barcode: str,
    *,
    base_url: str = "https://world.openfoodfacts.org",
    timeout_seconds: float = 10.0,
    client: httpx.Client | None = None,
) -> tuple[ProductOut | None, str | None]:
    """Query Open Food Facts API v3 (then v2 global fallback) for an unverified product draft."""
    clean_base = base_url.rstrip("/")
    v3_endpoint = f"{clean_base}/api/v3/product/{barcode}"
    payload, found, err_notice = _get_off_json(
        v3_endpoint,
        params={"cc": "eg", "lc": "ar", "fields": _OFF_FIELDS},
        timeout_seconds=timeout_seconds,
        client=client,
    )
    if err_notice is not None:
        return None, err_notice

    if found:
        product, notice = _parse_off_product(barcode, payload, clean_base=clean_base)
        if product is not None:
            return product, notice

    # Global v2 fallback without cc=eg filter (catches imported/international products cleanly)
    v2_endpoint = f"{clean_base}/api/v2/product/{barcode}.json"
    v2_payload, v2_found, v2_err = _get_off_json(
        v2_endpoint,
        params={"fields": _OFF_FIELDS},
        timeout_seconds=timeout_seconds,
        client=client,
    )
    if v2_err is not None:
        return None, v2_err
    if not v2_found:
        return None, None
    return _parse_off_product(barcode, v2_payload, clean_base=clean_base)


def resolve_barcode(
    conn: Any,
    raw_barcode: str,
    *,
    base_url: str = "https://world.openfoodfacts.org",
    timeout_seconds: float = 10.0,
    client: httpx.Client | None = None,
) -> BarcodeLookupResponse:
    """Resolve a scanned barcode via local catalog first, then Open Food Facts fallback."""
    barcode = normalize_barcode(raw_barcode)

    catalog_hit = lookup_barcode_in_db(conn, barcode)
    if catalog_hit is not None:
        product, latest_price = catalog_hit
        return BarcodeLookupResponse(
            barcode=barcode,
            source="catalog",
            product=product,
            latest_price=latest_price,
            is_estimated=product.is_estimated,
            is_verified=product.is_verified,
            notice=None,
        )

    last_notice: str | None = None
    for candidate in _barcode_candidates(barcode):
        off_product, notice = fetch_open_food_facts(
            candidate,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            client=client,
        )
        if off_product is not None:
            return BarcodeLookupResponse(
                barcode=barcode,
                source="open_food_facts",
                product=off_product,
                latest_price=None,
                is_estimated=True,
                is_verified=False,
                notice=notice,
            )
        if notice is not None:
            last_notice = notice
            if notice == OFF_UNAVAILABLE_NOTICE:
                break

    return BarcodeLookupResponse(
        barcode=barcode,
        source="not_found",
        product=None,
        latest_price=None,
        is_estimated=False,
        is_verified=False,
        notice=last_notice,
    )
