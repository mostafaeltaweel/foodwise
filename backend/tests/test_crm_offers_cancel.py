"""Unit & route smoke tests for 0003n CRM, notifications, targeted/automated offers & cancel."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app import main
from app.auth import AuthenticatedUser
from app.schemas import (
    CustomerCrmSummaryOut,
    NotificationOut,
    OfferAutomationOut,
    StoreFeatureFlags,
    StoreOfferPromoOut,
)
from app.services.crm import classify_customer_segment, compute_best_offer_discount


def test_enable_automated_offers_defaults_true() -> None:
    assert StoreFeatureFlags().enable_automated_offers is True


def test_classify_customer_segment_rules() -> None:
    now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert classify_customer_segment(
        delivered_count=0, total_spent_egp=Decimal("0.00"), last_order_at=None, now=now
    ) == "new"
    assert classify_customer_segment(
        delivered_count=1, total_spent_egp=Decimal("120.00"), last_order_at=now - timedelta(days=3), now=now
    ) == "new"
    assert classify_customer_segment(
        delivered_count=3, total_spent_egp=Decimal("450.00"), last_order_at=now - timedelta(days=5), now=now
    ) == "occasional"
    assert classify_customer_segment(
        delivered_count=5, total_spent_egp=Decimal("500.00"), last_order_at=now - timedelta(days=2), now=now
    ) == "vip"
    assert classify_customer_segment(
        delivered_count=2, total_spent_egp=Decimal("1500.00"), last_order_at=now - timedelta(days=40), now=now
    ) == "vip"
    assert classify_customer_segment(
        delivered_count=2, total_spent_egp=Decimal("250.00"), last_order_at=now - timedelta(days=25), now=now
    ) == "at_risk"


def test_compute_best_offer_discount_decimal_precision() -> None:
    sku_a = uuid4()
    sku_b = uuid4()
    cart_items = [
        {"store_offer_id": sku_a, "line_total_egp": Decimal("100.00")},
        {"store_offer_id": sku_b, "line_total_egp": Decimal("50.00")},
    ]
    subtotal = Decimal("150.00")

    offers = [
        # Cart-wide 10% = 15.00
        {
            "id": uuid4(),
            "title_ar": "خصم 10%",
            "store_offer_id": None,
            "discount_type": "percent",
            "discount_value": Decimal("10.00"),
            "min_order_egp": Decimal("100.00"),
        },
        # Product-specific 25% on sku_a (100.00) = 25.00 -> WINS!
        {
            "id": uuid4(),
            "title_ar": "خصم 25% على المنتج أ",
            "store_offer_id": sku_a,
            "discount_type": "percent",
            "discount_value": Decimal("25.00"),
            "min_order_egp": Decimal("0.00"),
        },
        # Cart-wide fixed 50.00 but requires min 300.00 -> INELIGIBLE
        {
            "id": uuid4(),
            "title_ar": "خصم 50 جنيه",
            "store_offer_id": None,
            "discount_type": "fixed",
            "discount_value": Decimal("50.00"),
            "min_order_egp": Decimal("300.00"),
        },
    ]

    best, discount = compute_best_offer_discount(offers, cart_items, subtotal)
    assert best is not None
    assert best["title_ar"] == "خصم 25% على المنتج أ"
    assert discount == Decimal("25.00")


def test_compute_best_offer_discount_caps_at_sku_line_total() -> None:
    sku_a = uuid4()
    sku_other = uuid4()
    cart_items = [{"store_offer_id": sku_a, "line_total_egp": Decimal("30.00")}]

    offers = [
        # Product not in cart -> skipped
        {
            "id": uuid4(),
            "store_offer_id": sku_other,
            "discount_type": "fixed",
            "discount_value": Decimal("20.00"),
            "min_order_egp": Decimal("0.00"),
        },
        # Fixed 50 on 30.00 SKU line -> capped at 30.00
        {
            "id": uuid4(),
            "store_offer_id": sku_a,
            "discount_type": "fixed",
            "discount_value": Decimal("50.00"),
            "min_order_egp": Decimal("0.00"),
        },
    ]

    best, discount = compute_best_offer_discount(offers, cart_items, Decimal("30.00"))
    assert best is not None
    assert discount == Decimal("30.00")


def test_0003n_routes_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    store_id = uuid4()
    household_id = uuid4()
    order_id = uuid4()
    notif_id = uuid4()
    offer_id = uuid4()
    rule_id = uuid4()
    now = datetime.now(timezone.utc)
    user = AuthenticatedUser(id=uuid4(), email="admin@test.local")

    @contextmanager
    def _fake_tx(*_a: Any, **_k: Any):
        yield MagicMock()

    sample_notif = NotificationOut(
        id=notif_id,
        user_id=user.id,
        notification_type="feedback_reply",
        title="رد الإدارة",
        body="شكرًا لملاحظتك!",
        created_at=now,
    )
    sample_cust = CustomerCrmSummaryOut(
        user_id=user.id,
        full_name="مصطفى",
        customer_segment="vip",
        computed_segment="vip",
        orders_count=5,
        delivered_count=5,
        total_spent_egp=Decimal("1600.00"),
        last_order_at=now,
    )
    sample_offer = StoreOfferPromoOut(
        id=offer_id,
        store_id=store_id,
        title_ar="عرض خاص",
        discount_type="percent",
        discount_value=Decimal("10.00"),
        min_order_egp=Decimal("0.00"),
        max_uses_per_user=1,
        valid_from=now,
        valid_until=now + timedelta(days=7),
        is_active=True,
        created_at=now,
    )
    sample_rule = OfferAutomationOut(
        id=rule_id,
        store_id=store_id,
        name_ar="مكافأة أول طلب",
        trigger_type="first_order_delivered",
        trigger_threshold=1,
        discount_type="percent",
        discount_value=Decimal("10.00"),
        min_order_egp=Decimal("0.00"),
        valid_days=7,
        notif_title_ar="هديتك",
        notif_body_ar="مبروك!",
        is_active=True,
        created_at=now,
        updated_at=now,
    )

    app = main.create_app(
        manage_pool=False,
        cors_origins=["https://foodwise.mostafa-eltaweel000.workers.dev"],
    )
    app.dependency_overrides[main.get_db_pool] = lambda: object()
    app.dependency_overrides[main.get_current_user] = lambda: user

    monkeypatch.setattr(main.db, "rls_transaction", _fake_tx)
    monkeypatch.setattr(main.db, "backend_write_transaction", _fake_tx)
    monkeypatch.setattr(main.db, "ops_write_transaction", _fake_tx)
    monkeypatch.setattr(main, "list_my_notifications", lambda _c, **_k: [sample_notif])
    monkeypatch.setattr(main, "mark_notification_read", lambda _c, **_k: True)
    monkeypatch.setattr(main, "mark_all_notifications_read", lambda _c, **_k: 2)
    monkeypatch.setattr(main, "list_eligible_offers_for_customer", lambda _c, **_k: [])
    monkeypatch.setattr(main, "cancel_customer_order", lambda _c, **_k: {"order_id": str(order_id), "status": "cancelled"})
    monkeypatch.setattr(main, "cancel_store_order", lambda _c, **_k: {"order_id": str(order_id), "status": "cancelled"})
    monkeypatch.setattr(main, "list_store_customers_crm", lambda _c, **_k: [sample_cust])
    monkeypatch.setattr(main, "send_admin_notification", lambda _c, **_k: {"sent_count": 1})
    monkeypatch.setattr(main, "list_admin_offers", lambda _c, **_k: [sample_offer])
    monkeypatch.setattr(main, "create_admin_offer", lambda _c, **_k: sample_offer)
    monkeypatch.setattr(main, "update_admin_offer", lambda _c, **_k: sample_offer)
    monkeypatch.setattr(main, "delete_admin_offer", lambda _c, **_k: {"deleted": True})
    monkeypatch.setattr(main, "list_offer_automations", lambda _c, **_k: [sample_rule])
    monkeypatch.setattr(main, "create_offer_automation", lambda _c, **_k: sample_rule)
    monkeypatch.setattr(main, "update_offer_automation", lambda _c, **_k: sample_rule)
    monkeypatch.setattr(main, "delete_offer_automation", lambda _c, **_k: {"deleted": True})
    monkeypatch.setattr(
        main,
        "_get_actor_permissions",
        lambda _c, _s, _u: (
            "store_admin",
            type(
                "P",
                (),
                {
                    "can_view_costs": True,
                    "can_edit_prices": True,
                    "can_manage_staff": True,
                    "can_cancel_orders": True,
                },
            )(),
        ),
    )

    client = TestClient(app)
    assert client.get("/api/v1/notifications").status_code == 200
    assert client.post(f"/api/v1/notifications/{notif_id}/read").status_code == 200
    assert client.post("/api/v1/notifications/read-all").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/my-offers").status_code == 200
    assert client.post(f"/api/v1/households/{household_id}/orders/{order_id}/cancel", json={"reason": "test"}).status_code == 200
    assert client.post(f"/api/v1/stores/{store_id}/picker/orders/{order_id}/cancel", json={"reason": "test"}).status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/customers").status_code == 200
    assert client.post(
        f"/api/v1/stores/{store_id}/admin/notifications/send",
        json={"customer_segment": "vip", "title": "عرض", "body": "تفاصيل"},
    ).status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/offers-promo").status_code == 200
    assert client.post(
        f"/api/v1/stores/{store_id}/admin/offers-promo",
        json={
            "title_ar": "خصم خاص",
            "discount_type": "percent",
            "discount_value": "10.00",
        },
    ).status_code == 201
    assert client.patch(
        f"/api/v1/stores/{store_id}/admin/offers-promo/{offer_id}",
        json={"is_active": False},
    ).status_code == 200
    assert client.delete(f"/api/v1/stores/{store_id}/admin/offers-promo/{offer_id}").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/automations").status_code == 200
    assert client.post(
        f"/api/v1/stores/{store_id}/admin/automations",
        json={
            "name_ar": "مكافأة أول طلب",
            "trigger_type": "first_order_delivered",
            "discount_type": "percent",
            "discount_value": "10.00",
            "notif_title_ar": "هديتك",
            "notif_body_ar": "مبروك!",
        },
    ).status_code == 201
    assert client.patch(
        f"/api/v1/stores/{store_id}/admin/automations/{rule_id}",
        json={"is_active": False},
    ).status_code == 200
    assert client.delete(f"/api/v1/stores/{store_id}/admin/automations/{rule_id}").status_code == 200
