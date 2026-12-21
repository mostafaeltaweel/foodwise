"""Offline unit tests for deterministic, verified unit conversions."""

from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from app.services.units import (
    UNIVERSAL_SI_CONVERSIONS,
    UnverifiedUnitConversionError,
    convert_to_canonical,
    fetch_conversions_for_unit,
)


@pytest.mark.parametrize(
    ("quantity", "from_unit", "target", "expected"),
    [
        (Decimal("1.25"), "  KG ", "g", Decimal("1250.000")),
        (Decimal("250.1235"), "g", "g", Decimal("250.124")),
        (Decimal("0.5"), "L", "ml", Decimal("500.000")),
        (Decimal("330"), "ml", "ml", Decimal("330.000")),
        (3, "pcs", "pcs", Decimal("3.000")),
        (Decimal("0"), "kg", "g", Decimal("0.000")),
    ],
)
def test_universal_si_conversions(
    quantity: Decimal | int,
    from_unit: str,
    target: str,
    expected: Decimal,
) -> None:
    result = convert_to_canonical(
        quantity=quantity,
        from_unit=from_unit,
        target_canonical_unit=target,
        conversions=UNIVERSAL_SI_CONVERSIONS,
    )
    assert result == expected


def test_ingredient_specific_rules_override_and_stay_isolated() -> None:
    flour_id = uuid4()
    milk_id = uuid4()
    other_id = uuid4()

    rules = list(UNIVERSAL_SI_CONVERSIONS) + [
        {
            "ingredient_id": flour_id,
            "from_unit": "cup",
            "to_canonical_unit": "g",
            "factor": Decimal("120.0000"),
            "is_verified": True,
        },
        {
            "ingredient_id": milk_id,
            "from_unit": "cup",
            "to_canonical_unit": "ml",
            "factor": Decimal("240.0000"),
            "is_verified": True,
        },
    ]

    assert (
        convert_to_canonical(
            quantity=2,
            from_unit="cup",
            target_canonical_unit="g",
            conversions=rules,
            ingredient_id=flour_id,
        )
        == Decimal("240.000")
    )
    assert (
        convert_to_canonical(
            quantity=1,
            from_unit="cup",
            target_canonical_unit="ml",
            conversions=rules,
            ingredient_id=milk_id,
        )
        == Decimal("240.000")
    )

    with pytest.raises(UnverifiedUnitConversionError):
        convert_to_canonical(
            quantity=1,
            from_unit="cup",
            target_canonical_unit="g",
            conversions=rules,
            ingredient_id=milk_id,
        )

    with pytest.raises(UnverifiedUnitConversionError):
        convert_to_canonical(
            quantity=1,
            from_unit="cup",
            target_canonical_unit="g",
            conversions=rules,
            ingredient_id=other_id,
        )


def test_unverified_ingredient_override_does_not_fallback_to_universal() -> None:
    ing_id = uuid4()
    rules = list(UNIVERSAL_SI_CONVERSIONS) + [
        {
            "ingredient_id": ing_id,
            "from_unit": "kg",
            "to_canonical_unit": "g",
            "factor": Decimal("1000.0000"),
            "is_verified": False,
        }
    ]

    with pytest.raises(UnverifiedUnitConversionError, match="unverified"):
        convert_to_canonical(
            quantity=1,
            from_unit="kg",
            target_canonical_unit="g",
            conversions=rules,
            ingredient_id=ing_id,
        )


@pytest.mark.parametrize(
    ("from_unit", "target", "extra_rules"),
    [
        ("pinch", "g", []),
        ("ml", "g", []),
        (
            "tbsp",
            "g",
            [
                {
                    "ingredient_id": None,
                    "from_unit": "tbsp",
                    "to_canonical_unit": "g",
                    "factor": Decimal("15.0000"),
                    "is_verified": False,
                }
            ],
        ),
    ],
)
def test_rejects_missing_cross_dimension_and_unverified_rules(
    from_unit: str,
    target: str,
    extra_rules: list[dict[str, Any]],
) -> None:
    rules = list(UNIVERSAL_SI_CONVERSIONS) + extra_rules
    with pytest.raises(UnverifiedUnitConversionError):
        convert_to_canonical(
            quantity=1,
            from_unit=from_unit,
            target_canonical_unit=target,
            conversions=rules,
        )


@pytest.mark.parametrize(
    ("exc_type", "kwargs"),
    [
        (TypeError, {"quantity": 1.5, "from_unit": "kg", "target_canonical_unit": "g"}),
        (TypeError, {"quantity": True, "from_unit": "pcs", "target_canonical_unit": "pcs"}),
        (ValueError, {"quantity": Decimal("-1"), "from_unit": "kg", "target_canonical_unit": "g"}),
        (ValueError, {"quantity": Decimal("1"), "from_unit": "   ", "target_canonical_unit": "g"}),
        (ValueError, {"quantity": Decimal("1"), "from_unit": "kg", "target_canonical_unit": "oz"}),
    ],
)
def test_rejects_invalid_types_and_bounds(
    exc_type: type[Exception],
    kwargs: dict[str, Any],
) -> None:
    with pytest.raises(exc_type):
        convert_to_canonical(conversions=UNIVERSAL_SI_CONVERSIONS, **kwargs)


def test_rejects_non_positive_conversion_factor() -> None:
    bad_rules = [
        {
            "ingredient_id": None,
            "from_unit": "kg",
            "to_canonical_unit": "g",
            "factor": Decimal("0"),
            "is_verified": True,
        }
    ]
    with pytest.raises(ValueError, match="non-positive"):
        convert_to_canonical(
            quantity=1,
            from_unit="kg",
            target_canonical_unit="g",
            conversions=bad_rules,
        )


def test_fetch_conversions_for_unit_uses_parameterized_sql() -> None:
    ing_id = uuid4()
    captured: list[tuple[str, tuple[Any, ...]]] = []

    class FakeResult:
        def fetchall(self) -> list[dict[str, Any]]:
            return [dict(UNIVERSAL_SI_CONVERSIONS[1])]

    class FakeConn:
        def execute(self, query: str, params: tuple[Any, ...]) -> FakeResult:
            captured.append((query, params))
            return FakeResult()

    rows = fetch_conversions_for_unit(
        FakeConn(),
        ingredient_id=ing_id,
        from_unit="  KG ",
        to_canonical_unit="g",
    )

    assert len(rows) == 1
    assert rows[0]["from_unit"] == "kg"
    assert len(captured) == 1
    assert captured[0][1] == ("kg", "g", ing_id)
