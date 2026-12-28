"""Unit & API tests for household member profiles, scoped allergens, and recipe reactions."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from app.auth import AuthenticatedUser, get_current_user
from app.main import create_app, get_db_pool
from app.schemas import (
    DietaryConstraintCreate,
    DietaryConstraintOut,
    HouseholdMemberProfileCreate,
    HouseholdMemberProfileUpdate,
    HouseholdUpdate,
    RecipeInteractionCreate,
)
from app.services.allergens import extract_active_allergen_codes
from app.services.households import (
    DietaryConstraintNotFoundError,
    HouseholdNotFoundError,
    MemberProfileNotFoundError,
    delete_dietary_constraint,
    delete_member_profile,
    derive_age_and_multiplier,
    get_recipe_interaction_summary,
    resolve_effective_constraints,
    update_household,
    update_member_profile,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _make_constraint(
    household_id,
    allergen_code: str,
    *,
    member_user_id=None,
    member_profile_id=None,
) -> DietaryConstraintOut:
    return DietaryConstraintOut(
        id=uuid4(),
        household_id=household_id,
        member_user_id=member_user_id,
        member_profile_id=member_profile_id,
        constraint_type="allergen",
        allergen_code=allergen_code,  # type: ignore[arg-type]
        diet_code=None,
        severity="strict",
        created_by=uuid4(),
        created_at=_now(),
        updated_at=_now(),
    )


def test_derive_age_and_portion_multipliers() -> None:
    age_inf, mult_inf = derive_age_and_multiplier(2025, "infant", current_year=2026)
    assert age_inf == 1
    assert mult_inf == Decimal("0.25")

    age_child, mult_child = derive_age_and_multiplier(2018, "child", current_year=2026)
    assert age_child == 8
    assert mult_child == Decimal("0.60")

    age_none, mult_senior = derive_age_and_multiplier(None, "senior", current_year=2026)
    assert age_none is None
    assert mult_senior == Decimal("0.85")

    assert derive_age_and_multiplier(1995, "adult", current_year=2026) == (31, Decimal("1.00"))


def test_dietary_constraint_forbids_both_member_user_and_profile() -> None:
    with pytest.raises(ValidationError):
        DietaryConstraintCreate(
            member_user_id=uuid4(),
            member_profile_id=uuid4(),
            constraint_type="allergen",
            allergen_code="milk",
        )


def test_resolve_effective_constraints_handles_scoped_and_archived_members() -> None:
    hh_id = uuid4()
    active_kid = uuid4()
    away_adult = uuid4()
    other_adult = uuid4()

    rules = [
        _make_constraint(hh_id, "peanuts"),  # household-wide
        _make_constraint(hh_id, "milk", member_profile_id=active_kid),
        _make_constraint(hh_id, "gluten", member_profile_id=away_adult),
    ]

    # Whole household WITH active_member_profile_ids excludes away/archived member's personal rule
    effective_active = resolve_effective_constraints(
        rules,
        target_scope="whole_household",
        active_member_profile_ids={active_kid, other_adult},
    )
    assert {r.allergen_code for r in effective_active} == {"peanuts", "milk"}

    # Whole household WITHOUT active_member_profile_ids keeps backward-compatible full union
    effective_all = resolve_effective_constraints(rules, target_scope="whole_household")
    assert {r.allergen_code for r in effective_all} == {"peanuts", "milk", "gluten"}

    # Selected members: cooking ONLY for other_adult skips active_kid's personal milk rule
    codes_other = extract_active_allergen_codes(
        rules,
        target_scope="selected_members",
        target_member_ids=[other_adult],
    )
    assert codes_other == frozenset({"peanuts"})

    # Selected members: cooking for active_kid includes household-wide + milk
    codes_kid = extract_active_allergen_codes(
        rules,
        target_scope="selected_members",
        target_member_ids=[active_kid],
    )
    assert codes_kid == frozenset({"peanuts", "milk"})


def test_update_household_and_not_found_guards() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    hh_id = uuid4()

    with pytest.raises(HouseholdNotFoundError):
        update_household(conn, hh_id, HouseholdUpdate(household_size=5))

    with pytest.raises(MemberProfileNotFoundError):
        update_member_profile(conn, hh_id, uuid4(), HouseholdMemberProfileUpdate(status="passed_away"))

    with pytest.raises(MemberProfileNotFoundError):
        delete_member_profile(conn, hh_id, uuid4())

    with pytest.raises(DietaryConstraintNotFoundError):
        delete_dietary_constraint(conn, hh_id, uuid4())

    with pytest.raises(ValueError):
        update_household(conn, hh_id, HouseholdUpdate())


def test_recipe_interaction_summary_toggles_and_weekly_cook_count() -> None:
    hh_id = uuid4()
    r1 = uuid4()
    r2 = uuid4()
    r3 = uuid4()
    now = _now()
    old = now - timedelta(days=12)

    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        {"recipe_id": r1, "event_type": "save", "context_json": {}, "created_at": now},
        {"recipe_id": r2, "event_type": "save", "context_json": {}, "created_at": now},
        {"recipe_id": r2, "event_type": "save", "context_json": {"removed": True}, "created_at": now},
        {"recipe_id": r3, "event_type": "dislike", "context_json": {}, "created_at": now},
        {"recipe_id": r1, "event_type": "cook", "context_json": {}, "created_at": now},
        {"recipe_id": r2, "event_type": "cook", "context_json": {}, "created_at": old},
    ]

    summary = get_recipe_interaction_summary(conn, hh_id)
    assert summary.saved_recipe_ids == [r1]
    assert summary.disliked_recipe_ids == [r3]
    assert set(summary.cooked_recipe_ids) == {r1, r2}
    assert summary.cooked_this_week_count == 1


def _build_test_client(monkeypatch_conn):
    user_id = uuid4()
    app = create_app(manage_pool=False)

    fake_pool = MagicMock()
    fake_pool.connection.return_value.__enter__.return_value = monkeypatch_conn
    fake_pool.connection.return_value.__exit__.return_value = False

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=user_id, email="owner@example.com"
    )
    app.dependency_overrides[get_db_pool] = lambda: fake_pool
    return TestClient(app), user_id


def test_routes_household_patch_member_crud_constraint_delete_and_interactions() -> None:
    hh_id = uuid4()
    profile_id = uuid4()
    constraint_id = uuid4()
    recipe_id = uuid4()
    now = _now()
    conn = MagicMock()
    client, user_id = _build_test_client(conn)

    # PATCH /households/{id}
    conn.execute.return_value.fetchone.return_value = {
        "id": hh_id,
        "name": "بيت مصطفى",
        "household_size": 4,
        "default_budget_egp": Decimal("3500.00"),
        "created_by": user_id,
        "created_at": now,
        "updated_at": now,
    }
    res_hh = client.patch(
        f"/api/v1/households/{hh_id}",
        json={"name": "بيت مصطفى", "household_size": 4, "default_budget_egp": "3500.00"},
    )
    assert res_hh.status_code == 200
    assert res_hh.json()["household_size"] == 4

    # POST /households/{id}/member-profiles
    conn.execute.return_value.fetchone.return_value = {
        "id": profile_id,
        "household_id": hh_id,
        "linked_user_id": None,
        "display_name": "يوسف",
        "birth_year": 2025,
        "age_group": "infant",
        "avatar_color": "#15803d",
        "status": "active",
        "created_by": user_id,
        "created_at": now,
        "updated_at": now,
    }
    res_mp = client.post(
        f"/api/v1/households/{hh_id}/member-profiles",
        json=HouseholdMemberProfileCreate(
            display_name="يوسف",
            birth_year=2025,
            age_group="infant",
            avatar_color="#15803d",
        ).model_dump(),
    )
    assert res_mp.status_code == 201
    assert res_mp.json()["portion_multiplier"] == "0.25"

    # DELETE /households/{id}/dietary-constraints/{constraint_id}
    conn.execute.return_value.fetchone.return_value = {"id": constraint_id}
    res_del = client.delete(f"/api/v1/households/{hh_id}/dietary-constraints/{constraint_id}")
    assert res_del.status_code == 204

    # POST /households/{id}/recipe-interactions
    conn.execute.return_value.fetchone.return_value = {
        "id": uuid4(),
        "household_id": hh_id,
        "user_id": user_id,
        "recipe_id": recipe_id,
        "event_type": "cook",
        "context_json": {},
        "created_at": now,
    }
    res_int = client.post(
        f"/api/v1/households/{hh_id}/recipe-interactions",
        json=RecipeInteractionCreate(recipe_id=recipe_id, event_type="cook").model_dump(mode="json"),
    )
    assert res_int.status_code == 201
    assert res_int.json()["event_type"] == "cook"
