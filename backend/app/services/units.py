"""Deterministic, verified unit conversion engine (zero LLM guessing).

Enforces `AGENTS.md` §3 Q10 & `database/migrations/0001_mvp1a.sql`:
- Automated quantity conversion executes ONLY when `is_verified=True`.
- Prefers ingredient-specific verified rules (`1 cup flour -> g` != `1 cup milk -> ml`)
  over universal SI rules (`g`, `kg`, `ml`, `l`, `pcs`).
- Rejects missing or unverified conversions fail-closed via `UnverifiedUnitConversionError`.
- Uses exact `Decimal` math quantized to `NUMERIC(10,3)` (`0.001`, `ROUND_HALF_UP`).
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from uuid import UUID

from app.schemas import CanonicalUnit

CANONICAL_QUANT = Decimal("0.001")
VALID_CANONICAL_UNITS: frozenset[str] = frozenset({"g", "ml", "pcs"})

UNIVERSAL_SI_CONVERSIONS: tuple[dict[str, Any], ...] = (
    {
        "ingredient_id": None,
        "from_unit": "g",
        "to_canonical_unit": "g",
        "factor": Decimal("1.0000"),
        "is_verified": True,
    },
    {
        "ingredient_id": None,
        "from_unit": "kg",
        "to_canonical_unit": "g",
        "factor": Decimal("1000.0000"),
        "is_verified": True,
    },
    {
        "ingredient_id": None,
        "from_unit": "ml",
        "to_canonical_unit": "ml",
        "factor": Decimal("1.0000"),
        "is_verified": True,
    },
    {
        "ingredient_id": None,
        "from_unit": "l",
        "to_canonical_unit": "ml",
        "factor": Decimal("1000.0000"),
        "is_verified": True,
    },
    {
        "ingredient_id": None,
        "from_unit": "pcs",
        "to_canonical_unit": "pcs",
        "factor": Decimal("1.0000"),
        "is_verified": True,
    },
)


class UnverifiedUnitConversionError(ValueError):
    """Raised when no verified conversion exists for (ingredient, from_unit -> target)."""


def _field(rule: Any, name: str) -> Any:
    if isinstance(rule, Mapping):
        return rule[name]
    return getattr(rule, name)


def _normalize_unit(unit: str) -> str:
    cleaned = unit.strip().lower()
    if not cleaned:
        raise ValueError("unit cannot be empty or whitespace")
    return cleaned


def convert_to_canonical(
    *,
    quantity: Decimal | int,
    from_unit: str,
    target_canonical_unit: CanonicalUnit,
    conversions: Sequence[Any],
    ingredient_id: UUID | None = None,
) -> Decimal:
    """Convert `quantity` in `from_unit` into `target_canonical_unit` using verified rules.

    Precedence:
    1. Exact ingredient-specific rule (`rule.ingredient_id == ingredient_id`).
    2. Universal rule (`rule.ingredient_id is None`).

    Raises:
        TypeError: If `quantity` is a `float` (enforces Decimal-only math).
        ValueError: If `quantity < 0`, `from_unit` is blank, or `target_canonical_unit` is invalid.
        UnverifiedUnitConversionError: If matching rule is missing or `is_verified=False`.
    """
    if isinstance(quantity, bool) or isinstance(quantity, float):
        raise TypeError("quantity must be Decimal or int, never float or bool")

    qty = Decimal(quantity)
    if qty < Decimal("0"):
        raise ValueError("quantity must be >= 0")

    normalized_from = _normalize_unit(from_unit)
    if target_canonical_unit not in VALID_CANONICAL_UNITS:
        raise ValueError(f"Unsupported canonical unit: {target_canonical_unit!r}")

    ingredient_match: Any | None = None
    universal_match: Any | None = None

    for rule in conversions:
        rule_from = _normalize_unit(str(_field(rule, "from_unit")))
        rule_to = str(_field(rule, "to_canonical_unit")).strip().lower()
        if rule_from != normalized_from or rule_to != target_canonical_unit:
            continue

        rule_ing_id = _field(rule, "ingredient_id")
        if ingredient_id is not None and rule_ing_id == ingredient_id:
            ingredient_match = rule
            break
        if rule_ing_id is None and universal_match is None:
            universal_match = rule

    selected = ingredient_match if ingredient_match is not None else universal_match
    if selected is None:
        raise UnverifiedUnitConversionError(
            f"No verified conversion for {normalized_from!r} -> {target_canonical_unit!r}"
        )

    if not bool(_field(selected, "is_verified")):
        raise UnverifiedUnitConversionError(
            f"Conversion for {normalized_from!r} -> {target_canonical_unit!r} is unverified"
        )

    factor = Decimal(str(_field(selected, "factor")))
    if factor <= Decimal("0"):
        raise ValueError(f"Invalid non-positive conversion factor: {factor}")

    return (qty * factor).quantize(CANONICAL_QUANT, rounding=ROUND_HALF_UP)


def fetch_conversions_for_unit(
    conn: Any,
    *,
    ingredient_id: UUID | None,
    from_unit: str,
    to_canonical_unit: CanonicalUnit,
) -> list[dict[str, Any]]:
    """Fetch matching ingredient-specific and universal rows from `public.unit_conversions`."""
    normalized_from = _normalize_unit(from_unit)
    if to_canonical_unit not in VALID_CANONICAL_UNITS:
        raise ValueError(f"Unsupported canonical unit: {to_canonical_unit!r}")

    rows = conn.execute(
        """
        SELECT id, ingredient_id, from_unit, to_canonical_unit, factor, is_verified, notes
        FROM public.unit_conversions
        WHERE lower(from_unit) = %s
          AND to_canonical_unit = %s
          AND (ingredient_id IS NULL OR ingredient_id = %s)
        ORDER BY (ingredient_id IS NULL) ASC
        """,
        (normalized_from, to_canonical_unit, ingredient_id),
    ).fetchall()
    return list(rows)
