"""Offline unit tests for MVP 1A Pydantic v2 schemas and safety invariants."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app import schemas


def _sample_product(data_source: str = "off", *, is_estimated: bool = True, is_verified: bool = False) -> schemas.ProductOut:
    return schemas.ProductOut(
        id=None if data_source == "off" else uuid4(),
        barcode="6221000000012",
        name_ar="لبن جهينة كامل الدسم",
        category="dairy",
        pack_size_value=Decimal("1000.00"),
        pack_size_unit="ml",
        data_source=data_source,
        is_estimated=is_estimated,
        is_verified=is_verified,
    )


def _sample_price(product_id=None) -> schemas.ProductPriceOut:
    now = datetime.now(timezone.utc)
    return schemas.ProductPriceOut(
        id=uuid4(),
        product_id=product_id or uuid4(),
        price=Decimal("45.00"),
        currency="EGP",
        package_quantity=Decimal("1.00"),
        unit="l",
        price_per_100_base=Decimal("4.5000"),
        observed_at=now,
        source="manual_store",
        is_verified=True,
        created_at=now,
    )


def test_product_price_create_uses_exact_decimal_and_defaults_egp() -> None:
    payload = schemas.ProductPriceCreate(
        product_id=uuid4(),
        price=Decimal("49.50"),
        package_quantity=Decimal("500.00"),
        unit="g",
    )
    assert payload.price == Decimal("49.50")
    assert payload.currency == "EGP"


@pytest.mark.parametrize(
    "overrides",
    [
        {"price": Decimal("0")},
        {"price": Decimal("-5.00")},
        {"package_quantity": Decimal("0")},
        {"currency": "egp"},
        {"unit": "cup"},
        {"is_verified": True},
        {"source": "admin"},
    ],
)
def test_product_price_create_rejects_invalid_or_extra_fields(overrides: dict[str, Any]) -> None:
    base = {
        "product_id": uuid4(),
        "price": Decimal("25.00"),
        "package_quantity": Decimal("500.00"),
        "unit": "g",
    }
    with pytest.raises(ValidationError):
        schemas.ProductPriceCreate(**{**base, **overrides})


def test_profile_update_strips_text_and_forbids_customer_segment() -> None:
    update = schemas.ProfileUpdate(full_name="  Mostafa  ", preferred_lang="ar")
    assert update.full_name == "Mostafa"
    assert update.preferred_lang == "ar"

    with pytest.raises(ValidationError):
        schemas.ProfileUpdate(customer_segment="vip")


def test_dietary_constraint_create_accepts_valid_allergen_and_diet() -> None:
    allergen = schemas.DietaryConstraintCreate(constraint_type="allergen", allergen_code="milk")
    diet = schemas.DietaryConstraintCreate(constraint_type="diet", diet_code="lactose_free")

    assert allergen.allergen_code == "milk"
    assert allergen.diet_code is None
    assert diet.diet_code == "lactose_free"
    assert diet.allergen_code is None


@pytest.mark.parametrize(
    "payload",
    [
        {"constraint_type": "allergen"},
        {"constraint_type": "diet"},
        {"constraint_type": "allergen", "diet_code": "vegan"},
        {"constraint_type": "diet", "allergen_code": "milk"},
        {"constraint_type": "allergen", "allergen_code": "milk", "diet_code": "vegan"},
        {"constraint_type": "allergen", "allergen_code": "chocolate"},
        {"constraint_type": "diet", "diet_code": "keto"},
    ],
)
def test_dietary_constraint_create_rejects_xor_and_enum_violations(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        schemas.DietaryConstraintCreate(**payload)


def test_inventory_batch_create_normalizes_unit_and_rejects_stored_expiry_state() -> None:
    batch = schemas.InventoryBatchCreate(
        ingredient_id=uuid4(),
        quantity=Decimal("1.250"),
        unit="  KG ",
        storage_location="fridge",
    )
    assert batch.unit == "kg"
    assert batch.quantity == Decimal("1.250")
    assert batch.verification_status == "unverified"

    with pytest.raises(ValidationError):
        schemas.InventoryBatchCreate(
            ingredient_id=uuid4(),
            quantity=Decimal("1.000"),
            unit="kg",
            storage_location="fridge",
            expiry_state="valid",
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"quantity": Decimal("0")},
        {"unit": "   "},
        {"storage_location": "garage"},
    ],
)
def test_inventory_batch_create_rejects_invalid_values(overrides: dict[str, Any]) -> None:
    base = {
        "ingredient_id": uuid4(),
        "quantity": Decimal("1.000"),
        "unit": "kg",
        "storage_location": "pantry",
    }
    with pytest.raises(ValidationError):
        schemas.InventoryBatchCreate(**{**base, **overrides})


def test_consumption_deduction_create_requires_explicit_confirmation() -> None:
    valid = schemas.ConsumptionDeductionCreate(
        inventory_batch_id=uuid4(),
        event_type="cooked",
        qty_deducted=Decimal("200.000"),
        canonical_unit="g",
        is_confirmed=True,
    )
    assert valid.is_confirmed is True

    with pytest.raises(ValidationError):
        schemas.ConsumptionDeductionCreate(
            inventory_batch_id=uuid4(),
            event_type="cooked",
            qty_deducted=Decimal("200.000"),
            canonical_unit="g",
            is_confirmed=False,
        )

    with pytest.raises(ValidationError):
        schemas.ConsumptionDeductionCreate(
            inventory_batch_id=uuid4(),
            event_type="cooked",
            qty_deducted=Decimal("0"),
            canonical_unit="g",
        )


def test_barcode_lookup_response_valid_modes() -> None:
    not_found = schemas.BarcodeLookupResponse(barcode="6221000000012", source="not_found")
    assert not_found.product is None

    off_resp = schemas.BarcodeLookupResponse(
        barcode="6221000000012",
        source="open_food_facts",
        product=_sample_product("off", is_estimated=True, is_verified=False),
        latest_price=None,
        is_estimated=True,
        is_verified=False,
    )
    assert off_resp.is_estimated is True
    assert off_resp.is_verified is False

    cat_product = _sample_product("local_store", is_estimated=False, is_verified=True)
    cat_resp = schemas.BarcodeLookupResponse(
        barcode="6221000000012",
        source="catalog",
        product=cat_product,
        latest_price=_sample_price(cat_product.id),
        is_estimated=False,
        is_verified=True,
    )
    assert cat_resp.latest_price is not None


@pytest.mark.parametrize(
    "payload",
    [
        {"source": "not_found", "product": _sample_product("local_store")},
        {"source": "catalog", "product": None},
        {"source": "open_food_facts", "product": None, "is_estimated": True, "is_verified": False},
        {"source": "open_food_facts", "product": _sample_product(), "is_estimated": False, "is_verified": False},
        {"source": "open_food_facts", "product": _sample_product(), "is_estimated": True, "is_verified": True},
        {
            "source": "open_food_facts",
            "product": _sample_product(),
            "latest_price": _sample_price(),
            "is_estimated": True,
            "is_verified": False,
        },
    ],
)
def test_barcode_lookup_response_rejects_invariant_violations(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        schemas.BarcodeLookupResponse(barcode="6221000000012", **payload)
