"""Offline unit tests for barcode lookup and resilient Open Food Facts fallback."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.services.barcode import (
    OFF_ESTIMATED_NOTICE,
    OFF_UNAVAILABLE_NOTICE,
    USER_AGENT,
    normalize_barcode,
    parse_off_pack_size,
    resolve_barcode,
)


class _FakeResult:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def fetchone(self) -> dict[str, Any] | None:
        return self._row


class _FakeConn:
    def __init__(
        self,
        product_row: dict[str, Any] | None = None,
        price_row: dict[str, Any] | None = None,
    ) -> None:
        self._product_row = product_row
        self._price_row = price_row

    def execute(self, query: str, params: Any = None) -> _FakeResult:
        if "FROM public.products" in query:
            return _FakeResult(self._product_row)
        if "FROM public.product_prices" in query:
            return _FakeResult(self._price_row)
        raise AssertionError(f"Unexpected SQL query: {query}")


def _catalog_rows() -> tuple[dict[str, Any], dict[str, Any]]:
    pid = uuid4()
    now = datetime.now(timezone.utc)
    product_row = {
        "id": pid,
        "barcode": "6221000000012",
        "name_ar": "لبن جهينة كامل الدسم",
        "name_en": "Juhayna Full Cream Milk",
        "brand": "Juhayna",
        "category": "dairy",
        "pack_size_value": Decimal("1000.00"),
        "pack_size_unit": "ml",
        "pack_size_canonical_g_ml": Decimal("1000.00"),
        "is_perishable": True,
        "image_url": None,
        "data_source": "local_store",
        "source_url": None,
        "is_estimated": False,
        "is_verified": True,
    }
    price_row = {
        "id": uuid4(),
        "product_id": pid,
        "store_id": None,
        "price": Decimal("45.00"),
        "currency": "EGP",
        "package_quantity": Decimal("1.00"),
        "unit": "l",
        "price_per_100_base": Decimal("4.5000"),
        "observed_at": now,
        "source": "manual_store",
        "submitted_by": None,
        "is_verified": True,
        "created_at": now,
    }
    return product_row, price_row


def test_normalize_barcode_trims_valid_digits() -> None:
    assert normalize_barcode("  6221000000012  ") == "6221000000012"
    assert normalize_barcode("12345678") == "12345678"


@pytest.mark.parametrize(
    "bad_barcode",
    ["", "   ", "1234567", "../etc/passwd", "622100000001a", "6221 000000012", "1" * 33],
)
def test_normalize_barcode_rejects_malformed_values(bad_barcode: str) -> None:
    with pytest.raises(ValueError, match="8 to 32"):
        normalize_barcode(bad_barcode)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"product_quantity": "500", "product_quantity_unit": "g"}, (Decimal("500.00"), "g", Decimal("500.00"))),
        ({"product_quantity": "1.5", "product_quantity_unit": "kg"}, (Decimal("1500.00"), "g", Decimal("1500.00"))),
        ({"product_quantity": 1, "product_quantity_unit": "l"}, (Decimal("1000.00"), "ml", Decimal("1000.00"))),
        ({"quantity": "250 ml"}, (Decimal("250.00"), "ml", Decimal("250.00"))),
        ({"quantity": "0,5 kg"}, (Decimal("500.00"), "g", Decimal("500.00"))),
        ({"quantity": "6 pcs"}, (Decimal("6.00"), "pcs", None)),
        ({"quantity": "unknown"}, (Decimal("1.00"), "pcs", None)),
        ({}, (Decimal("1.00"), "pcs", None)),
    ],
)
def test_parse_off_pack_size(
    data: dict[str, Any],
    expected: tuple[Decimal, str, Decimal | None],
) -> None:
    assert parse_off_pack_size(data) == expected


def test_resolve_barcode_catalog_hit_skips_http_and_returns_price() -> None:
    product_row, price_row = _catalog_rows()

    def forbid_http(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"HTTP must not be called on catalog hit: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(forbid_http)) as client:
        res = resolve_barcode(_FakeConn(product_row, price_row), "6221000000012", client=client)

    assert res.source == "catalog"
    assert res.product is not None and res.product.id == product_row["id"]
    assert res.latest_price is not None and res.latest_price.price == Decimal("45.00")
    assert res.is_verified is True
    assert res.is_estimated is False
    assert res.notice is None


def test_resolve_barcode_catalog_hit_without_price() -> None:
    product_row, _ = _catalog_rows()
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as client:
        res = resolve_barcode(_FakeConn(product_row, None), "6221000000012", client=client)

    assert res.source == "catalog"
    assert res.latest_price is None


def test_resolve_barcode_off_fallback_sets_estimated_unverified_and_unpriced() -> None:
    captured_headers: dict[str, str] = {}

    def off_handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "status": 1,
                "product": {
                    "product_name_ar": "زبادي طبيعي",
                    "product_name_en": "Plain Yogurt",
                    "brands": "Danone, Egypt",
                    "categories_tags": ["en:yogurts"],
                    "quantity": "105 g",
                    "image_front_url": "https://images.openfoodfacts.org/yogurt.jpg",
                },
            },
        )

    with httpx.Client(transport=httpx.MockTransport(off_handler)) as client:
        res = resolve_barcode(_FakeConn(), "6221000000099", client=client)

    assert captured_headers.get("user-agent") == USER_AGENT
    assert res.source == "open_food_facts"
    assert res.is_estimated is True
    assert res.is_verified is False
    assert res.latest_price is None
    assert res.notice == OFF_ESTIMATED_NOTICE
    assert res.product is not None
    assert res.product.id is None
    assert res.product.name_ar == "زبادي طبيعي"
    assert res.product.brand == "Danone"
    assert res.product.category == "yogurts"
    assert res.product.pack_size_value == Decimal("105.00")
    assert res.product.pack_size_unit == "g"
    assert res.product.source_url == "https://world.openfoodfacts.org/product/6221000000099"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404),
        httpx.Response(200, json={"status": 0, "status_verbose": "product not found"}),
    ],
)
def test_resolve_barcode_off_not_found_returns_clean_not_found(response: httpx.Response) -> None:
    with httpx.Client(transport=httpx.MockTransport(lambda r: response)) as client:
        res = resolve_barcode(_FakeConn(), "6221000000088", client=client)

    assert res.source == "not_found"
    assert res.product is None
    assert res.latest_price is None
    assert res.notice is None


@pytest.mark.parametrize("mode", ["timeout", "http_500", "invalid_json"])
def test_resolve_barcode_off_outages_degrade_gracefully(mode: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if mode == "http_500":
            return httpx.Response(500, text="Internal Server Error")
        return httpx.Response(200, content=b"{not-valid-json", headers={"content-type": "application/json"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = resolve_barcode(_FakeConn(), "6221000000077", client=client)

    assert res.source == "not_found"
    assert res.product is None
    assert res.latest_price is None
    assert res.notice == OFF_UNAVAILABLE_NOTICE


def test_resolve_barcode_upca_matches_leading_zero_ean13_in_db() -> None:
    product_row, price_row = _catalog_rows()
    product_row["barcode"] = "0012345678905"
    seen_params: list[Any] = []

    class _RecordingConn(_FakeConn):
        def execute(self, query: str, params: Any = None) -> _FakeResult:
            if "FROM public.products" in query:
                seen_params.append(params)
            return super().execute(query, params)

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as client:
        res = resolve_barcode(_RecordingConn(product_row, price_row), "012345678905", client=client)

    assert res.source == "catalog"
    assert seen_params and "0012345678905" in seen_params[0][0]


def test_resolve_barcode_off_v3_404_falls_back_to_v2_and_french_name() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "/api/v3/" in str(request.url):
            return httpx.Response(404)
        if "/api/v2/product/012345678905.json" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "product": {
                        "product_name_fr": "Biscuit au Chocolat",
                        "brands": "LU",
                        "quantity": "150 g",
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = resolve_barcode(_FakeConn(), "012345678905", client=client)

    assert res.source == "open_food_facts"
    assert res.is_estimated is True
    assert res.is_verified is False
    assert res.latest_price is None
    assert res.product is not None
    assert res.product.name_ar == "Biscuit au Chocolat"
    assert res.product.brand == "LU"
    assert any("/api/v2/" in u for u in seen_urls)


def test_resolve_barcode_off_tries_ean13_candidate_for_upca() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "0012345678905" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "product": {"product_name_en": "Organic Oats", "quantity": "500 g"},
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = resolve_barcode(_FakeConn(), "012345678905", client=client)

    assert res.source == "open_food_facts"
    assert res.product is not None
    assert res.product.name_ar == "Organic Oats"
