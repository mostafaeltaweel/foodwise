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


def _to_canonical_pack(value: Decimal, raw_unit: str) -> tuple[Decimal, CanonicalUnit, Decimal | None]:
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


def lookup_barcode_in_db(
    conn: Any,
    barcode: str,
) -> tuple[ProductOut, ProductPriceOut | None] | None:
    """Fetch a catalog product and its most recent price observation from PostgreSQL."""
    product_row = conn.execute(
        """
        SELECT
            id, barcode, name_ar, name_en, brand, category,
            pack_size_value, pack_size_unit, pack_size_canonical_g_ml,
            is_perishable, image_url, data_source, source_url,
            is_estimated, is_verified
        FROM public.products
        WHERE barcode = %s
        LIMIT 1
        """,
        (barcode,),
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


def fetch_open_food_facts(
    barcode: str,
    *,
    base_url: str = "https://world.openfoodfacts.org",
    timeout_seconds: float = 10.0,
    client: httpx.Client | None = None,
) -> tuple[ProductOut | None, str | None]:
    """Query Open Food Facts API v2 and return an unverified, unpriced ProductOut draft."""
    clean_base = base_url.rstrip("/")
    endpoint = f"{clean_base}/api/v2/product/{barcode}.json"
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}

    try:
        if client is not None:
            response = client.get(endpoint, headers=headers, timeout=timeout_seconds)
        else:
            with httpx.Client(timeout=timeout_seconds) as managed_client:
                response = managed_client.get(endpoint, headers=headers)

        if response.status_code == 404:
            return None, None
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None, OFF_UNAVAILABLE_NOTICE

    if not isinstance(payload, Mapping) or payload.get("status") != 1:
        return None, None

    product_data = payload.get("product")
    if not isinstance(product_data, Mapping):
        return None, None

    name_ar = (
        _clean_text(product_data.get("product_name_ar"), max_len=255)
        or _clean_text(product_data.get("product_name"), max_len=255)
        or _clean_text(product_data.get("generic_name_ar"), max_len=255)
        or _clean_text(product_data.get("generic_name"), max_len=255)
        or f"منتج ({barcode})"
    )
    name_en = (
        _clean_text(product_data.get("product_name_en"), max_len=255)
        or _clean_text(product_data.get("product_name"), max_len=255)
    )
    raw_brands = _clean_text(product_data.get("brands"))
    brand = raw_brands.split(",", 1)[0].strip() if raw_brands else None
    image_url = _clean_text(product_data.get("image_front_url")) or _clean_text(
        product_data.get("image_url")
    )
    pack_value, pack_unit, pack_canonical = parse_off_pack_size(product_data)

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
        is_perishable=False,
        image_url=image_url,
        data_source="off",
        source_url=f"{clean_base}/product/{barcode}",
        is_estimated=True,
        is_verified=False,
    )
    return product, OFF_ESTIMATED_NOTICE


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

    off_product, notice = fetch_open_food_facts(
        barcode,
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

    return BarcodeLookupResponse(
        barcode=barcode,
        source="not_found",
        product=None,
        latest_price=None,
        is_estimated=False,
        is_verified=False,
        notice=notice,
    )
