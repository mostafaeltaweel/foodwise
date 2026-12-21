"""Deterministic expiry derivation and FEFO batch ordering.

Mirrors `public.fn_derive_expiry_status` and `idx_user_inventory_household_fefo`
from `database/migrations/0001_mvp1a.sql` so Python services and SQL enforce the
exact same fail-closed safety rules against the `Africa/Cairo` calendar date.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

from app.schemas import DerivedExpiryStatus

DEFAULT_TIMEZONE = "Africa/Cairo"
VERIFIED_EXPIRY_STATUSES: frozenset[str] = frozenset({"user_confirmed", "verified"})
_MAX_UTC = datetime.max.replace(tzinfo=timezone.utc)

BatchT = TypeVar("BatchT")


def _field(batch: Any, name: str) -> Any:
    """Read a field from either a dict row or a Pydantic/dataclass object."""
    if isinstance(batch, Mapping):
        return batch[name]
    return getattr(batch, name)


def _normalize_utc(value: datetime) -> datetime:
    """Normalize datetimes to UTC so sorting never fails on mixed offsets."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def cairo_today(tz_name: str = DEFAULT_TIMEZONE) -> date:
    """Return the current calendar date in the configured timezone (default Africa/Cairo)."""
    return datetime.now(ZoneInfo(tz_name)).date()


def derive_expiry_status(
    expires_at: date | None,
    verification_status: str | None,
    *,
    reference_date: date | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> DerivedExpiryStatus:
    """Derive fail-closed expiry status dynamically (never persisted).

    Rules (1:1 with `public.fn_derive_expiry_status`):
    - Any printed `expires_at` strictly before `reference_date` -> `"expired"`.
    - Missing `expires_at` or unverified batch -> `"unknown"`.
    - Confirmed/verified `expires_at >= reference_date` -> `"valid"`.
    """
    ref = reference_date if reference_date is not None else cairo_today(tz_name)
    if expires_at is not None and expires_at < ref:
        return "expired"
    if expires_at is None or verification_status not in VERIFIED_EXPIRY_STATUSES:
        return "unknown"
    return "valid"


def days_until_expiry(
    expires_at: date | None,
    *,
    reference_date: date | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> int | None:
    """Return signed calendar days until `expires_at`, or `None` if date is unknown."""
    if expires_at is None:
        return None
    ref = reference_date if reference_date is not None else cairo_today(tz_name)
    return (expires_at - ref).days


def sort_fefo_valid_batches(
    batches: Sequence[BatchT],
    *,
    reference_date: date | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> list[BatchT]:
    """Return only `valid`, non-empty batches sorted in strict FEFO order.

    Order:
    1. Opened batches first (earliest `opened_at` first).
    2. Earliest `expires_at` first.
    Never includes `expired`, `unknown`, or zero-quantity batches.
    """
    ref = reference_date if reference_date is not None else cairo_today(tz_name)
    eligible: list[BatchT] = []
    for batch in batches:
        qty = Decimal(str(_field(batch, "canonical_qty")))
        if qty <= Decimal("0"):
            continue
        status = derive_expiry_status(
            _field(batch, "expires_at"),
            _field(batch, "verification_status"),
            reference_date=ref,
        )
        if status == "valid":
            eligible.append(batch)

    def _sort_key(batch: BatchT) -> tuple[bool, datetime, date]:
        opened_at = _field(batch, "opened_at")
        expires_at = _field(batch, "expires_at")
        return (
            opened_at is None,
            _normalize_utc(opened_at) if opened_at is not None else _MAX_UTC,
            expires_at if expires_at is not None else date.max,
        )

    return sorted(eligible, key=_sort_key)


def filter_near_expiry_valid_batches(
    batches: Sequence[BatchT],
    *,
    within_days: int = 3,
    reference_date: date | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> list[BatchT]:
    """Return FEFO-sorted `valid` batches expiring within `within_days` (inclusive)."""
    if within_days < 0:
        raise ValueError("within_days must be >= 0")

    ref = reference_date if reference_date is not None else cairo_today(tz_name)
    valid_batches = sort_fefo_valid_batches(batches, reference_date=ref)
    result: list[BatchT] = []
    for batch in valid_batches:
        remaining = days_until_expiry(_field(batch, "expires_at"), reference_date=ref)
        if remaining is not None and 0 <= remaining <= within_days:
            result.append(batch)
    return result
