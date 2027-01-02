"""FoodWise AI — Thin FastAPI application entrypoint (MVP 1A).

All business logic, deterministic math, and SQL live in `app/services/`.
Every user-scoped route authenticates via `get_current_user` and executes inside
`db.rls_transaction(user_id=user.id)` so PostgreSQL RLS is enforced end-to-end.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
import os
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import psycopg
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ValidationError

from app import db
from app.auth import AuthenticatedUser, get_current_user
from app.config import Settings, get_settings
from app.schemas import (
    AdminNotificationSendRequest,
    AdminProfitDashboardOut,
    AppErrorLogOut,
    AuditLogOut,
    BarcodeLookupResponse,
    BulkImportRequest,
    BulkImportResultOut,
    CartItemUpsert,
    CartOut,
    CheckoutCreate,
    ClientErrorCreate,
    ConsumptionDeductionCreate,
    ConsumptionLogOut,
    CopilotAskRequest,
    CopilotAskResponse,
    CustomerAddressCreate,
    CustomerAddressOut,
    CustomerCrmSummaryOut,
    CustomerFeedbackAdminUpdate,
    CustomerFeedbackCreate,
    CustomerFeedbackOut,
    DietaryConstraintCreate,
    DietaryConstraintOut,
    HealthResponse,
    HouseholdCreate,
    HouseholdMemberOut,
    HouseholdMemberProfileCreate,
    HouseholdMemberProfileOut,
    HouseholdMemberProfileUpdate,
    HouseholdOut,
    HouseholdUpdate,
    IngredientOut,
    InventoryBatchCreate,
    InventoryBatchOut,
    InventoryBatchUpdate,
    MealPlanGenerateOut,
    MealPlanGenerateRequest,
    MealPlanItemAddRequest,
    MealPlanItemUpdateRequest,
    MealPlanShoppingItemPriceUpdate,
    MealPlanUpdateRequest,
    NearExpiryBatchOut,
    NotificationOut,
    OfferAutomationCreate,
    OfferAutomationOut,
    OfferAutomationUpdate,
    OrderCancelRequest,
    OrderDispatchRequest,
    OrderInventorySyncOut,
    OrderOut,
    PickerAllocateRequest,
    PickerOrderOut,
    PrepaidConfirmRequest,
    ProductPriceCreate,
    ProductPriceOut,
    ProfileOut,
    ProfileUpdate,
    PublicStoreOut,
    RecipeInteractionCreate,
    RecipeInteractionOut,
    RecipeInteractionSummaryOut,
    RecipeSearchRequest,
    RecipeSearchResponse,
    ReconciliationReportOut,
    RefundAdjustmentCreate,
    RefundAdjustmentOut,
    SafeSubstituteCandidateOut,
    SavedMealPlanSummaryOut,
    SkuMarginHealthOut,
    StaffMemberCreate,
    StaffMembershipOut,
    StaffMemberUpdate,
    StoreBannerCreate,
    StoreBannerOut,
    StoreBannerUpdate,
    StoreBatchReceiveCreate,
    StoreBootstrapStatusOut,
    StoreExpenseCreate,
    StoreExpenseOut,
    StoreFinanceSummaryOut,
    StoreInventoryReservationOut,
    StoreOfferAdminUpdate,
    StoreOfferCatalogUpdate,
    StoreOfferPromoCreate,
    StoreOfferPromoOut,
    StoreOfferPromoUpdate,
    StoreProductCreate,
    StoreSettingsOut,
    StoreSettingsUpdate,
    StorefrontOfferOut,
    SubstitutionDecisionRequest,
    SubstitutionProposeRequest,
    SupplierPurchaseCreate,
    SupplierPurchaseOut,
    SupplierPurchasePaymentUpdate,
    TransactionLogOut,
    VoiceTranscribeRequest,
    VoiceTranscribeResponse,
    WasteLogCreate,
    WasteLogOut,
    WhatIfSimulationOut,
    WhatIfSimulationRequest,
)
from app.routers.logistics import router as logistics_router
from app.routers.pos import router as pos_router
from app.services.barcode import (
    fetch_open_food_facts,
    lookup_barcode_in_db,
    normalize_barcode,
)
from app.services.copilot import (
    compare_items_per_100g,
    detect_ambiguous_query,
    fetch_ingredient_nutrition_items,
    fetch_product_nutrition_items,
    generate_grounded_copilot_answer,
)
from app.services.households import (
    DietaryConstraintNotFoundError,
    HouseholdNotFoundError,
    MemberProfileNotFoundError,
    ProfileNotFoundError,
    add_dietary_constraint,
    create_household,
    create_member_profile,
    delete_dietary_constraint,
    delete_member_profile,
    get_profile,
    get_recipe_interaction_summary,
    list_dietary_constraints,
    list_household_members,
    list_households,
    list_member_profiles,
    log_recipe_interaction,
    submit_user_price_observation,
    update_household,
    update_member_profile,
    update_profile,
)
from app.services.inventory import (
    InsufficientInventoryError,
    InventoryNotFoundError,
    UnsafeBatchDeductionError,
    add_inventory_batch,
    deduct_inventory_batch,
    delete_inventory_batch,
    list_household_inventory,
    search_ingredients,
    update_inventory_batch,
)
from app.services.rag import (
    EmbeddingServiceError,
    build_or_tsquery,
    embed_query_text,
    retrieve_hybrid_recipes,
)
from app.services.rate_limit import (
    RateLimitExceededError,
    SlidingWindowRateLimiter,
    ai_limiter,
    barcode_limiter,
    enforce_ip_rate_limit,
    enforce_user_rate_limit,
    ingredients_limiter,
)
from app.services.units import UnverifiedUnitConversionError
from app.services.commerce import (
    AddressNotFoundError,
    CommerceError,
    cancel_customer_order,
    checkout_open_cart,
    create_address,
    delete_address,
    get_open_cart,
    list_addresses,
    list_household_orders,
    list_public_stores_with_settings,
    remove_cart_item,
    sync_order_to_inventory,
    upsert_cart_item,
)
from app.services.store_inventory import (
    StoreInventoryReservationError,
    reserve_checkout_inventory,
)
from app.services.storefront import list_storefront_categories, list_storefront_offers
from app.services.meal_planner import (
    MealPlanNotFoundError,
    MealPlanUnsafeRecipeError,
    add_meal_plan_item,
    delete_household_meal_plan,
    delete_meal_plan_item,
    generate_meal_plan,
    get_household_meal_plan,
    list_household_meal_plans,
    update_household_meal_plan,
    update_meal_plan_item,
    update_shopping_item_market_price,
)
from app.services.voice import (
    VoiceTranscriptionError,
    VoiceValidationError,
    transcribe_arabic_audio,
)
from app.services.store_ops import (
    StoreOpsError,
    StoreOpsForbiddenError,
    StoreOpsNotFoundError,
    cancel_store_order,
    complete_order_packing,
    confirm_prepaid_order,
    confirm_store_order,
    dispatch_packed_order,
    find_safe_substitutes,
    list_my_staff_memberships,
    list_store_picker_queue,
    log_store_waste,
    mark_order_delivered,
    propose_item_substitution,
    respond_to_substitution,
    run_inventory_reconciliation,
    start_order_picking,
    verify_and_allocate_item_fefo,
)
from app.services.bulk_catalog import preview_or_apply_bulk_import
from app.services.crm import (
    create_admin_offer,
    create_offer_automation,
    delete_admin_offer,
    delete_offer_automation,
    list_admin_offers,
    list_eligible_offers_for_customer,
    list_my_notifications,
    list_offer_automations,
    list_store_customers_crm,
    mark_all_notifications_read,
    mark_notification_read,
    send_admin_notification,
    update_admin_offer,
    update_offer_automation,
)
from app.services.admin_bi import (
    _get_actor_permissions,
    add_store_staff,
    bootstrap_founding_store_admin,
    compute_what_if_projection,
    create_store_banner,
    create_store_expense,
    create_store_product_and_offer,
    create_supplier_purchase,
    delete_store_banner,
    delete_store_expense,
    get_admin_profit_dashboard,
    get_store_bootstrap_status,
    get_store_finance_summary,
    get_store_settings,
    list_admin_store_banners,
    list_near_expiry_action_center,
    list_public_store_banners,
    list_refund_adjustments,
    list_sku_margin_health,
    list_store_audit_logs,
    list_store_expenses,
    list_store_staff,
    list_store_waste_logs,
    list_supplier_purchases,
    record_refund_adjustment,
    receive_store_batch,
    update_store_banner,
    update_store_offer_catalog,
    update_store_offer_pricing,
    update_store_settings,
    update_store_staff,
    update_supplier_purchase_payment,
)
from app.services.observability import (
    list_app_error_logs,
    list_customer_feedback,
    list_transactions_log,
    purge_old_error_logs,
    record_app_error,
    resolve_app_error_log,
    submit_customer_feedback,
    update_customer_feedback,
)

telemetry_limiter = SlidingWindowRateLimiter(max_requests=20)
feedback_limiter = SlidingWindowRateLimiter(max_requests=10)

recipe_search_limiter = SlidingWindowRateLimiter(max_requests=30)
storefront_limiter = SlidingWindowRateLimiter(max_requests=120)


class InventoryDeductionOut(BaseModel):
    """Combined response for a confirmed inventory deduction."""

    batch: InventoryBatchOut
    consumption_log: ConsumptionLogOut


def get_db_pool() -> Any:
    """FastAPI dependency returning the active DB pool (lazy-initializes on serverless if needed)."""
    try:
        return db.get_pool()
    except RuntimeError:
        return db.init_pool()


def get_optional_user(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthenticatedUser | None:
    """Return verified user if Authorization header is sent; None for anonymous callers."""
    if authorization is None or not authorization.strip():
        return None
    return get_current_user(settings=settings, authorization=authorization)


def _require_household_auth_precheck(
    household_id: UUID | None,
    user: AuthenticatedUser | None,
) -> None:
    if household_id is not None and user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required for household-scoped queries",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _load_verified_household_constraints(
    conn: Any,
    household_id: UUID,
) -> list[DietaryConstraintOut]:
    """Fail closed with 404 if caller is not an active member of `household_id`."""
    members = list_household_members(conn, household_id)
    if not members:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Household not found",
        )
    return list_dietary_constraints(conn, household_id)


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(InventoryNotFoundError)
    def handle_not_found(_: Request, exc: InventoryNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(ProfileNotFoundError)
    def handle_profile_not_found(_: Request, exc: ProfileNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(HouseholdNotFoundError)
    def handle_household_not_found(_: Request, exc: HouseholdNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(MemberProfileNotFoundError)
    def handle_member_profile_not_found(
        _: Request,
        exc: MemberProfileNotFoundError,
    ) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(DietaryConstraintNotFoundError)
    def handle_constraint_not_found(
        _: Request,
        exc: DietaryConstraintNotFoundError,
    ) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(AddressNotFoundError)
    def handle_address_not_found(
        _: Request,
        exc: AddressNotFoundError,
    ) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(CommerceError)
    def handle_commerce_error(_: Request, exc: CommerceError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app.exception_handler(StoreOpsNotFoundError)
    def handle_store_ops_not_found(_: Request, exc: StoreOpsNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(StoreOpsForbiddenError)
    def handle_store_ops_forbidden(_: Request, exc: StoreOpsForbiddenError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)})

    @app.exception_handler(StoreOpsError)
    def handle_store_ops_error(_: Request, exc: StoreOpsError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app.exception_handler(psycopg.errors.RaiseException)
    def handle_db_raise_exception(_: Request, exc: psycopg.errors.RaiseException) -> JSONResponse:
        first_line = str(exc).splitlines()[0].strip() if str(exc) else "Operation blocked by policy"
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": first_line})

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
    def handle_db_unavailable(req: Request, exc: Exception) -> JSONResponse:
        if "/telemetry/client-error" not in req.url.path:
            record_app_error(
                source="backend",
                severity="critical",
                endpoint_or_path=f"{req.method} {req.url.path}",
                http_status=503,
                error_code=type(exc).__name__,
                message=str(exc) or "Database temporarily unavailable",
                user_agent=req.headers.get("user-agent"),
            )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database temporarily unavailable"},
        )

    @app.exception_handler(Exception)
    def handle_unhandled_error(req: Request, exc: Exception) -> JSONResponse:
        import traceback

        if "/telemetry/client-error" not in req.url.path:
            record_app_error(
                source="backend",
                severity="critical",
                endpoint_or_path=f"{req.method} {req.url.path}",
                http_status=500,
                error_code=type(exc).__name__,
                message=str(exc) or "Internal server error",
                stack_excerpt="".join(traceback.format_tb(exc.__traceback__)[-4:]),
                user_agent=req.headers.get("user-agent"),
            )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
        )


def _resolve_cors_origins(cors_origins: Sequence[str] | None) -> list[str]:
    """Return validated CORS origins without crashing offline imports when .env is incomplete."""
    if cors_origins is not None:
        return Settings.validate_cors_origins(list(cors_origins))
    try:
        return list(get_settings().cors_origins)
    except ValidationError:
        return ["http://localhost:5173"]


def _is_production_env() -> bool:
    if os.getenv("APP_ENV", "").strip().lower() == "production":
        return True
    try:
        return get_settings().app_env == "production"
    except ValidationError:
        return False


def create_app(
    *,
    manage_pool: bool = True,
    cors_origins: Sequence[str] | None = None,
    is_production: bool | None = None,
) -> FastAPI:
    """Create and configure the FoodWise AI FastAPI application."""
    prod = _is_production_env() if is_production is None else is_production

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # On Vercel serverless, initialize the DB pool lazily in `get_db_pool()`
        # so cold starts and non-DB routes never crash ASGI startup with 500.
        if manage_pool and not os.getenv("VERCEL"):
            db.init_pool()
        try:
            yield
        finally:
            if manage_pool:
                db.close_pool()

    app = FastAPI(
        title="FoodWise AI API",
        version="0.2.0",
        description="Egyptian B2B2C smart grocery copilot — Phase 2A (Hybrid RAG & Grounded Copilot)",
        docs_url=None if prod else "/docs",
        redoc_url=None if prod else "/redoc",
        openapi_url=None if prod else "/openapi.json",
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

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        path = request.url.path
        if (
            path.startswith(
                (
                    "/api/v1/staff",
                    "/api/v1/households",
                    "/api/v1/profile",
                    "/api/v1/orders",
                    "/api/v1/copilot",
                )
            )
            or "/admin" in path
            or "/picker" in path
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    _register_exception_handlers(app)

    @app.get("/", tags=["system"])
    def service_root() -> dict[str, str]:
        return {
            "service": "FoodWise AI API",
            "status": "ok",
            "health": "/health",
        }

    if not prod:

        @app.get("/api/v1/system/config-check", tags=["system"])
        def system_config_check() -> dict[str, Any]:
            """Report whether required settings validate (field names only, never secret values)."""
            try:
                cfg = get_settings()
                return {
                    "config_ready": True,
                    "app_env": cfg.app_env,
                    "timezone": cfg.default_timezone,
                    "cors_origins_count": len(cfg.cors_origins),
                    "missing_or_invalid_fields": [],
                }
            except ValidationError as exc:
                fields = sorted(
                    {
                        ".".join(str(part) for part in err.get("loc", ()))
                        for err in exc.errors()
                        if err.get("loc")
                    }
                )
                return {
                    "config_ready": False,
                    "missing_or_invalid_fields": fields,
                }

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
        "/api/v1/stores",
        response_model=list[PublicStoreOut],
        tags=["storefront"],
    )
    def get_public_stores(
        request: Request,
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[PublicStoreOut]:
        enforce_ip_rate_limit(request, storefront_limiter, scope="storefront_stores")
        with db.rls_transaction(user_id=None, role="anon", pool=pool) as conn:
            return list_public_stores_with_settings(conn)

    @app.get(
        "/api/v1/stores/{store_id}/categories",
        response_model=list[str],
        tags=["storefront"],
    )
    def get_store_categories(
        store_id: UUID,
        request: Request,
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[str]:
        enforce_ip_rate_limit(request, storefront_limiter, scope="storefront_categories")
        with db.rls_transaction(user_id=None, role="anon", pool=pool) as conn:
            return list_storefront_categories(conn, store_id)

    @app.get(
        "/api/v1/stores/{store_id}/offers",
        response_model=list[StorefrontOfferOut],
        tags=["storefront"],
    )
    def get_storefront_offers(
        store_id: UUID,
        request: Request,
        pool: Annotated[Any, Depends(get_db_pool)],
        q: Annotated[str | None, Query(max_length=100)] = None,
        category: Annotated[str | None, Query(max_length=80)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[StorefrontOfferOut]:
        enforce_ip_rate_limit(request, storefront_limiter, scope="storefront_offers")
        with db.rls_transaction(user_id=None, role="anon", pool=pool) as conn:
            return list_storefront_offers(
                conn,
                store_id,
                query=q,
                category=category,
                limit=limit,
                offset=offset,
            )

    @app.get(
        "/api/v1/households/{household_id}/addresses",
        response_model=list[CustomerAddressOut],
        tags=["commerce"],
    )
    def get_household_addresses(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[CustomerAddressOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_addresses(conn, household_id)

    @app.post(
        "/api/v1/households/{household_id}/addresses",
        response_model=CustomerAddressOut,
        status_code=status.HTTP_201_CREATED,
        tags=["commerce"],
    )
    def post_household_address(
        household_id: UUID,
        payload: CustomerAddressCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> CustomerAddressOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return create_address(conn, household_id, user.id, payload)

    @app.delete(
        "/api/v1/households/{household_id}/addresses/{address_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        tags=["commerce"],
    )
    def remove_household_address(
        household_id: UUID,
        address_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> None:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            delete_address(conn, household_id, address_id)

    @app.get(
        "/api/v1/households/{household_id}/stores/{store_id}/cart",
        response_model=CartOut,
        tags=["commerce"],
    )
    def get_cart(
        household_id: UUID,
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> CartOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return get_open_cart(conn, household_id, store_id, user.id)

    @app.put(
        "/api/v1/households/{household_id}/stores/{store_id}/cart/items",
        response_model=CartOut,
        tags=["commerce"],
    )
    def put_cart_item(
        household_id: UUID,
        store_id: UUID,
        payload: CartItemUpsert,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> CartOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return upsert_cart_item(conn, household_id, store_id, user.id, payload)

    @app.delete(
        "/api/v1/households/{household_id}/stores/{store_id}/cart/items/{store_offer_id}",
        response_model=CartOut,
        tags=["commerce"],
    )
    def delete_cart_item(
        household_id: UUID,
        store_id: UUID,
        store_offer_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> CartOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return remove_cart_item(conn, household_id, store_id, user.id, store_offer_id)

    @app.post(
        "/api/v1/households/{household_id}/stores/{store_id}/checkout",
        response_model=OrderOut,
        status_code=status.HTTP_201_CREATED,
        tags=["commerce"],
    )
    def post_cart_checkout(
        household_id: UUID,
        store_id: UUID,
        payload: CheckoutCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> OrderOut:
        try:
            with db.backend_write_transaction(user_id=user.id, pool=pool) as conn:
                return checkout_open_cart(
                    conn,
                    actor_user_id=user.id,
                    household_id=household_id,
                    store_id=store_id,
                    payload=payload,
                )
        except StoreInventoryReservationError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

    @app.get(
        "/api/v1/households/{household_id}/orders",
        response_model=list[OrderOut],
        tags=["commerce"],
    )
    def get_orders(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[OrderOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_household_orders(conn, household_id)

    @app.post(
        "/api/v1/households/{household_id}/orders/{order_id}/sync-inventory",
        response_model=OrderInventorySyncOut,
        tags=["commerce"],
    )
    def post_order_sync_inventory(
        household_id: UUID,
        order_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> OrderInventorySyncOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return sync_order_to_inventory(
                    conn,
                    actor_user_id=user.id,
                    household_id=household_id,
                    order_id=order_id,
                )
        except LookupError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except CommerceError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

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

    @app.patch(
        "/api/v1/households/{household_id}",
        response_model=HouseholdOut,
        tags=["households"],
    )
    def patch_household(
        household_id: UUID,
        payload: HouseholdUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> HouseholdOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return update_household(conn, household_id, payload)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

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
        "/api/v1/households/{household_id}/member-profiles",
        response_model=list[HouseholdMemberProfileOut],
        tags=["households"],
    )
    def get_member_profiles(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        include_archived: Annotated[bool, Query()] = False,
    ) -> list[HouseholdMemberProfileOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_member_profiles(conn, household_id, include_archived=include_archived)

    @app.post(
        "/api/v1/households/{household_id}/member-profiles",
        response_model=HouseholdMemberProfileOut,
        status_code=status.HTTP_201_CREATED,
        tags=["households"],
    )
    def post_member_profile(
        household_id: UUID,
        payload: HouseholdMemberProfileCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> HouseholdMemberProfileOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return create_member_profile(conn, household_id, user.id, payload)

    @app.patch(
        "/api/v1/households/{household_id}/member-profiles/{profile_id}",
        response_model=HouseholdMemberProfileOut,
        tags=["households"],
    )
    def patch_member_profile(
        household_id: UUID,
        profile_id: UUID,
        payload: HouseholdMemberProfileUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> HouseholdMemberProfileOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return update_member_profile(conn, household_id, profile_id, payload)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

    @app.delete(
        "/api/v1/households/{household_id}/member-profiles/{profile_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        tags=["households"],
    )
    def remove_member_profile(
        household_id: UUID,
        profile_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> None:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            delete_member_profile(conn, household_id, profile_id)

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

    @app.delete(
        "/api/v1/households/{household_id}/dietary-constraints/{constraint_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        tags=["households"],
    )
    def remove_dietary_constraint(
        household_id: UUID,
        constraint_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> None:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            delete_dietary_constraint(conn, household_id, constraint_id)

    @app.post(
        "/api/v1/households/{household_id}/recipe-interactions",
        response_model=RecipeInteractionOut,
        status_code=status.HTTP_201_CREATED,
        tags=["recipes"],
    )
    def post_recipe_interaction(
        household_id: UUID,
        payload: RecipeInteractionCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> RecipeInteractionOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return log_recipe_interaction(conn, household_id, user.id, payload)

    @app.get(
        "/api/v1/households/{household_id}/recipe-interactions/summary",
        response_model=RecipeInteractionSummaryOut,
        tags=["recipes"],
    )
    def get_recipe_interactions_summary(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> RecipeInteractionSummaryOut:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return get_recipe_interaction_summary(conn, household_id)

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

    @app.delete(
        "/api/v1/households/{household_id}/inventory/{batch_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        tags=["inventory"],
    )
    def remove_inventory_batch(
        household_id: UUID,
        batch_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> None:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                delete_inventory_batch(conn, household_id, batch_id)
        except InventoryNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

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

    @app.post(
        "/api/v1/orders/{order_id}/checkout",
        response_model=list[StoreInventoryReservationOut],
        tags=["orders"],
    )
    def post_order_checkout(
        order_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[StoreInventoryReservationOut]:
        try:
            with db.backend_write_transaction(user_id=user.id, pool=pool) as conn:
                reservations = reserve_checkout_inventory(
                    conn,
                    actor_user_id=user.id,
                    order_id=order_id,
                )
            return [StoreInventoryReservationOut.model_validate(row) for row in reservations]
        except StoreInventoryReservationError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

    @app.post(
        "/api/v1/recipes/search",
        response_model=RecipeSearchResponse,
        tags=["recipes"],
    )
    def post_recipe_search(
        request: Request,
        payload: RecipeSearchRequest,
        settings: Annotated[Settings, Depends(get_settings)],
        pool: Annotated[Any, Depends(get_db_pool)],
        user: Annotated[AuthenticatedUser | None, Depends(get_optional_user)] = None,
    ) -> RecipeSearchResponse:
        if user is not None:
            enforce_user_rate_limit(user.id, recipe_search_limiter, scope="recipes_search")
        else:
            enforce_ip_rate_limit(request, recipe_search_limiter, scope="recipes_search")

        _require_household_auth_precheck(payload.household_id, user)

        # Embed OUTSIDE any DB transaction (zero pool hold during Gemini HTTP call)
        query_vec: list[float] | None = None
        if payload.query_text.strip():
            try:
                query_vec = embed_query_text(payload.query_text, settings=settings)
            except EmbeddingServiceError as exc:
                if build_or_tsquery(payload.query_text) is None and payload.household_id is None:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="Recipe search embedding service temporarily unavailable",
                    ) from exc

        role = "authenticated" if user is not None else "anon"
        user_id = user.id if user is not None else None
        with db.rls_transaction(user_id=user_id, role=role, pool=pool) as conn:
            constraints: Sequence[DietaryConstraintOut] = ()
            active_profile_ids: set[UUID] | None = None
            if payload.household_id is not None:
                constraints = _load_verified_household_constraints(conn, payload.household_id)
                active_profiles = list_member_profiles(conn, payload.household_id)
                active_profile_ids = {p.id for p in active_profiles}
            result = retrieve_hybrid_recipes(
                conn,
                query_text=payload.query_text,
                query_embedding=query_vec,
                household_id=payload.household_id,
                constraints=constraints,
                target_scope=payload.target_scope,
                target_member_ids=payload.target_member_ids,
                active_member_profile_ids=active_profile_ids,
                cuisine=payload.cuisine,
                top_k=payload.top_k,
                near_expiry_days=payload.near_expiry_days,
                expected_dimensions=settings.embedding_dimensions,
            )
        return RecipeSearchResponse.model_validate(result)

    @app.get(
        "/api/v1/households/{household_id}/meal-plans",
        response_model=list[SavedMealPlanSummaryOut],
        tags=["meal_plans"],
    )
    def get_meal_plans(
        household_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[SavedMealPlanSummaryOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_household_meal_plans(conn, household_id)

    @app.post(
        "/api/v1/households/{household_id}/meal-plans/generate",
        response_model=MealPlanGenerateOut,
        tags=["meal_plans"],
    )
    def post_generate_meal_plan(
        household_id: UUID,
        payload: MealPlanGenerateRequest,
        settings: Annotated[Settings, Depends(get_settings)],
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> MealPlanGenerateOut:
        enforce_user_rate_limit(user.id, ai_limiter, scope="meal_plan")
        try:
            return generate_meal_plan(
                actor_user_id=user.id,
                household_id=household_id,
                request=payload,
                pool=pool,
                settings=settings,
                rls_tx_fn=db.rls_transaction,
                load_constraints_fn=_load_verified_household_constraints,
            )
        except LookupError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc

    @app.get(
        "/api/v1/households/{household_id}/meal-plans/{plan_id}",
        response_model=MealPlanGenerateOut,
        tags=["meal_plans"],
    )
    def get_single_meal_plan(
        household_id: UUID,
        plan_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> MealPlanGenerateOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return get_household_meal_plan(conn, household_id, plan_id, user.id)
        except MealPlanNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.patch(
        "/api/v1/households/{household_id}/meal-plans/{plan_id}",
        response_model=MealPlanGenerateOut,
        tags=["meal_plans"],
    )
    def patch_meal_plan(
        household_id: UUID,
        plan_id: UUID,
        payload: MealPlanUpdateRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> MealPlanGenerateOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return update_household_meal_plan(conn, household_id, plan_id, user.id, payload)
        except MealPlanNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.delete(
        "/api/v1/households/{household_id}/meal-plans/{plan_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        tags=["meal_plans"],
    )
    def remove_meal_plan(
        household_id: UUID,
        plan_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> None:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                delete_household_meal_plan(conn, household_id, plan_id)
        except MealPlanNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.post(
        "/api/v1/households/{household_id}/meal-plans/{plan_id}/items",
        response_model=MealPlanGenerateOut,
        status_code=status.HTTP_201_CREATED,
        tags=["meal_plans"],
    )
    def post_meal_plan_item(
        household_id: UUID,
        plan_id: UUID,
        payload: MealPlanItemAddRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> MealPlanGenerateOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                constraints = _load_verified_household_constraints(conn, household_id)
                return add_meal_plan_item(
                    conn, household_id, plan_id, user.id, payload, constraints
                )
        except MealPlanNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except MealPlanUnsafeRecipeError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    @app.patch(
        "/api/v1/households/{household_id}/meal-plans/{plan_id}/items/{item_id}",
        response_model=MealPlanGenerateOut,
        tags=["meal_plans"],
    )
    def patch_meal_plan_item(
        household_id: UUID,
        plan_id: UUID,
        item_id: UUID,
        payload: MealPlanItemUpdateRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> MealPlanGenerateOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                constraints = _load_verified_household_constraints(conn, household_id)
                return update_meal_plan_item(
                    conn, household_id, plan_id, item_id, user.id, payload, constraints
                )
        except MealPlanNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except MealPlanUnsafeRecipeError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    @app.delete(
        "/api/v1/households/{household_id}/meal-plans/{plan_id}/items/{item_id}",
        response_model=MealPlanGenerateOut,
        tags=["meal_plans"],
    )
    def remove_meal_plan_item(
        household_id: UUID,
        plan_id: UUID,
        item_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> MealPlanGenerateOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return delete_meal_plan_item(conn, household_id, plan_id, item_id, user.id)
        except MealPlanNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.patch(
        "/api/v1/households/{household_id}/meal-plans/{plan_id}/shopping-items/{shopping_item_id}",
        response_model=MealPlanGenerateOut,
        tags=["meal_plans"],
    )
    def patch_meal_plan_shopping_item_price(
        household_id: UUID,
        plan_id: UUID,
        shopping_item_id: UUID,
        payload: MealPlanShoppingItemPriceUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> MealPlanGenerateOut:
        try:
            with db.rls_transaction(user_id=user.id, pool=pool) as conn:
                return update_shopping_item_market_price(
                    conn, household_id, plan_id, shopping_item_id, user.id, payload
                )
        except MealPlanNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

    @app.post(
        "/api/v1/copilot/ask",
        response_model=CopilotAskResponse,
        tags=["copilot"],
    )
    def post_copilot_ask(
        request: Request,
        payload: CopilotAskRequest,
        settings: Annotated[Settings, Depends(get_settings)],
        pool: Annotated[Any, Depends(get_db_pool)],
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    ) -> CopilotAskResponse:
        enforce_user_rate_limit(user.id, ai_limiter, scope="copilot")

        has_comparison_req = bool(
            payload.compare_ingredient_slugs or payload.compare_product_ids
        )
        # Fast short-circuit for vague prompts (0 DB checkouts, 0 embedding/LLM calls)
        clarifying = detect_ambiguous_query(
            payload.query_text,
            has_pantry_context=(payload.household_id is not None),
            has_comparison=has_comparison_req,
        )
        if clarifying is not None:
            return CopilotAskResponse(
                answer_ar=clarifying,
                generation_mode="clarification_needed",
                model_used=None,
                needs_clarification=True,
                clarifying_question_ar=clarifying,
                recommendations=[],
                safety_notices_ar=[],
                excluded_counts_by_state={},
                comparison=None,
                citations=[],
            )

        # Step A: Embed OUTSIDE DB transaction
        query_vec: list[float] | None = None
        if payload.query_text.strip():
            try:
                query_vec = embed_query_text(payload.query_text, settings=settings)
            except EmbeddingServiceError:
                query_vec = None

        # Step B: Short RLS DB transaction (closed BEFORE Gemini LLM generation)
        with db.rls_transaction(user_id=user.id, role="authenticated", pool=pool) as conn:
            constraints: Sequence[DietaryConstraintOut] = ()
            active_profile_ids: set[UUID] | None = None
            if payload.household_id is not None:
                constraints = _load_verified_household_constraints(conn, payload.household_id)
                active_profiles = list_member_profiles(conn, payload.household_id)
                active_profile_ids = {p.id for p in active_profiles}
            retrieval = retrieve_hybrid_recipes(
                conn,
                query_text=payload.query_text,
                query_embedding=query_vec,
                household_id=payload.household_id,
                constraints=constraints,
                target_scope=payload.target_scope,
                target_member_ids=payload.target_member_ids,
                active_member_profile_ids=active_profile_ids,
                cuisine=payload.cuisine,
                top_k=payload.top_k,
                near_expiry_days=payload.near_expiry_days,
                expected_dimensions=settings.embedding_dimensions,
            )
            comparison = None
            if has_comparison_req:
                nut_items = []
                if payload.compare_ingredient_slugs:
                    nut_items.extend(
                        fetch_ingredient_nutrition_items(
                            conn,
                            payload.compare_ingredient_slugs,
                            preferred_state=payload.compare_state,
                        )
                    )
                if payload.compare_product_ids:
                    nut_items.extend(
                        fetch_product_nutrition_items(conn, payload.compare_product_ids)
                    )
                comparison = compare_items_per_100g(
                    nut_items,
                    metric=payload.compare_metric,
                )

        # Step C: Grounded Gemini Structured Outputs OUTSIDE DB transaction
        answer = generate_grounded_copilot_answer(
            query_text=payload.query_text,
            retrieval=retrieval,
            comparison=comparison,
            has_pantry_context=(payload.household_id is not None),
            settings=settings,
        )
        return CopilotAskResponse.model_validate(answer)

    @app.post(
        "/api/v1/voice/transcribe",
        response_model=VoiceTranscribeResponse,
        tags=["voice"],
    )
    def post_voice_transcribe(
        request: Request,
        payload: VoiceTranscribeRequest,
        settings: Annotated[Settings, Depends(get_settings)],
        user: Annotated[AuthenticatedUser | None, Depends(get_optional_user)] = None,
    ) -> VoiceTranscribeResponse:
        if user is not None:
            enforce_user_rate_limit(user.id, ai_limiter, scope="voice")
        else:
            enforce_ip_rate_limit(request, ai_limiter, scope="voice")

        try:
            result = transcribe_arabic_audio(
                audio_base64=payload.audio_base64,
                mime_type=payload.mime_type,
                settings=settings,
            )
        except VoiceValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
        except VoiceTranscriptionError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc

        return VoiceTranscribeResponse(
            transcript=result.transcript,
            model_used=result.model_used,
        )

    # ------------------------------------------------------------------
    # Store Operations (/picker), Staff RBAC & Commercial BI (/admin)
    # ------------------------------------------------------------------

    @app.get(
        "/api/v1/staff/me",
        response_model=list[StaffMembershipOut],
        tags=["store_ops"],
    )
    def get_my_staff_memberships(
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[StaffMembershipOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_my_staff_memberships(conn, user.id)

    @app.get(
        "/api/v1/stores/{store_id}/bootstrap-status",
        response_model=StoreBootstrapStatusOut,
        tags=["admin_bi"],
    )
    def get_bootstrap_status(
        store_id: UUID,
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreBootstrapStatusOut:
        with db.db_transaction(pool=pool) as conn:
            return get_store_bootstrap_status(conn, store_id)

    @app.post(
        "/api/v1/stores/{store_id}/staff/bootstrap-founder",
        response_model=StaffMembershipOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_bootstrap_founder(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StaffMembershipOut:
        with db.db_transaction(pool=pool) as conn:
            return bootstrap_founding_store_admin(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
            )

    @app.get(
        "/api/v1/stores/{store_id}/picker/orders",
        response_model=list[PickerOrderOut],
        tags=["store_ops"],
    )
    def get_picker_orders(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        order_status: Annotated[str | None, Query(alias="status", max_length=32)] = None,
    ) -> list[PickerOrderOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_store_picker_queue(
                conn,
                store_id,
                actor_user_id=user.id,
                status_filter=order_status,
            )

    @app.post(
        "/api/v1/stores/{store_id}/orders/{order_id}/confirm-prepaid",
        tags=["store_ops"],
    )
    def post_confirm_prepaid(
        store_id: UUID,
        order_id: UUID,
        payload: PrepaidConfirmRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return confirm_prepaid_order(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
                external_reference=payload.external_reference,
            )

    @app.post(
        "/api/v1/stores/{store_id}/orders/{order_id}/start-picking",
        tags=["store_ops"],
    )
    def post_start_picking(
        store_id: UUID,
        order_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return start_order_picking(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
            )

    @app.post(
        "/api/v1/stores/{store_id}/orders/{order_id}/items/{item_id}/allocate",
        tags=["store_ops"],
    )
    def post_allocate_item(
        store_id: UUID,
        order_id: UUID,
        item_id: UUID,
        payload: PickerAllocateRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return verify_and_allocate_item_fefo(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
                order_item_id=item_id,
                scanned_barcode=payload.scanned_barcode,
                qty_to_pick=payload.qty_to_pick,
            )

    @app.post(
        "/api/v1/stores/{store_id}/orders/{order_id}/pack",
        tags=["store_ops"],
    )
    def post_pack_order(
        store_id: UUID,
        order_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return complete_order_packing(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
            )

    @app.get(
        "/api/v1/stores/{store_id}/orders/{order_id}/items/{item_id}/safe-substitutes",
        response_model=list[SafeSubstituteCandidateOut],
        tags=["store_ops"],
    )
    def get_safe_substitutes(
        store_id: UUID,
        order_id: UUID,
        item_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[SafeSubstituteCandidateOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return find_safe_substitutes(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
                order_item_id=item_id,
            )

    @app.post(
        "/api/v1/stores/{store_id}/orders/{order_id}/items/{item_id}/propose-substitution",
        tags=["store_ops"],
    )
    def post_propose_substitution(
        store_id: UUID,
        order_id: UUID,
        item_id: UUID,
        payload: SubstitutionProposeRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return propose_item_substitution(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
                order_item_id=item_id,
                payload=payload,
            )

    @app.post(
        "/api/v1/households/{household_id}/orders/{order_id}/items/{item_id}/substitution-decision",
        tags=["commerce"],
    )
    def post_substitution_decision(
        household_id: UUID,
        order_id: UUID,
        item_id: UUID,
        payload: SubstitutionDecisionRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return respond_to_substitution(
                conn,
                household_id=household_id,
                customer_user_id=user.id,
                order_id=order_id,
                order_item_id=item_id,
                decision=payload.decision,
            )

    @app.get(
        "/api/v1/stores/{store_id}/waste",
        response_model=list[WasteLogOut],
        tags=["store_ops"],
    )
    def get_store_waste(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[WasteLogOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_store_waste_logs(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                limit=limit,
            )

    @app.post(
        "/api/v1/stores/{store_id}/waste",
        response_model=WasteLogOut,
        status_code=status.HTTP_201_CREATED,
        tags=["store_ops"],
    )
    def post_store_waste(
        store_id: UUID,
        payload: WasteLogCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> WasteLogOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return log_store_waste(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                payload=payload,
            )

    @app.post(
        "/api/v1/stores/{store_id}/reconcile",
        response_model=ReconciliationReportOut,
        tags=["store_ops"],
    )
    def post_store_reconcile(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> ReconciliationReportOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return run_inventory_reconciliation(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/staff",
        response_model=list[StaffMembershipOut],
        tags=["admin_bi"],
    )
    def get_admin_staff(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[StaffMembershipOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_store_staff(conn, store_id=store_id, actor_user_id=user.id)

    @app.post(
        "/api/v1/stores/{store_id}/admin/staff",
        response_model=StaffMembershipOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_staff(
        store_id: UUID,
        payload: StaffMemberCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StaffMembershipOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return add_store_staff(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                payload=payload,
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/staff/{membership_id}",
        response_model=StaffMembershipOut,
        tags=["admin_bi"],
    )
    def patch_admin_staff(
        store_id: UUID,
        membership_id: UUID,
        payload: StaffMemberUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StaffMembershipOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return update_store_staff(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                membership_id=membership_id,
                payload=payload,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/pnl",
        response_model=AdminProfitDashboardOut,
        tags=["admin_bi"],
    )
    def get_admin_pnl(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        days: Annotated[int, Query(ge=7, le=90)] = 30,
    ) -> AdminProfitDashboardOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return get_admin_profit_dashboard(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                days=days,
            )

    @app.post(
        "/api/v1/stores/{store_id}/admin/what-if",
        response_model=WhatIfSimulationOut,
        tags=["admin_bi"],
    )
    def post_admin_what_if(
        store_id: UUID,
        payload: WhatIfSimulationRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> WhatIfSimulationOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            pnl = get_admin_profit_dashboard(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                days=payload.days,
            )
        return compute_what_if_projection(
            base_net_sales_egp=pnl.net_sales_egp,
            base_cogs_egp=pnl.cogs_egp,
            base_shrinkage_egp=pnl.shrinkage_egp,
            payload=payload,
        )

    @app.get(
        "/api/v1/stores/{store_id}/admin/margins",
        response_model=list[SkuMarginHealthOut],
        tags=["admin_bi"],
    )
    def get_admin_margins(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[SkuMarginHealthOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_sku_margin_health(conn, store_id=store_id, actor_user_id=user.id)

    @app.patch(
        "/api/v1/stores/{store_id}/admin/offers/{offer_id}",
        tags=["admin_bi"],
    )
    def patch_admin_offer(
        store_id: UUID,
        offer_id: UUID,
        payload: StoreOfferAdminUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return update_store_offer_pricing(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                offer_id=offer_id,
                payload=payload,
            )

    @app.post(
        "/api/v1/stores/{store_id}/admin/batches",
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_batch(
        store_id: UUID,
        payload: StoreBatchReceiveCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return receive_store_batch(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                payload=payload,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/near-expiry",
        response_model=list[NearExpiryBatchOut],
        tags=["admin_bi"],
    )
    def get_admin_near_expiry(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        horizon_days: Annotated[int, Query(ge=1, le=180)] = 14,
    ) -> list[NearExpiryBatchOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_near_expiry_action_center(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                horizon_days=horizon_days,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/refunds",
        response_model=list[RefundAdjustmentOut],
        tags=["admin_bi"],
    )
    def get_admin_refunds(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[RefundAdjustmentOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_refund_adjustments(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                limit=limit,
            )

    @app.post(
        "/api/v1/stores/{store_id}/admin/refunds",
        response_model=RefundAdjustmentOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_refund(
        store_id: UUID,
        payload: RefundAdjustmentCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> RefundAdjustmentOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return record_refund_adjustment(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                payload=payload,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/settings",
        response_model=StoreSettingsOut,
        tags=["admin_bi"],
    )
    def get_admin_settings(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreSettingsOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return get_store_settings(conn, store_id=store_id, actor_user_id=user.id)

    @app.patch(
        "/api/v1/stores/{store_id}/admin/settings",
        response_model=StoreSettingsOut,
        tags=["admin_bi"],
    )
    def patch_admin_settings(
        store_id: UUID,
        payload: StoreSettingsUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreSettingsOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return update_store_settings(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                payload=payload,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/audit-logs",
        response_model=list[AuditLogOut],
        tags=["admin_bi"],
    )
    def get_admin_audit_logs(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        limit: Annotated[int, Query(ge=1, le=200)] = 80,
    ) -> list[AuditLogOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_store_audit_logs(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                limit=limit,
            )

    # ------------------------------------------------------------------
    # Catalog CRUD, Promo Banners, Feature Flags & Observability (0003j)
    # ------------------------------------------------------------------
    @app.get(
        "/api/v1/stores/{store_id}/banners",
        response_model=list[StoreBannerOut],
        tags=["storefront"],
    )
    def get_public_banners(
        store_id: UUID,
        request: Request,
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[StoreBannerOut]:
        enforce_ip_rate_limit(request, storefront_limiter, scope="public_banners")
        with db.db_transaction(pool=pool) as conn:
            return list_public_store_banners(conn, store_id=store_id)

    @app.post(
        "/api/v1/stores/{store_id}/admin/products",
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_product(
        store_id: UUID,
        payload: StoreProductCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return create_store_product_and_offer(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                payload=payload,
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/offers/{offer_id}/catalog",
        tags=["admin_bi"],
    )
    def patch_admin_offer_catalog(
        store_id: UUID,
        offer_id: UUID,
        payload: StoreOfferCatalogUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return update_store_offer_catalog(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                offer_id=offer_id,
                payload=payload,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/banners",
        response_model=list[StoreBannerOut],
        tags=["admin_bi"],
    )
    def get_admin_banners(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[StoreBannerOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_admin_store_banners(conn, store_id=store_id, actor_user_id=user.id)

    @app.post(
        "/api/v1/stores/{store_id}/admin/banners",
        response_model=StoreBannerOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_banner(
        store_id: UUID,
        payload: StoreBannerCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreBannerOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return create_store_banner(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                payload=payload,
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/banners/{banner_id}",
        response_model=StoreBannerOut,
        tags=["admin_bi"],
    )
    def patch_admin_banner(
        store_id: UUID,
        banner_id: UUID,
        payload: StoreBannerUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreBannerOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return update_store_banner(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                banner_id=banner_id,
                payload=payload,
            )

    @app.delete(
        "/api/v1/stores/{store_id}/admin/banners/{banner_id}",
        tags=["admin_bi"],
    )
    def delete_admin_banner(
        store_id: UUID,
        banner_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return delete_store_banner(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                banner_id=banner_id,
            )

    @app.post(
        "/api/v1/telemetry/client-error",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["observability"],
    )
    def post_client_error(
        payload: ClientErrorCreate,
        request: Request,
        user: Annotated[AuthenticatedUser | None, Depends(get_optional_user)] = None,
    ) -> dict[str, bool]:
        enforce_ip_rate_limit(request, telemetry_limiter, scope="client_error")
        record_app_error(
            source="frontend",
            severity=payload.severity,
            store_id=payload.store_id,
            user_id=user.id if user else None,
            endpoint_or_path=payload.endpoint_or_path,
            http_status=payload.http_status,
            error_code=payload.error_code,
            message=payload.message,
            stack_excerpt=payload.stack_excerpt,
            user_agent=request.headers.get("user-agent"),
        )
        return {"accepted": True}

    @app.post(
        "/api/v1/feedback",
        response_model=CustomerFeedbackOut,
        status_code=status.HTTP_201_CREATED,
        tags=["observability"],
    )
    def post_customer_feedback(
        payload: CustomerFeedbackCreate,
        request: Request,
        pool: Annotated[Any, Depends(get_db_pool)],
        user: Annotated[AuthenticatedUser | None, Depends(get_optional_user)] = None,
    ) -> CustomerFeedbackOut:
        enforce_ip_rate_limit(request, feedback_limiter, scope="customer_feedback")
        with db.backend_write_transaction(
            user_id=user.id if user else UUID(int=0),
            pool=pool,
        ) if user else db.db_transaction(pool=pool) as conn:
            return submit_customer_feedback(
                conn,
                payload=payload,
                user_id=user.id if user else None,
                household_id=payload.household_id if user else None,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/transactions",
        response_model=list[TransactionLogOut],
        tags=["admin_bi"],
    )
    def get_admin_transactions(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        event_type: Annotated[str | None, Query(max_length=80)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[TransactionLogOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            from app.services.admin_bi import _get_actor_permissions

            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            return list_transactions_log(
                conn, store_id=store_id, event_type=event_type, limit=limit
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/error-logs",
        response_model=list[AppErrorLogOut],
        tags=["admin_bi"],
    )
    def get_admin_error_logs(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        source: Annotated[str | None, Query(max_length=20)] = None,
        unresolved_only: bool = False,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[AppErrorLogOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            from app.services.admin_bi import _get_actor_permissions

            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            return list_app_error_logs(
                conn,
                store_id=store_id,
                source=source,
                unresolved_only=unresolved_only,
                limit=limit,
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/error-logs/{error_id}/resolve",
        response_model=AppErrorLogOut,
        tags=["admin_bi"],
    )
    def patch_admin_resolve_error(
        store_id: UUID,
        error_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        is_resolved: bool = True,
    ) -> AppErrorLogOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            from app.services.admin_bi import _get_actor_permissions

            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            updated = resolve_app_error_log(
                conn,
                store_id=store_id,
                error_id=error_id,
                actor_user_id=user.id,
                is_resolved=is_resolved,
            )
            if updated is None:
                raise StoreOpsNotFoundError("Error log not found")
            return updated

    @app.post(
        "/api/v1/stores/{store_id}/admin/error-logs/purge",
        tags=["admin_bi"],
    )
    def post_admin_purge_errors(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        older_than_days: Annotated[int, Query(ge=1, le=365)] = 30,
    ) -> dict[str, int]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            from app.services.admin_bi import _get_actor_permissions

            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            deleted = purge_old_error_logs(conn, store_id=store_id, older_than_days=older_than_days)
            return {"deleted": deleted}

    @app.get(
        "/api/v1/stores/{store_id}/admin/feedback",
        response_model=list[CustomerFeedbackOut],
        tags=["admin_bi"],
    )
    def get_admin_feedback(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        status_filter: Annotated[str | None, Query(alias="status", max_length=20)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[CustomerFeedbackOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            from app.services.admin_bi import _get_actor_permissions

            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            return list_customer_feedback(
                conn, store_id=store_id, status=status_filter, limit=limit
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/feedback/{feedback_id}",
        response_model=CustomerFeedbackOut,
        tags=["admin_bi"],
    )
    def patch_admin_feedback(
        store_id: UUID,
        feedback_id: UUID,
        payload: CustomerFeedbackAdminUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> CustomerFeedbackOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            from app.services.admin_bi import _get_actor_permissions

            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            updated = update_customer_feedback(
                conn,
                store_id=store_id,
                feedback_id=feedback_id,
                actor_user_id=user.id,
                payload=payload,
            )
            if updated is None:
                raise StoreOpsNotFoundError("Feedback entry not found")
            return updated

    # ------------------------------------------------------------------
    # 6-Stage Order Lifecycle, Finance (Payroll/OpEx/Purchases) & Bulk Import (0003l)
    # ------------------------------------------------------------------
    @app.post(
        "/api/v1/stores/{store_id}/picker/orders/{order_id}/confirm",
        tags=["store_ops"],
    )
    def post_confirm_store_order(
        store_id: UUID,
        order_id: UUID,
        payload: PrepaidConfirmRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return confirm_store_order(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
                external_reference=payload.external_reference,
            )

    @app.post(
        "/api/v1/stores/{store_id}/picker/orders/{order_id}/dispatch",
        tags=["store_ops"],
    )
    def post_dispatch_order(
        store_id: UUID,
        order_id: UUID,
        payload: OrderDispatchRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return dispatch_packed_order(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
                driver_name=payload.driver_name,
                driver_phone=payload.driver_phone,
            )

    @app.post(
        "/api/v1/stores/{store_id}/picker/orders/{order_id}/deliver",
        tags=["store_ops"],
    )
    def post_deliver_order(
        store_id: UUID,
        order_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return mark_order_delivered(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/finance-summary",
        response_model=StoreFinanceSummaryOut,
        tags=["admin_bi"],
    )
    def get_finance_summary(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        days: Annotated[int, Query(ge=1, le=365)] = 30,
    ) -> StoreFinanceSummaryOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return get_store_finance_summary(
                conn, store_id=store_id, actor_user_id=user.id, days=days
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/expenses",
        response_model=list[StoreExpenseOut],
        tags=["admin_bi"],
    )
    def get_admin_expenses(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        days: Annotated[int, Query(ge=1, le=365)] = 90,
    ) -> list[StoreExpenseOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_store_expenses(conn, store_id=store_id, actor_user_id=user.id, days=days)

    @app.post(
        "/api/v1/stores/{store_id}/admin/expenses",
        response_model=StoreExpenseOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_expense(
        store_id: UUID,
        payload: StoreExpenseCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreExpenseOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return create_store_expense(
                conn, store_id=store_id, actor_user_id=user.id, payload=payload
            )

    @app.delete(
        "/api/v1/stores/{store_id}/admin/expenses/{expense_id}",
        tags=["admin_bi"],
    )
    def delete_admin_expense(
        store_id: UUID,
        expense_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return delete_store_expense(
                conn, store_id=store_id, actor_user_id=user.id, expense_id=expense_id
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/purchases",
        response_model=list[SupplierPurchaseOut],
        tags=["admin_bi"],
    )
    def get_admin_purchases(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        days: Annotated[int, Query(ge=1, le=365)] = 90,
    ) -> list[SupplierPurchaseOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return list_supplier_purchases(conn, store_id=store_id, actor_user_id=user.id, days=days)

    @app.post(
        "/api/v1/stores/{store_id}/admin/purchases",
        response_model=SupplierPurchaseOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_purchase(
        store_id: UUID,
        payload: SupplierPurchaseCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> SupplierPurchaseOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return create_supplier_purchase(
                conn, store_id=store_id, actor_user_id=user.id, payload=payload
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/purchases/{purchase_id}",
        response_model=SupplierPurchaseOut,
        tags=["admin_bi"],
    )
    def patch_admin_purchase(
        store_id: UUID,
        purchase_id: UUID,
        payload: SupplierPurchasePaymentUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> SupplierPurchaseOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return update_supplier_purchase_payment(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                purchase_id=purchase_id,
                payload=payload,
            )

    @app.post(
        "/api/v1/stores/{store_id}/admin/products/bulk-import",
        response_model=BulkImportResultOut,
        tags=["admin_bi"],
    )
    def post_admin_bulk_import(
        store_id: UUID,
        payload: BulkImportRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> BulkImportResultOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            role, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_edit_prices:
                raise StoreOpsForbiddenError("Missing can_edit_prices permission")
            return preview_or_apply_bulk_import(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                actor_role=role,
                filename=payload.filename,
                content_base64=payload.content_base64,
                dry_run=payload.dry_run,
            )

    # ------------------------------------------------------------------
    # CRM, Notifications, Targeted & Automated Offers + Order Cancel (0003n)
    # ------------------------------------------------------------------
    @app.get("/api/v1/notifications", response_model=list[NotificationOut], tags=["crm"])
    def get_my_notifications(
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        limit: Annotated[int, Query(ge=1, le=100)] = 40,
    ) -> list[NotificationOut]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_my_notifications(conn, user_id=user.id, limit=limit)

    @app.post("/api/v1/notifications/{notification_id}/read", tags=["crm"])
    def post_mark_notification_read(
        notification_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, bool]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return {"updated": mark_notification_read(conn, user_id=user.id, notification_id=notification_id)}

    @app.post("/api/v1/notifications/read-all", tags=["crm"])
    def post_mark_all_notifications_read(
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, int]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return {"updated": mark_all_notifications_read(conn, user_id=user.id)}

    @app.get("/api/v1/stores/{store_id}/my-offers", tags=["crm"])
    def get_my_store_offers(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[dict[str, Any]]:
        with db.rls_transaction(user_id=user.id, pool=pool) as conn:
            return list_eligible_offers_for_customer(conn, store_id=store_id, user_id=user.id)

    @app.post("/api/v1/households/{household_id}/orders/{order_id}/cancel", tags=["storefront"])
    def post_cancel_customer_order(
        household_id: UUID,
        order_id: UUID,
        payload: OrderCancelRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.backend_write_transaction(user_id=user.id, pool=pool) as conn:
            return cancel_customer_order(
                conn,
                household_id=household_id,
                actor_user_id=user.id,
                order_id=order_id,
                reason=payload.reason,
            )

    @app.post("/api/v1/stores/{store_id}/picker/orders/{order_id}/cancel", tags=["store_ops"])
    def post_cancel_store_order(
        store_id: UUID,
        order_id: UUID,
        payload: OrderCancelRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            return cancel_store_order(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                order_id=order_id,
                reason=payload.reason,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/customers",
        response_model=list[CustomerCrmSummaryOut],
        tags=["admin_bi"],
    )
    def get_admin_customers(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
        segment: Annotated[str | None, Query(max_length=20)] = None,
    ) -> list[CustomerCrmSummaryOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            return list_store_customers_crm(conn, store_id=store_id, segment=segment)

    @app.post("/api/v1/stores/{store_id}/admin/notifications/send", tags=["admin_bi"])
    def post_admin_send_notification(
        store_id: UUID,
        payload: AdminNotificationSendRequest,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, int]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            role, perms = _get_actor_permissions(conn, store_id, user.id)
            if not perms.can_manage_staff:
                raise StoreOpsForbiddenError("Missing can_manage_staff permission")
            return send_admin_notification(
                conn,
                store_id=store_id,
                actor_user_id=user.id,
                actor_role=role,
                payload=payload,
            )

    @app.get(
        "/api/v1/stores/{store_id}/admin/offers-promo",
        response_model=list[StoreOfferPromoOut],
        tags=["admin_bi"],
    )
    def get_admin_promo_offers(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[StoreOfferPromoOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return list_admin_offers(conn, store_id=store_id)

    @app.post(
        "/api/v1/stores/{store_id}/admin/offers-promo",
        response_model=StoreOfferPromoOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_promo_offer(
        store_id: UUID,
        payload: StoreOfferPromoCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreOfferPromoOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            role, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return create_admin_offer(
                conn, store_id=store_id, actor_user_id=user.id, actor_role=role, payload=payload
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/offers-promo/{offer_id}",
        response_model=StoreOfferPromoOut,
        tags=["admin_bi"],
    )
    def patch_admin_promo_offer(
        store_id: UUID,
        offer_id: UUID,
        payload: StoreOfferPromoUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> StoreOfferPromoOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            role, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return update_admin_offer(
                conn, store_id=store_id, actor_user_id=user.id, actor_role=role, offer_id=offer_id, payload=payload
            )

    @app.delete("/api/v1/stores/{store_id}/admin/offers-promo/{offer_id}", tags=["admin_bi"])
    def delete_admin_promo_offer(
        store_id: UUID,
        offer_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return delete_admin_offer(conn, store_id=store_id, offer_id=offer_id)

    @app.get(
        "/api/v1/stores/{store_id}/admin/automations",
        response_model=list[OfferAutomationOut],
        tags=["admin_bi"],
    )
    def get_admin_automations(
        store_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> list[OfferAutomationOut]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return list_offer_automations(conn, store_id=store_id)

    @app.post(
        "/api/v1/stores/{store_id}/admin/automations",
        response_model=OfferAutomationOut,
        status_code=status.HTTP_201_CREATED,
        tags=["admin_bi"],
    )
    def post_admin_automation(
        store_id: UUID,
        payload: OfferAutomationCreate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> OfferAutomationOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            role, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return create_offer_automation(
                conn, store_id=store_id, actor_user_id=user.id, actor_role=role, payload=payload
            )

    @app.patch(
        "/api/v1/stores/{store_id}/admin/automations/{rule_id}",
        response_model=OfferAutomationOut,
        tags=["admin_bi"],
    )
    def patch_admin_automation(
        store_id: UUID,
        rule_id: UUID,
        payload: OfferAutomationUpdate,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> OfferAutomationOut:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return update_offer_automation(conn, store_id=store_id, rule_id=rule_id, payload=payload)

    @app.delete("/api/v1/stores/{store_id}/admin/automations/{rule_id}", tags=["admin_bi"])
    def delete_admin_automation(
        store_id: UUID,
        rule_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        pool: Annotated[Any, Depends(get_db_pool)],
    ) -> dict[str, Any]:
        with db.ops_write_transaction(user_id=user.id, pool=pool) as conn:
            _, perms = _get_actor_permissions(conn, store_id, user.id)
            if not (perms.can_edit_prices or perms.can_manage_staff):
                raise StoreOpsForbiddenError("Missing permission")
            return delete_offer_automation(conn, store_id=store_id, rule_id=rule_id)

    app.include_router(logistics_router)
    app.include_router(pos_router)
    return app


app = create_app()
