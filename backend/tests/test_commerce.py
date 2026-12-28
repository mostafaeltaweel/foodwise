"""Unit & route tests for strict Copilot auth gate and Storefront/Cart/Checkout APIs."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.auth import AuthenticatedUser, get_current_user
from app.config import Settings, get_settings
from app.main import create_app, get_db_pool
from app.schemas import CartItemUpsert, CheckoutCreate
from app.services.commerce import (
    CartEmptyError,
    OfferOutOfStockError,
    checkout_open_cart,
    upsert_cart_item,
)


def _fake_settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql://postgres:test-pass@localhost:5432/foodwise",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="test-anon-key",
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _mock_pool(conn):
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conn
    pool.connection.return_value.__exit__.return_value = False
    return pool


def test_copilot_requires_authentication_401() -> None:
    app = create_app(manage_pool=False)
    conn = MagicMock()
    app.dependency_overrides[get_settings] = _fake_settings
    app.dependency_overrides[get_db_pool] = lambda: _mock_pool(conn)
    client = TestClient(app)

    res = client.post("/api/v1/copilot/ask", json={"query_text": "غداء سريع"})
    assert res.status_code == 401


def test_copilot_allows_authenticated_user() -> None:
    app = create_app(manage_pool=False)
    user_id = uuid4()
    app.dependency_overrides[get_settings] = _fake_settings
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=user_id, email="user@example.com"
    )
    app.dependency_overrides[get_db_pool] = lambda: _mock_pool(MagicMock())
    client = TestClient(app)

    # Empty vague prompt triggers fast clarification short-circuit without LLM call
    res = client.post("/api/v1/copilot/ask", json={"query_text": "hi"})
    assert res.status_code == 200
    assert res.json()["needs_clarification"] is True


def test_public_stores_route_returns_delivery_fee() -> None:
    app = create_app(manage_pool=False)
    conn = MagicMock()
    store_id = uuid4()
    conn.execute.return_value.fetchall.return_value = [
        {
            "id": store_id,
            "name_ar": "ماركت فود وايز — القاهرة",
            "name_en": "FoodWise Market — Cairo",
            "delivery_fee_egp": Decimal("25.00"),
        }
    ]
    app.dependency_overrides[get_db_pool] = lambda: _mock_pool(conn)
    client = TestClient(app)

    res = client.get("/api/v1/stores")
    assert res.status_code == 200
    body = res.json()
    assert len(body) == 1
    assert body[0]["name_en"] == "FoodWise Market — Cairo"
    assert body[0]["delivery_fee_egp"] == "25.00"


def test_upsert_cart_rejects_qty_above_sellable_stock() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {
        "store_offer_id": uuid4(),
        "price_egp": Decimal("50.00"),
        "markdown_pct": Decimal("0.00"),
        "sellable_qty": 2,
        "is_available": True,
    }

    with pytest.raises(OfferOutOfStockError):
        upsert_cart_item(
            conn,
            uuid4(),
            uuid4(),
            uuid4(),
            CartItemUpsert(store_offer_id=uuid4(), qty=5),
        )


def test_checkout_open_cart_computes_exact_decimal_totals_and_hides_cost() -> None:
    user_id = uuid4()
    hh_id = uuid4()
    store_id = uuid4()
    cart_id = uuid4()
    offer_id = uuid4()
    product_id = uuid4()
    address_id = uuid4()
    order_id = uuid4()
    now = _now()

    conn = MagicMock()

    # Sequence of queries inside checkout_open_cart
    def fake_execute(sql: str, params=None):
        res = MagicMock()
        if "FROM public.carts" in sql:
            res.fetchone.return_value = {
                "id": cart_id,
                "household_id": hh_id,
                "store_id": store_id,
                "user_id": user_id,
                "status": "open",
            }
        elif "FROM public.cart_items" in sql:
            res.fetchall.return_value = [
                {
                    "store_offer_id": offer_id,
                    "qty": 2,
                    "product_id": product_id,
                    "price_egp": Decimal("100.00"),
                    "cost_price_egp": Decimal("75.00"),
                    "markdown_pct": Decimal("10.00"),
                    "is_active": True,
                }
            ]
        elif "FROM public.customer_addresses" in sql:
            res.fetchone.return_value = {
                "id": address_id,
                "label": "home",
                "district": "المعادي",
                "street": "شارع 9",
                "building": "12",
                "floor": "3",
                "apartment": "7",
                "landmark": "بجوار المسجد",
                "phone": "01000000000",
                "lat": Decimal("29.960000"),
                "lng": Decimal("31.250000"),
            }
        elif "FROM public.v_public_stores" in sql:
            res.fetchone.return_value = {"customer_delivery_fee_egp": Decimal("25.00")}
        elif "INSERT INTO public.orders" in sql:
            # Verify gross=200.00, delivery=25.00, payable=205.00 (200 - 20 markdown + 25)
            assert params[7] == Decimal("200.00")
            assert params[8] == Decimal("25.00")
            assert params[9] == Decimal("205.00")
            res.fetchone.return_value = {
                "id": order_id,
                "order_number": "FW-20261228-ABC123",
                "store_id": store_id,
                "household_id": hh_id,
                "status": "pending",
                "payment_method": "cod",
                "gross_sales_egp": Decimal("200.00"),
                "order_discount_egp": Decimal("0.00"),
                "customer_delivery_fee_egp": Decimal("25.00"),
                "payable_total_egp": Decimal("205.00"),
                "created_at": now,
            }
        elif "INSERT INTO public.order_items" in sql:
            res.fetchone.return_value = {
                "id": uuid4(),
                "product_id": product_id,
                "qty": 2,
                "picked_qty": 0,
                "unit_price_egp": Decimal("100.00"),
                "item_discount_egp": Decimal("20.00"),
            }
        return res

    conn.execute.side_effect = fake_execute

    with patch("app.services.commerce.reserve_checkout_inventory", return_value=(MagicMock(),)) as mock_reserve:
        order = checkout_open_cart(
            conn,
            actor_user_id=user_id,
            household_id=hh_id,
            store_id=store_id,
            payload=CheckoutCreate(address_id=address_id, payment_method="cod"),
        )

    assert mock_reserve.called
    assert order.payable_total_egp == Decimal("205.00")
    assert order.reservations_count == 1
    dumped = order.model_dump()
    assert "unit_cost_egp" not in dumped["items"][0]


def test_checkout_empty_cart_raises() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    with pytest.raises(CartEmptyError):
        checkout_open_cart(
            conn,
            actor_user_id=uuid4(),
            household_id=uuid4(),
            store_id=uuid4(),
            payload=CheckoutCreate(address_id=uuid4(), payment_method="cod"),
        )
