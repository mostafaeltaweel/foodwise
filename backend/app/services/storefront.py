"""Public, customer-safe store offer queries.

All availability comes from `v_public_store_offers`, which exposes verified
sellable quantity and keeps internal cost and stock counters out of the result.
Prices remain `Decimal` values so markdown totals are deterministic.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from uuid import UUID

from app.schemas import ProductOut

_PRICE_QUANT = Decimal("0.01")
_PERCENT_BASE = Decimal("100")


@dataclass(frozen=True, slots=True)
class StorefrontOffer:
    """A customer-visible offer with its computed checkout price."""

    store_offer_id: UUID
    store_id: UUID
    product: ProductOut
    price_egp: Decimal
    markdown_pct: Decimal
    sell_price_egp: Decimal
    sellable_qty: int
    last_updated: datetime


@dataclass(frozen=True, slots=True)
class PublicStore:
    """Minimal public store identity used to select a storefront."""

    id: UUID
    name_ar: str
    name_en: str | None


def _escape_ilike(value: str) -> str:
    """Treat user-supplied `%`, `_` and backslashes as literal search text."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _offer_conditions(
    store_id: UUID,
    *,
    query: str | None,
    category: str | None,
) -> tuple[list[str], list[Any]]:
    conditions = ["so.store_id = %s", "so.is_available = true"]
    params: list[Any] = [store_id]

    clean_category = category.strip() if category is not None else ""
    clean_query = query.strip() if query is not None else ""
    if clean_category:
        conditions.append("lower(p.category) = lower(%s)")
        params.append(clean_category)
    if clean_query:
        pattern = f"%{_escape_ilike(clean_query)}%"
        conditions.append(
            "(p.name_ar ILIKE %s ESCAPE '\\' "
            "OR p.name_en ILIKE %s ESCAPE '\\' "
            "OR coalesce(p.brand, '') ILIKE %s ESCAPE '\\')"
        )
        params.extend((pattern, pattern, pattern))
    return conditions, params


def list_public_stores(conn: Any) -> list[PublicStore]:
    """Return active stores visible to anonymous storefront customers."""
    rows = conn.execute(
        """
        SELECT id, name_ar, name_en
        FROM public.stores
        WHERE is_active = true
        ORDER BY name_ar ASC, id ASC
        """
    ).fetchall()
    return [
        PublicStore(id=row["id"], name_ar=row["name_ar"], name_en=row["name_en"])
        for row in rows
    ]


def list_storefront_categories(conn: Any, store_id: UUID) -> list[str]:
    """Return categories with currently sellable offers for one public store."""
    rows = conn.execute(
        """
        SELECT DISTINCT p.category
        FROM public.v_public_store_offers so
        JOIN public.products p ON p.id = so.product_id
        WHERE so.store_id = %s AND so.is_available = true
        ORDER BY p.category ASC
        """,
        (store_id,),
    ).fetchall()
    return [row["category"] for row in rows]


def _sell_price(price: Decimal, markdown_pct: Decimal) -> Decimal:
    """Calculate the final customer price using exact decimal arithmetic."""
    return (price * (_PERCENT_BASE - markdown_pct) / _PERCENT_BASE).quantize(
        _PRICE_QUANT,
        rounding=ROUND_HALF_UP,
    )


def _offer_from_row(row: Mapping[str, Any]) -> StorefrontOffer:
    price = row["price_egp"]
    markdown_pct = row["markdown_pct"]
    product = ProductOut.model_validate(
        {
            "id": row["product_id"],
            "barcode": row["barcode"],
            "name_ar": row["name_ar"],
            "name_en": row["name_en"],
            "brand": row["brand"],
            "category": row["category"],
            "pack_size_value": row["pack_size_value"],
            "pack_size_unit": row["pack_size_unit"],
            "pack_size_canonical_g_ml": row["pack_size_canonical_g_ml"],
            "is_perishable": row["is_perishable"],
            "image_url": row["image_url"],
            "data_source": row["data_source"],
            "source_url": row["source_url"],
            "is_estimated": row["is_estimated"],
            "is_verified": row["is_verified"],
        }
    )
    return StorefrontOffer(
        store_offer_id=row["store_offer_id"],
        store_id=row["store_id"],
        product=product,
        price_egp=price,
        markdown_pct=markdown_pct,
        sell_price_egp=_sell_price(price, markdown_pct),
        sellable_qty=row["sellable_qty"],
        last_updated=row["last_updated"],
    )


def list_storefront_offers(
    conn: Any,
    store_id: UUID,
    *,
    query: str | None = None,
    category: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[StorefrontOffer]:
    """List active offers with sellable stock for the customer storefront.

    Callers should use an `anon` or `authenticated` RLS transaction. The query
    intentionally reads only public offer columns and product catalog fields;
    it never selects internal costs or the raw `available_qty` counter.
    """
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if offset < 0:
        raise ValueError("offset must be zero or greater")

    conditions, params = _offer_conditions(store_id, query=query, category=category)

    params.extend((limit, offset))
    rows = conn.execute(
        f"""
        SELECT
            so.store_offer_id,
            so.store_id,
            so.price_egp,
            so.markdown_pct,
            so.sellable_qty,
            so.last_updated,
            p.id AS product_id,
            p.barcode,
            p.name_ar,
            p.name_en,
            p.brand,
            p.category,
            p.pack_size_value,
            p.pack_size_unit,
            p.pack_size_canonical_g_ml,
            p.is_perishable,
            p.image_url,
            p.data_source,
            p.source_url,
            p.is_estimated,
            p.is_verified
        FROM public.v_public_store_offers so
        JOIN public.products p ON p.id = so.product_id
        WHERE {' AND '.join(conditions)}
        ORDER BY p.category ASC, p.name_ar ASC, so.store_offer_id ASC
        LIMIT %s OFFSET %s
        """,
        tuple(params),
    ).fetchall()
    return [_offer_from_row(row) for row in rows]


def count_storefront_offers(
    conn: Any,
    store_id: UUID,
    *,
    query: str | None = None,
    category: str | None = None,
) -> int:
    """Count all sellable offers matching the same filters as the list query."""
    conditions, params = _offer_conditions(store_id, query=query, category=category)
    row = conn.execute(
        f"""
        SELECT count(*) AS total_count
        FROM public.v_public_store_offers so
        JOIN public.products p ON p.id = so.product_id
        WHERE {' AND '.join(conditions)}
        """,
        tuple(params),
    ).fetchone()
    return int(row["total_count"])
