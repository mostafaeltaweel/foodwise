"""Modular FastAPI APIRouter for MVP 1D Dispatch, Driver PWA, Live GPS, OTP PoD & COD Custody."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app import db
from app.auth import AuthenticatedUser, get_current_user
from app.schemas import (
    AssignDriverRequest,
    CodCustodyOut,
    CompleteDeliveryRequest,
    CustomerOtpRefreshOut,
    CustomerTrackingOut,
    DispatchBoardOut,
    DispatchDriverOut,
    DriverAssignmentOut,
    DriverPingCreate,
    DriverPingOut,
    FailDeliveryRequest,
    SettleCodRequest,
)
from app.services.admin_bi import _get_actor_permissions
from app.services.logistics import (
    assign_driver_to_order,
    driver_complete_delivery,
    driver_fail_delivery,
    driver_mark_arrived,
    driver_record_ping,
    driver_start_route,
    get_customer_order_tracking,
    get_dispatch_board,
    list_cod_custody,
    list_driver_assignments,
    list_store_drivers,
    purge_expired_location_pings,
    refresh_customer_delivery_otp,
    settle_cod_custody,
)
from app.services.store_ops import StoreOpsError, StoreOpsForbiddenError

router = APIRouter()


def get_db_pool() -> Any:
    """Return active DB pool (lazy-initializes on serverless if needed)."""
    try:
        return db.get_pool()
    except RuntimeError:
        db.init_pool()
        return db.get_pool()


def _require_dispatch_role(conn: Any, store_id: UUID, user_id: UUID) -> tuple[str, Any]:
    role, perms = _get_actor_permissions(conn, store_id, user_id)
    if role not in ("store_admin", "dispatch_manager") and not perms.can_settle_cash:
        raise StoreOpsForbiddenError("Dispatch manager or store admin role required.")
    return role, perms


# ---------------------------------------------------------------------------
# Dispatch Tower Endpoints (/dispatch)
# ---------------------------------------------------------------------------
@router.get("/api/v1/stores/{store_id}/dispatch/board", response_model=DispatchBoardOut, tags=["dispatch"])
def get_store_dispatch_board(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> DispatchBoardOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        _require_dispatch_role(conn, store_id, user.id)
        return get_dispatch_board(conn, store_id=store_id)


@router.get("/api/v1/stores/{store_id}/dispatch/drivers", response_model=list[DispatchDriverOut], tags=["dispatch"])
def get_store_dispatch_drivers(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> list[DispatchDriverOut]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        _require_dispatch_role(conn, store_id, user.id)
        return list_store_drivers(conn, store_id=store_id)


@router.post("/api/v1/stores/{store_id}/dispatch/orders/{order_id}/assign", tags=["dispatch"])
def post_assign_driver(
    store_id: UUID,
    order_id: UUID,
    payload: AssignDriverRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> dict[str, Any]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        role, _ = _require_dispatch_role(conn, store_id, user.id)
        return assign_driver_to_order(
            conn,
            store_id=store_id,
            order_id=order_id,
            actor_user_id=user.id,
            actor_role=role,
            payload=payload,
        )


@router.get("/api/v1/stores/{store_id}/dispatch/cod-custody", response_model=list[CodCustodyOut], tags=["dispatch"])
def get_store_cod_custody(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
    status: Annotated[str | None, Query(max_length=32)] = None,
) -> list[CodCustodyOut]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        _require_dispatch_role(conn, store_id, user.id)
        return list_cod_custody(conn, store_id=store_id, status_filter=status)


@router.post("/api/v1/stores/{store_id}/dispatch/cod-custody/{custody_id}/settle", response_model=CodCustodyOut, tags=["dispatch"])
def post_settle_cod(
    store_id: UUID,
    custody_id: UUID,
    payload: SettleCodRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> CodCustodyOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        role, perms = _get_actor_permissions(conn, store_id, user.id)
        if not (perms.can_settle_cash or role in ("store_admin", "dispatch_manager")):
            raise StoreOpsForbiddenError("Missing can_settle_cash permission.")
        return settle_cod_custody(
            conn,
            store_id=store_id,
            custody_id=custody_id,
            actor_user_id=user.id,
            actor_role=role,
            payload=payload,
        )


@router.post("/api/v1/stores/{store_id}/dispatch/pings/purge", tags=["dispatch"])
def post_purge_location_pings(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> dict[str, int]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        _require_dispatch_role(conn, store_id, user.id)
        return purge_expired_location_pings(conn, store_id=store_id)


# ---------------------------------------------------------------------------
# Driver Mobile PWA Endpoints (/driver)
# ---------------------------------------------------------------------------
@router.get("/api/v1/driver/assignments", response_model=list[DriverAssignmentOut], tags=["driver"])
def get_my_driver_assignments(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> list[DriverAssignmentOut]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return list_driver_assignments(conn, driver_user_id=user.id)


@router.post("/api/v1/driver/assignments/{assignment_id}/start", tags=["driver"])
def post_driver_start(
    assignment_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> dict[str, Any]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return driver_start_route(conn, assignment_id=assignment_id, actor_user_id=user.id)


@router.post("/api/v1/driver/assignments/{assignment_id}/ping", response_model=DriverPingOut, tags=["driver"])
def post_driver_ping(
    assignment_id: UUID,
    payload: DriverPingCreate,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> DriverPingOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return driver_record_ping(conn, assignment_id=assignment_id, actor_user_id=user.id, payload=payload)


@router.post("/api/v1/driver/assignments/{assignment_id}/arrived", tags=["driver"])
def post_driver_arrived(
    assignment_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> dict[str, Any]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return driver_mark_arrived(conn, assignment_id=assignment_id, actor_user_id=user.id)


@router.post("/api/v1/driver/assignments/{assignment_id}/complete", tags=["driver"])
def post_driver_complete(
    assignment_id: UUID,
    payload: CompleteDeliveryRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> dict[str, Any]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        result = driver_complete_delivery(conn, assignment_id=assignment_id, actor_user_id=user.id, payload=payload)
    # Raise AFTER transaction commit so otp_attempts increment & audit_logs persist!
    if "_otp_error" in result:
        raise StoreOpsError(str(result["_otp_error"]))
    return result


@router.post("/api/v1/driver/assignments/{assignment_id}/fail", tags=["driver"])
def post_driver_fail(
    assignment_id: UUID,
    payload: FailDeliveryRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> dict[str, Any]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return driver_fail_delivery(conn, assignment_id=assignment_id, actor_user_id=user.id, payload=payload)


# ---------------------------------------------------------------------------
# Customer Tracking & On-Demand OTP Refresh
# ---------------------------------------------------------------------------
@router.get(
    "/api/v1/households/{household_id}/orders/{order_id}/tracking",
    response_model=CustomerTrackingOut,
    tags=["storefront"],
)
def get_order_tracking(
    household_id: UUID,
    order_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> CustomerTrackingOut:
    with db.rls_transaction(user_id=user.id, pool=pool) as conn:
        return get_customer_order_tracking(conn, household_id=household_id, order_id=order_id)


@router.post(
    "/api/v1/households/{household_id}/orders/{order_id}/otp/refresh",
    response_model=CustomerOtpRefreshOut,
    tags=["storefront"],
)
def post_refresh_order_otp(
    household_id: UUID,
    order_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> CustomerOtpRefreshOut:
    with db.backend_write_transaction(user_id=user.id, pool=pool) as conn:
        return refresh_customer_delivery_otp(
            conn, household_id=household_id, order_id=order_id, actor_user_id=user.id
        )
