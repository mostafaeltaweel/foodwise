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
    CommerceError,
    OfferOutOfStockError,
    checkout_open_cart,
    sync_order_to_inventory,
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
            # Verify gross=200.00, order_discount=0.00, delivery=25.00, payable=205.00 (200 - 20 markdown + 25)
            assert params[7] == Decimal("200.00")
            assert params[8] == Decimal("0.00")
            assert params[9] == Decimal("25.00")
            assert params[10] == Decimal("205.00")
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
        elif "UPDATE public.orders" in sql:
            res.fetchone.return_value = {"status": "confirmed"}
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
    # With require_manual_order_confirm=True (new default in 0003l), COD orders start pending for store review.
    assert order.status == "pending"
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


def test_sync_order_to_inventory_happy_path_decimal_pack_qty() -> None:
    user_id = uuid4()
    hh_id = uuid4()
    order_id = uuid4()
    product_id = uuid4()
    ingredient_id = uuid4()
    batch_id = uuid4()
    now = _now()

    conn = MagicMock()

    def fake_execute(sql: str, params=None):
        res = MagicMock()
        if "FROM public.orders" in sql:
            res.fetchone.return_value = {"id": order_id, "status": "confirmed"}
        elif "FROM public.order_inventory_syncs" in sql:
            res.fetchone.return_value = None
        elif "FROM public.v_customer_order_items" in sql:
            res.fetchall.return_value = [
                {
                    "product_id": product_id,
                    "qty": 2,
                    "name_ar": "لبن جهينة",
                    "name_en": "Juhayna full cream milk",
                    "pack_size_value": Decimal("1000.00"),
                    "pack_size_unit": "ml",
                    "ingredient_id": ingredient_id,
                }
            ]
        elif "FROM public.ingredients" in sql:
            res.fetchone.return_value = {
                "id": ingredient_id,
                "canonical_unit": "ml",
                "default_storage": "fridge",
                "name_ar": "حليب كامل الدسم",
                "name_en": "Whole Milk",
            }
        elif "INSERT INTO public.order_inventory_syncs" in sql:
            res.fetchone.return_value = {"order_id": order_id}
        elif "INSERT INTO public.user_inventory" in sql:
            # 1000.00 * 2 = 2000.000 ml, expires_at stays NULL (derived unknown)
            assert params[3] == Decimal("2000.000")
            assert params[4] == "ml"
            res.fetchone.return_value = {"id": batch_id}
        elif "FROM public.v_user_inventory_status" in sql:
            res.fetchone.return_value = {
                "id": batch_id,
                "household_id": hh_id,
                "ingredient_id": ingredient_id,
                "ingredient_name_ar": "حليب كامل الدسم",
                "ingredient_name_en": "Whole Milk",
                "product_id": product_id,
                "quantity": Decimal("2000.000"),
                "unit": "ml",
                "canonical_qty": Decimal("2000.000"),
                "canonical_unit": "ml",
                "purchased_at": now.date(),
                "expires_at": None,
                "storage_location": "fridge",
                "opened_at": None,
                "is_opened": False,
                "identity_confidence": "confirmed",
                "verification_status": "unverified",
                "source": "store_order",
                "derived_expiry_status": "unknown",
                "days_until_expiry": None,
                "created_at": now,
                "updated_at": now,
            }
        return res

    conn.execute.side_effect = fake_execute
    out = sync_order_to_inventory(
        conn,
        actor_user_id=user_id,
        household_id=hh_id,
        order_id=order_id,
    )
    assert out.already_synced is False
    assert len(out.added_batches) == 1
    assert out.added_batches[0].canonical_qty == Decimal("2000.000")
    assert out.added_batches[0].derived_expiry_status == "unknown"
    assert out.added_batches[0].source == "store_order"
    assert out.skipped_items == []


def test_sync_order_to_inventory_idempotent_repeat() -> None:
    order_id = uuid4()
    conn = MagicMock()

    def fake_execute(sql: str, params=None):
        res = MagicMock()
        if "FROM public.orders" in sql:
            res.fetchone.return_value = {"id": order_id, "status": "confirmed"}
        elif "FROM public.order_inventory_syncs" in sql:
            res.fetchone.return_value = {"order_id": order_id}
        return res

    conn.execute.side_effect = fake_execute
    out = sync_order_to_inventory(
        conn,
        actor_user_id=uuid4(),
        household_id=uuid4(),
        order_id=order_id,
    )
    assert out.already_synced is True
    assert out.added_batches == []


def test_sync_order_to_inventory_rejects_cancelled_order() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {"id": uuid4(), "status": "cancelled"}
    with pytest.raises(CommerceError):
        sync_order_to_inventory(
            conn,
            actor_user_id=uuid4(),
            household_id=uuid4(),
            order_id=uuid4(),
        )


def test_sync_order_to_inventory_skips_unmatched_product() -> None:
    order_id = uuid4()
    conn = MagicMock()

    def fake_execute(sql: str, params=None):
        res = MagicMock()
        if "FROM public.orders" in sql:
            res.fetchone.return_value = {"id": order_id, "status": "pending"}
        elif "FROM public.order_inventory_syncs" in sql:
            res.fetchone.return_value = None
        elif "FROM public.v_customer_order_items" in sql:
            res.fetchall.return_value = [
                {
                    "product_id": uuid4(),
                    "qty": 1,
                    "name_ar": "منتج خاص غير مرتبط",
                    "name_en": "Unknown Mystery Item",
                    "pack_size_value": Decimal("1.00"),
                    "pack_size_unit": "pcs",
                    "ingredient_id": None,
                }
            ]
        elif "FROM public.ingredients" in sql:
            res.fetchone.return_value = None
        return res

    conn.execute.side_effect = fake_execute
    out = sync_order_to_inventory(
        conn,
        actor_user_id=uuid4(),
        household_id=uuid4(),
        order_id=order_id,
    )
    assert out.already_synced is False
    assert out.added_batches == []
    assert out.skipped_items == ["منتج خاص غير مرتبط"]
