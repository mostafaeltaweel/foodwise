"""Offline unit tests for deterministic expiry derivation and FEFO batch sorting."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.services.expiry import (
    cairo_today,
    days_until_expiry,
    derive_expiry_status,
    filter_near_expiry_valid_batches,
    sort_fefo_valid_batches,
)

REF_DATE = date(2026, 12, 21)


@dataclass(frozen=True)
class _BatchObj:
    id: str
    canonical_qty: Decimal
    expires_at: date | None
    verification_status: str
    opened_at: datetime | None


@pytest.mark.parametrize(
    ("expires_at", "verification_status", "expected"),
    [
        (date(2026, 12, 20), "user_confirmed", "expired"),
        (date(2026, 12, 20), "unverified", "expired"),
        (date(2026, 12, 20), None, "expired"),
        (None, "user_confirmed", "unknown"),
        (date(2026, 12, 25), "unverified", "unknown"),
        (date(2026, 12, 21), "user_confirmed", "valid"),
        (date(2026, 12, 25), "verified", "valid"),
    ],
)
def test_derive_expiry_status_matches_sql_rules(
    expires_at: date | None,
    verification_status: str | None,
    expected: str,
) -> None:
    assert (
        derive_expiry_status(expires_at, verification_status, reference_date=REF_DATE)
        == expected
    )


def test_days_until_expiry() -> None:
    assert days_until_expiry(None, reference_date=REF_DATE) is None
    assert days_until_expiry(date(2026, 12, 20), reference_date=REF_DATE) == -1
    assert days_until_expiry(date(2026, 12, 21), reference_date=REF_DATE) == 0
    assert days_until_expiry(date(2026, 12, 26), reference_date=REF_DATE) == 5


def test_sort_fefo_valid_batches_filters_unsafe_and_orders_opened_first() -> None:
    cairo_tz = timezone(timedelta(hours=2))
    batches = [
        {
            "id": "expired",
            "canonical_qty": Decimal("100"),
            "expires_at": date(2026, 12, 20),
            "verification_status": "user_confirmed",
            "opened_at": None,
        },
        {
            "id": "unverified",
            "canonical_qty": Decimal("100"),
            "expires_at": date(2026, 12, 22),
            "verification_status": "unverified",
            "opened_at": None,
        },
        {
            "id": "no_date",
            "canonical_qty": Decimal("100"),
            "expires_at": None,
            "verification_status": "user_confirmed",
            "opened_at": None,
        },
        {
            "id": "empty_valid",
            "canonical_qty": Decimal("0"),
            "expires_at": date(2026, 12, 22),
            "verification_status": "user_confirmed",
            "opened_at": None,
        },
        {
            "id": "unopened_later",
            "canonical_qty": Decimal("250"),
            "expires_at": date(2026, 12, 30),
            "verification_status": "verified",
            "opened_at": None,
        },
        {
            "id": "unopened_soon",
            "canonical_qty": Decimal("250"),
            "expires_at": date(2026, 12, 22),
            "verification_status": "user_confirmed",
            "opened_at": None,
        },
        {
            "id": "opened_cairo_10utc",
            "canonical_qty": Decimal("150"),
            "expires_at": date(2026, 12, 28),
            "verification_status": "user_confirmed",
            "opened_at": datetime(2026, 12, 20, 12, 0, tzinfo=cairo_tz),
        },
        {
            "id": "opened_naive_09utc",
            "canonical_qty": Decimal("150"),
            "expires_at": date(2026, 12, 29),
            "verification_status": "user_confirmed",
            "opened_at": datetime(2026, 12, 20, 9, 0),
        },
    ]

    ordered = sort_fefo_valid_batches(batches, reference_date=REF_DATE)
    assert [b["id"] for b in ordered] == [
        "opened_naive_09utc",
        "opened_cairo_10utc",
        "unopened_soon",
        "unopened_later",
    ]


def test_sort_fefo_valid_batches_accepts_object_attributes() -> None:
    batches = [
        _BatchObj("b_late", Decimal("10"), date(2026, 12, 29), "user_confirmed", None),
        _BatchObj("b_early", Decimal("10"), date(2026, 12, 22), "user_confirmed", None),
        _BatchObj("b_exp", Decimal("10"), date(2026, 12, 19), "user_confirmed", None),
    ]
    ordered = sort_fefo_valid_batches(batches, reference_date=REF_DATE)
    assert [b.id for b in ordered] == ["b_early", "b_late"]


def test_filter_near_expiry_valid_batches_respects_window_and_rejects_negative() -> None:
    batches = [
        _BatchObj("expired", Decimal("50"), date(2026, 12, 20), "user_confirmed", None),
        _BatchObj("unverified_soon", Decimal("50"), date(2026, 12, 22), "unverified", None),
        _BatchObj("today", Decimal("50"), date(2026, 12, 21), "user_confirmed", None),
        _BatchObj("in_3_days", Decimal("50"), date(2026, 12, 24), "user_confirmed", None),
        _BatchObj("in_4_days", Decimal("50"), date(2026, 12, 25), "user_confirmed", None),
    ]

    near_3 = filter_near_expiry_valid_batches(batches, within_days=3, reference_date=REF_DATE)
    assert [b.id for b in near_3] == ["today", "in_3_days"]

    near_0 = filter_near_expiry_valid_batches(batches, within_days=0, reference_date=REF_DATE)
    assert [b.id for b in near_0] == ["today"]

    with pytest.raises(ValueError, match="within_days"):
        filter_near_expiry_valid_batches(batches, within_days=-1, reference_date=REF_DATE)


def test_cairo_today_returns_date() -> None:
    assert isinstance(cairo_today(), date)
