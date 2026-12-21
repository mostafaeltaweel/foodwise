"""FoodWise AI — Thin FastAPI application entrypoint (MVP 1A).

All business logic, deterministic math, and SQL live in `app/services/`.
Every user-scoped route authenticates via `get_current_user` and executes inside
`db.rls_transaction(user_id=user.id)` so PostgreSQL RLS is enforced end-to-end.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import psycopg
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ValidationError

from app import db
from app.auth import AuthenticatedUser, get_current_user
from app.config import Settings, get_settings
from app.schemas import (
    BarcodeLookupResponse,
    ConsumptionDeductionCreate,
    ConsumptionLogOut,
    DietaryConstraintCreate,
    DietaryConstraintOut,
    HealthResponse,
    HouseholdCreate,
    HouseholdMemberOut,
    HouseholdOut,
    IngredientOut,
    InventoryBatchCreate,
    InventoryBatchOut,
    InventoryBatchUpdate,
    ProductPriceCreate,
    ProductPriceOut,
    ProfileOut,
    ProfileUpdate,
)
from app.services.barcode import (
    fetch_open_food_facts,
    lookup_barcode_in_db,
    normalize_barcode,
)
from app.services.households import (
    ProfileNotFoundError,
    add_dietary_constraint,
    create_household,
    get_profile,
    list_dietary_constraints,
    list_household_members,
    list_households,
    submit_user_price_observation,
    update_profile,
)
from app.services.inventory import (
    InsufficientInventoryError,
    InventoryNotFoundError,
    UnsafeBatchDeductionError,
    add_inventory_batch,
    deduct_inventory_batch,
    list_household_inventory,
    search_ingredients,
    update_inventory_batch,
)
from app.services.rate_limit import (
    RateLimitExceededError,
    barcode_limiter,
    enforce_ip_rate_limit,
    ingredients_limiter,
)
from app.services.units import UnverifiedUnitConversionError


class InventoryDeductionOut(BaseModel):
    """Combined response for a confirmed inventory deduction."""

    batch: InventoryBatchOut
    consumption_log: ConsumptionLogOut


def get_db_pool() -> Any:
    """FastAPI dependency returning the active DB pool (overridable in tests)."""
    return db.get_pool()


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(InventoryNotFoundError)
    def handle_not_found(_: Request, exc: InventoryNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(ProfileNotFoundError)
    def handle_profile_not_found(_: Request, exc: ProfileNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(RateLimitExceededError)
    def handle_rate_limit(_: Request, exc: RateLimitExceededError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(exc.retry_after_seconds)},
            content={
                "detail": str(exc),
                "retry_after_seconds": exc.retry_after_seconds,
            },
        )

    @app.exception_handler(UnverifiedUnitConversionError)
    def handle_unverified_unit(_: Request, exc: UnverifiedUnitConversionError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(UnsafeBatchDeductionError)
    def handle_unsafe_batch(_: Request, exc: UnsafeBatchDeductionError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app.exception_handler(InsufficientInventoryError)
    def handle_insufficient_inventory(
        _: Request,
        exc: InsufficientInventoryError,
    ) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app.exception_handler(psycopg.errors.InsufficientPrivilege)
    def handle_rls_forbidden(_: Request, __: psycopg.errors.InsufficientPrivilege) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": "Permission denied for this resource"},
        )

    @app.exception_handler(psycopg.errors.UniqueViolation)
    def handle_unique_violation(_: Request, __: psycopg.errors.UniqueViolation) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "Resource already exists"},
        )

    @app.exception_handler(psycopg.errors.ForeignKeyViolation)
    def handle_fk_violation(_: Request, __: psycopg.errors.ForeignKeyViolation) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Referenced resource not found"},
        )

    @app.exception_handler(psycopg.errors.CheckViolation)
    def handle_check_violation(_: Request, __: psycopg.errors.CheckViolation) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "Input violates database safety constraint"},
        )

    @app.exception_handler(psycopg.OperationalError)
    @app.exception_handler(PoolTimeout)
    def handle_db_unavailable(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database temporarily unavailable"},
        )


def _resolve_cors_origins(cors_origins: Sequence[str] | None) -> list[str]:
    """Return validated CORS origins without crashing offline imports when .env is incomplete."""
    if cors_origins is not None:
        return Settings.validate_cors_origins(list(cors_origins))
    try:
        return list(get_settings().cors_origins)
    except ValidationError:
        return ["http://localhost:5173"]


def create_app(
    *,
    manage_pool: bool = True,
    cors_origins: Sequence[str] | None = None,
) -> FastAPI:
    """Create and configure the FoodWise AI FastAPI application."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if manage_pool:
            db.init_pool()
        try:
            yield
        finally:
            if manage_pool:
                db.close_pool()

    app = FastAPI(
        title="FoodWise AI API",
        version="0.1.0",
        description="Egyptian B2B2C smart grocery copilot — MVP 1A",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_resolve_cors_origins(cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept"],
        expose_headers=["Retry-After"],
    )
    _register_exception_handlers(app)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health_check(
        settings: Annotated[Settings, Depends(get_settings)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> JSONResponse | HealthResponse:
        try:
            ok = db.ping_db(pool=pool)
        except Exception:
            ok = False

        payload = HealthResponse(
            status="ok" if ok else "degraded",
            database="ok" if ok else "error",
            timezone=settings.default_timezone,
        )
        if not ok:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=payload.model_dump(),
            )
        return payload

    @app.get(
        "/api/v1/ingredients",
        response_model=list[IngredientOut],
        tags=["catalog"],
    )
    def get_ingredients(
        request: Request,
        pool: Annotated[Any, Depends(get_db_pool)],
        q: Annotated[str | None, Query(max_length=100)] = None,
        category: Annotated[str | None, Query(max_length=80)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> list[IngredientOut]:
        enforce_ip_rate_limit(request, ingredients_limiter, scope="ingredients")
        with db.rls_transaction(user_id=None, role="anon", pool=pool) as conn:
            return search_ingredients(conn, query=q, category=category, limit=limit)

    @app.get(
        "/api/v1/products/barcode/{ean}",
        response_model=BarcodeLookupResponse,
        tags=["catalog"],
    )
    def get_product_by_barcode(
        request: Request,
        ean: str,
        settings: Annotated[Settings, Depends(get_settings)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> BarcodeLookupResponse:
        enforce_ip_rate_limit(request, barcode_limiter, scope="barcode")
        try:
            barcode = normalize_barcode(ean)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

        with db.rls_transaction(user_id=None, role="anon", pool=pool) as conn:
            catalog_hit = lookup_barcode_in_db(conn, barcode)

        if catalog_hit is not None:
            product, latest_price = catalog_hit
            return BarcodeLookupResponse(
                barcode=barcode,
                source="catalog",
                product=product,
                latest_price=latest_price,
                is_estimated=product.is_estimated,
                is_verified=product.is_verified,
                notice=None,
            )

        off_product, notice = fetch_open_food_facts(
            barcode,
            base_url=str(settings.open_food_facts_base_url),
            timeout_seconds=settings.http_timeout_seconds,
        )
        if off_product is not None:
            return BarcodeLookupResponse(
                barcode=barcode,
                source="open_food_facts",
                product=off_product,
                latest_price=None,
                is_estimated=True,
                is_verified=False,
                notice=notice,
            )

        return BarcodeLookupResponse(
            barcode=barcode,
            source="not_found",
            product=None,
            latest_price=None,
            is_estimated=False,
            is_verified=False,
            notice=notice,
        )

    @app.get(
        "/api/v1/profile",
        response_model=ProfileOut,
        tags=["profile"],
    )
    def get_my_profile(
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> ProfileOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return get_profile(conn, user.id)

    @app.patch(
        "/api/v1/profile",
        response_model=ProfileOut,
        tags=["profile"],
    )
    def patch_my_profile(
        payload: ProfileUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> ProfileOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return update_profile(conn, user.id, payload)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

    @app.post(
        "/api/v1/households",
        response_model=HouseholdOut,
        status_code=status.HTTP_201_CREATED,
        tags=["households"],
    )
    def post_household(
        payload: HouseholdCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> HouseholdOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return create_household(conn, user.id, payload)

    @app.get(
        "/api/v1/households",
        response_model=list[HouseholdOut],
        tags=["households"],
    )
    def get_households(
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[HouseholdOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_households(conn)

    @app.get(
        "/api/v1/households/{household_id}/members",
        response_model=list[HouseholdMemberOut],
        tags=["households"],
    )
    def get_household_members(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[HouseholdMemberOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_household_members(conn, household_id)

    @app.get(
        "/api/v1/households/{household_id}/dietary-constraints",
        response_model=list[DietaryConstraintOut],
        tags=["households"],
    )
    def get_dietary_constraints(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[DietaryConstraintOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_dietary_constraints(conn, household_id)

    @app.post(
        "/api/v1/households/{household_id}/dietary-constraints",
        response_model=DietaryConstraintOut,
        status_code=status.HTTP_201_CREATED,
        tags=["households"],
    )
    def post_dietary_constraint(
        household_id: UUID,
        payload: DietaryConstraintCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> DietaryConstraintOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return add_dietary_constraint(conn, household_id, user.id, payload)

    @app.get(
        "/api/v1/households/{household_id}/inventory",
        response_model=list[InventoryBatchOut],
        tags=["inventory"],
    )
    def get_inventory(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[InventoryBatchOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_household_inventory(conn, household_id)

    @app.post(
        "/api/v1/households/{household_id}/inventory",
        response_model=InventoryBatchOut,
        status_code=status.HTTP_201_CREATED,
        tags=["inventory"],
    )
    def post_inventory_batch(
        household_id: UUID,
        payload: InventoryBatchCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> InventoryBatchOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return add_inventory_batch(conn, household_id, payload)

    @app.patch(
        "/api/v1/households/{household_id}/inventory/{batch_id}",
        response_model=InventoryBatchOut,
        tags=["inventory"],
    )
    def patch_inventory_batch(
        household_id: UUID,
        batch_id: UUID,
        payload: InventoryBatchUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> InventoryBatchOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return update_inventory_batch(conn, household_id, batch_id, payload)

    @app.post(
        "/api/v1/households/{household_id}/inventory/deduct",
        response_model=InventoryDeductionOut,
        tags=["inventory"],
    )
    def post_inventory_deduction(
        household_id: UUID,
        payload: ConsumptionDeductionCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> InventoryDeductionOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            batch, log = deduct_inventory_batch(conn, household_id, user.id, payload)
            return InventoryDeductionOut(batch=batch, consumption_log=log)

    @app.post(
        "/api/v1/prices",
        response_model=ProductPriceOut,
        status_code=status.HTTP_201_CREATED,
        tags=["prices"],
    )
    def post_price_observation(
        payload: ProductPriceCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> ProductPriceOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return submit_user_price_observation(conn, user.id, payload)

    return app


app = create_app()
