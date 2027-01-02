"""Modular FastAPI APIRouter for Store POS (`/pos`) & Admin System Recovery."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app import db
from app.auth import AuthenticatedUser, get_current_user
from app.schemas import (
    PosCashMovementCreate,
    PosCashMovementOut,
    PosCatalogItemOut,
    PosReturnCreate,
    PosReturnOut,
    PosSaleCreate,
    PosSaleOut,
    PosShiftCloseRequest,
    PosShiftOpenRequest,
    PosShiftOut,
    SystemRestartOut,
    SystemRestartRequest,
    SystemStatusOut,
)
from app.services.pos import (
    close_pos_shift,
    create_pos_return,
    create_pos_sale,
    execute_system_restart,
    get_active_pos_shift,
    get_system_status,
    list_customer_pos_sales,
    list_pos_catalog,
    list_pos_sales,
    list_pos_shifts,
    open_pos_shift,
    record_cash_movement,
)

router = APIRouter()


def get_db_pool() -> Any:
    """Return active DB pool (lazy-initializes on serverless if needed)."""
    try:
        return db.get_pool()
    except RuntimeError:
        db.init_pool()
        return db.get_pool()


# ---------------------------------------------------------------------------
# POS Shift & Cash Drawer Endpoints (/pos)
# ---------------------------------------------------------------------------
@router.get("/api/v1/pos/my-receipts", response_model=list[PosSaleOut], tags=["pos"])
def get_my_pos_receipts(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
    limit: Annotated[int, Query(ge=1, le=50)] = 25,
) -> list[PosSaleOut]:
    with db.rls_transaction(user_id=user.id, pool=pool) as conn:
        return list_customer_pos_sales(conn, limit=limit)


@router.get(
    "/api/v1/pos/{store_id}/shifts/active",
    response_model=PosShiftOut | None,
    tags=["pos"],
)
def get_pos_active_shift(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> PosShiftOut | None:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return get_active_pos_shift(conn, store_id=store_id, actor_user_id=user.id)


@router.post(
    "/api/v1/pos/{store_id}/shifts/open",
    response_model=PosShiftOut,
    tags=["pos"],
)
def post_pos_open_shift(
    store_id: UUID,
    payload: PosShiftOpenRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> PosShiftOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return open_pos_shift(conn, store_id=store_id, actor_user_id=user.id, payload=payload)


@router.get(
    "/api/v1/pos/{store_id}/shifts",
    response_model=list[PosShiftOut],
    tags=["pos"],
)
def get_pos_shifts(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[PosShiftOut]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return list_pos_shifts(conn, store_id=store_id, actor_user_id=user.id, limit=limit)


@router.post(
    "/api/v1/pos/{store_id}/shifts/{shift_id}/cash-movements",
    response_model=PosCashMovementOut,
    tags=["pos"],
)
def post_pos_cash_movement(
    store_id: UUID,
    shift_id: UUID,
    payload: PosCashMovementCreate,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> PosCashMovementOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return record_cash_movement(
            conn, store_id=store_id, shift_id=shift_id, actor_user_id=user.id, payload=payload
        )


@router.post(
    "/api/v1/pos/{store_id}/shifts/{shift_id}/close",
    response_model=PosShiftOut,
    tags=["pos"],
)
def post_pos_close_shift(
    store_id: UUID,
    shift_id: UUID,
    payload: PosShiftCloseRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> PosShiftOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return close_pos_shift(
            conn, store_id=store_id, shift_id=shift_id, actor_user_id=user.id, payload=payload
        )


# ---------------------------------------------------------------------------
# POS Catalog, Sales & Returns Endpoints
# ---------------------------------------------------------------------------
@router.get(
    "/api/v1/pos/{store_id}/catalog",
    response_model=list[PosCatalogItemOut],
    tags=["pos"],
)
def get_pos_catalog(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
    q: Annotated[str | None, Query(max_length=120)] = None,
    barcode: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=120)] = 60,
) -> list[PosCatalogItemOut]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return list_pos_catalog(
            conn, store_id=store_id, actor_user_id=user.id, q=q, barcode=barcode, limit=limit
        )


@router.post(
    "/api/v1/pos/{store_id}/sales",
    response_model=PosSaleOut,
    tags=["pos"],
)
def post_pos_sale(
    store_id: UUID,
    payload: PosSaleCreate,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> PosSaleOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return create_pos_sale(conn, store_id=store_id, actor_user_id=user.id, payload=payload)


@router.get(
    "/api/v1/pos/{store_id}/sales",
    response_model=list[PosSaleOut],
    tags=["pos"],
)
def get_pos_sales(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
    q: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> list[PosSaleOut]:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return list_pos_sales(conn, store_id=store_id, actor_user_id=user.id, q=q, limit=limit)


@router.post(
    "/api/v1/pos/{store_id}/sales/{sale_id}/returns",
    response_model=PosReturnOut,
    tags=["pos"],
)
def post_pos_return(
    store_id: UUID,
    sale_id: UUID,
    payload: PosReturnCreate,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> PosReturnOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return create_pos_return(
            conn, store_id=store_id, sale_id=sale_id, actor_user_id=user.id, payload=payload
        )


# ---------------------------------------------------------------------------
# Admin System Recovery & Restart Center (`store_admin` only)
# ---------------------------------------------------------------------------
@router.get(
    "/api/v1/admin/stores/{store_id}/system/status",
    response_model=SystemStatusOut,
    tags=["admin_system"],
)
def get_admin_system_status(
    store_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> SystemStatusOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        return get_system_status(conn, store_id=store_id, actor_user_id=user.id, pool=pool)


@router.post(
    "/api/v1/admin/stores/{store_id}/system/restart",
    response_model=SystemRestartOut,
    tags=["admin_system"],
)
def post_admin_system_restart(
    store_id: UUID,
    payload: SystemRestartRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    pool: Annotated[Any, Depends(get_db_pool)],
) -> SystemRestartOut:
    with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
        result = execute_system_restart(
            conn, store_id=store_id, actor_user_id=user.id, payload=payload
        )
    # Reinitialize DB pool strictly AFTER transaction commit for soft_recovery
    if payload.action == "soft_recovery":
        db.close_pool()
        db.init_pool()
        result.pool_reinitialized = True
    return result
