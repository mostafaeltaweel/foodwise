"""Unit & schema tests for Arabic-normalized search and custom pantry items."""

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.main import create_app, get_db_pool
from app.schemas import InventoryBatchCreate
from app.services.inventory import (
    _normalize_arabic_py,
    add_inventory_batch,
    delete_inventory_batch,
    search_ingredients,
)


def test_normalize_arabic_variants() -> None:
    assert _normalize_arabic_py("أوراك") == "اوراك"
    assert _normalize_arabic_py("إسفنج") == "اسفنج"
    assert _normalize_arabic_py("آيس") == "ايس"
    assert _normalize_arabic_py("ملوخية") == "ملوخيه"
    assert _normalize_arabic_py("مستوى") == "مستوي"
    assert _normalize_arabic_py("دَجَاجٌ") == "دجاج"


def test_inventory_batch_create_requires_xor_ingredient_or_custom() -> None:
    with pytest.raises(ValidationError):
        InventoryBatchCreate(
            quantity=Decimal("2"),
            unit="pcs",
            storage_location="fridge",
        )

    with pytest.raises(ValidationError):
        InventoryBatchCreate(
            ingredient_id=uuid4(),
            custom_item_name="بسطرمة بلدي",
            quantity=Decimal("250"),
            unit="g",
            storage_location="fridge",
        )

    custom_ok = InventoryBatchCreate(
        custom_item_name="بسطرمة بلدي",
        quantity=Decimal("0.25"),
        unit="kg",
        storage_location="fridge",
    )
    assert custom_ok.ingredient_id is None
    assert custom_ok.custom_item_name == "بسطرمة بلدي"


def test_search_ingredients_strips_definite_article_and_normalizes() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = []
    search_ingredients(conn, query="الملوخية", limit=10)
    sql, params = conn.execute.call_args.args
    assert "translate(lower(i.name_ar)" in sql
    assert "%الملوخيه%" in params
    assert "%ملوخيه%" in params


def test_add_custom_pantry_item_uses_si_sentinel_and_preserves_custom_name() -> None:
    hh_id = uuid4()
    sentinel_id = uuid4()
    batch_id = uuid4()
    conn = MagicMock()
    # 1st query: sentinel lookup; 2nd: insert RETURNING id; 3rd: view select
    conn.execute.return_value.fetchone.side_effect = [
        {"id": sentinel_id, "canonical_unit": "g"},
        {"id": batch_id},
        {
            "id": batch_id,
            "household_id": hh_id,
            "ingredient_id": sentinel_id,
            "custom_item_name": "جبنة رومي",
            "ingredient_name_ar": "جبنة رومي",
            "ingredient_name_en": "جبنة رومي",
            "product_id": None,
            "quantity": Decimal("0.500"),
            "unit": "kg",
            "canonical_qty": Decimal("500.000"),
            "canonical_unit": "g",
            "purchased_at": None,
            "expires_at": None,
            "storage_location": "fridge",
            "opened_at": None,
            "is_opened": False,
            "identity_confidence": "manual",
            "verification_status": "unverified",
            "source": "manual",
            "derived_expiry_status": "unknown",
            "days_until_expiry": None,
            "created_at": "2026-12-28T10:00:00Z",
            "updated_at": "2026-12-28T10:00:00Z",
        },
    ]

    out = add_inventory_batch(
        conn,
        hh_id,
        InventoryBatchCreate(
            custom_item_name="جبنة رومي",
            quantity=Decimal("0.5"),
            unit="kg",
            storage_location="fridge",
        ),
    )
    assert out.custom_item_name == "جبنة رومي"
    assert out.ingredient_name_ar == "جبنة رومي"
    assert out.canonical_qty == Decimal("500.000")
    assert out.canonical_unit == "g"
    assert out.derived_expiry_status == "unknown"


def test_add_custom_pantry_rejects_unverified_household_unit() -> None:
    conn = MagicMock()
    with pytest.raises(ValueError, match="SI units"):
        add_inventory_batch(
            conn,
            uuid4(),
            InventoryBatchCreate(
                custom_item_name="دقيق بلدي",
                quantity=Decimal("2"),
                unit="cup",
                storage_location="pantry",
            ),
        )


def test_delete_inventory_batch_blocks_when_consumption_logs_exist() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {"?column?": 1}
    with pytest.raises(ValueError, match="consumption logs"):
        delete_inventory_batch(conn, uuid4(), uuid4())


def test_inventory_delete_route_requires_auth() -> None:
    app = create_app(manage_pool=False)
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        database_url="postgresql://postgres:test-pass@localhost:5432/foodwise",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="test-anon-key",
    )
    app.dependency_overrides[get_db_pool] = lambda: MagicMock()
    client = TestClient(app)
    resp = client.delete(f"/api/v1/households/{uuid4()}/inventory/{uuid4()}")
    assert resp.status_code == 401
