"""Pydantic v2 API contracts for FoodWise AI MVP 1A.

Mirrors `database/migrations/0001_mvp1a.sql` exactly:
- Uses `Decimal` for all money, weight, and quantity fields (never `float`).
- Rejects unknown fields on write payloads (`extra="forbid"`).
- Never accepts a stored `expiry_state` column; exposes `derived_expiry_status`.
- Enforces Open Food Facts fallback flags (`is_estimated=True`, `is_verified=False`,
  unpriced) and owner-side dietary constraint XOR rules (`chk_udc_type_code`).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Shared Enum Literals (mirror PostgreSQL CHECK constraints in 0001_mvp1a.sql)
# ---------------------------------------------------------------------------
CanonicalUnit = Literal["g", "ml", "pcs"]
PriceUnit = Literal["g", "kg", "ml", "l", "pcs"]
StorageLocation = Literal["fridge", "freezer", "pantry"]
DerivedExpiryStatus = Literal["valid", "expired", "unknown"]
VerificationStatus = Literal["unverified", "user_confirmed"]
IdentityConfidence = Literal["confirmed", "barcode_matched", "receipt_ocr", "manual"]
InventorySource = Literal["barcode", "manual", "receipt", "store_order"]
ConsumptionEventType = Literal[
    "cooked",
    "consumed_raw",
    "wasted_expired",
    "wasted_spoiled",
    "adjusted",
]
ProductDataSource = Literal["off", "manual", "local_store"]
PriceSource = Literal["open_prices", "manual_store", "user_reported", "admin"]
PreferredLang = Literal["ar", "en"]
CustomerSegment = Literal["new", "vip", "occasional", "at_risk"]
HouseholdRole = Literal["household_owner", "household_member"]
MembershipStatus = Literal["active", "invited", "removed"]
AgeGroup = Literal["infant", "child", "teen", "adult", "senior"]
MemberProfileStatus = Literal["active", "away", "moved_out", "passed_away"]
RecipeInteractionEvent = Literal["view", "save", "cook", "skip", "dislike"]
PaymentMethod = Literal["cod", "instapay", "wallet"]
OrderStatus = Literal[
    "pending",
    "confirmed",
    "picking",
    "packed",
    "out_for_delivery",
    "delivered",
    "delivery_failed",
    "cancelled",
]
ConstraintType = Literal["allergen", "diet"]
ConstraintSeverity = Literal["strict", "avoid"]
AllergenCode = Literal[
    "gluten",
    "crustaceans",
    "eggs",
    "fish",
    "peanuts",
    "soybeans",
    "milk",
    "tree_nuts",
    "celery",
    "mustard",
    "sesame",
    "sulphites",
    "lupin",
    "molluscs",
]
DietCode = Literal[
    "lactose_free",
    "gluten_free",
    "vegan",
    "vegetarian",
    "low_sugar",
    "halal",
    "diabetic_friendly",
]
TargetScope = Literal["whole_household", "selected_members"]
AllergenSafetyState = Literal[
    "SAFE_VERIFIED",
    "BLOCKED_CONTAINS",
    "BLOCKED_TRACE",
    "UNKNOWN",
    "CONFLICT",
]
RetrievalMode = Literal["hybrid", "vector_only", "fts_only", "pantry_only"]
MeasureStatus = Literal["verified", "taste_only", "unverified"]
PreparationState = Literal["raw", "cooked", "as_sold"]
ComparisonMetric = Literal[
    "protein_100g",
    "calories_100g",
    "fiber_100g",
    "sugar_100g",
    "fat_100g",
    "carbs_100g",
    "sodium_mg_100g",
    "price_per_100g_egp",
    "protein_per_100_kcal",
]
GenerationMode = Literal[
    "llm_grounded",
    "deterministic_fallback",
    "clarification_needed",
    "no_safe_match",
]


class _StrictInput(BaseModel):
    """Base for client write payloads: strips whitespace and forbids unknown keys."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _ReadModel(BaseModel):
    """Base for DB-backed read responses."""

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# System / Health
# ---------------------------------------------------------------------------
class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "error"]
    timezone: str


# ---------------------------------------------------------------------------
# Context 1 — Canonical Catalog, Barcode Lookup & Price History
# ---------------------------------------------------------------------------
class IngredientOut(_ReadModel):
    id: UUID
    slug: str
    name_en: str
    name_ar: str
    category: str
    canonical_unit: CanonicalUnit
    is_perishable: bool
    default_storage: StorageLocation
    is_active: bool


class UnitConversionOut(_ReadModel):
    id: UUID
    ingredient_id: UUID | None = None
    from_unit: str
    to_canonical_unit: CanonicalUnit
    factor: Decimal = Field(gt=0)
    is_verified: bool
    notes: str | None = None


class ProductOut(_ReadModel):
    """Product record from `public.products` or an unsaved Open Food Facts draft."""

    id: UUID | None = None
    barcode: str | None = None
    name_ar: str = Field(min_length=1, max_length=255)
    name_en: str | None = None
    brand: str | None = None
    category: str = Field(min_length=1, max_length=120)
    pack_size_value: Decimal | None = Field(default=None, gt=0)
    pack_size_unit: CanonicalUnit | None = None
    pack_size_canonical_g_ml: Decimal | None = Field(default=None, gt=0)
    is_perishable: bool | None = None
    image_url: str | None = None
    image_front_url: str | None = None
    image_ingredients_url: str | None = None
    image_nutrition_url: str | None = None
    image_license: str | None = None
    image_attribution: str | None = None
    ingredients_text: str | None = None
    ingredients_text_en: str | None = None
    ingredients_text_ar: str | None = None
    source_additives_tags: list[str] = Field(default_factory=list)
    source_allergens_tags: list[str] = Field(default_factory=list)
    source_traces_tags: list[str] = Field(default_factory=list)
    data_source: ProductDataSource
    source_url: str | None = None
    is_estimated: bool = False
    is_verified: bool = False

    @model_validator(mode="after")
    def validate_pack_size_pair(self) -> "ProductOut":
        if (self.pack_size_value is None) != (self.pack_size_unit is None):
            raise ValueError("pack_size_value and pack_size_unit must both be present or both be null")
        if self.pack_size_value is None and self.pack_size_canonical_g_ml is not None:
            raise ValueError("pack_size_canonical_g_ml requires a known pack size")
        return self


class ProductPriceCreate(_StrictInput):
    """User-reported price observation (append-only; server enforces unverified flag)."""

    product_id: UUID
    price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="EGP", pattern=r"^[A-Z]{3}$")
    package_quantity: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    unit: PriceUnit
    observed_at: datetime | None = None


class ProductPriceOut(_ReadModel):
    id: UUID
    product_id: UUID
    store_id: UUID | None = None
    price: Decimal = Field(gt=0)
    currency: str
    package_quantity: Decimal = Field(gt=0)
    unit: PriceUnit
    price_per_100_base: Decimal | None = None
    observed_at: datetime
    source: PriceSource
    submitted_by: UUID | None = None
    is_verified: bool
    created_at: datetime


class BarcodeLookupResponse(BaseModel):
    """Result of `GET /api/v1/products/barcode/{ean}` with fail-safe OFF fallback."""

    barcode: str = Field(min_length=8, max_length=32)
    source: Literal["catalog", "open_food_facts", "not_found"]
    product: ProductOut | None = None
    latest_price: ProductPriceOut | None = None
    is_estimated: bool = False
    is_verified: bool = False
    notice: str | None = None

    @model_validator(mode="after")
    def enforce_source_invariants(self) -> "BarcodeLookupResponse":
        if self.source == "not_found":
            if self.product is not None or self.latest_price is not None:
                raise ValueError("not_found barcode response must not carry product or price")
        elif self.source == "open_food_facts":
            if self.product is None:
                raise ValueError("open_food_facts response must include product metadata")
            if not self.is_estimated or self.is_verified:
                raise ValueError(
                    "Open Food Facts fallback must be flagged is_estimated=True, is_verified=False"
                )
            if self.latest_price is not None:
                raise ValueError("Open Food Facts fallback must never be auto-priced")
        elif self.source == "catalog" and self.product is None:
            raise ValueError("catalog barcode response must include product")
        return self


# ---------------------------------------------------------------------------
# Context 2 — Profiles, Households, Dietary Constraints, Inventory & Logs
# ---------------------------------------------------------------------------
class ProfileUpdate(_StrictInput):
    """Editable profile fields only (excludes server-managed `customer_segment`)."""

    full_name: str | None = Field(default=None, max_length=150)
    phone: str | None = Field(default=None, max_length=32)
    preferred_lang: PreferredLang | None = None


class ProfileOut(_ReadModel):
    id: UUID
    full_name: str
    phone: str | None = None
    customer_segment: CustomerSegment
    preferred_lang: PreferredLang
    created_at: datetime
    updated_at: datetime


class HouseholdCreate(_StrictInput):
    name: str = Field(min_length=1, max_length=120)
    household_size: int = Field(default=1, ge=1, le=50)
    default_budget_egp: Decimal | None = Field(
        default=None,
        ge=0,
        max_digits=12,
        decimal_places=2,
    )


class HouseholdUpdate(_StrictInput):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    household_size: int | None = Field(default=None, ge=1, le=50)
    default_budget_egp: Decimal | None = Field(
        default=None,
        ge=0,
        max_digits=12,
        decimal_places=2,
    )


class HouseholdOut(_ReadModel):
    id: UUID
    name: str
    household_size: int
    default_budget_egp: Decimal | None = None
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class HouseholdMemberOut(_ReadModel):
    household_id: UUID
    user_id: UUID
    role: HouseholdRole
    status: MembershipStatus
    joined_at: datetime


class HouseholdMemberProfileCreate(_StrictInput):
    display_name: str = Field(min_length=1, max_length=80)
    birth_year: int | None = Field(default=None, ge=1900, le=2100)
    age_group: AgeGroup = "adult"
    avatar_color: str = Field(default="#f96302", pattern=r"^#[0-9A-Fa-f]{6}$")
    linked_user_id: UUID | None = None


class HouseholdMemberProfileUpdate(_StrictInput):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    birth_year: int | None = Field(default=None, ge=1900, le=2100)
    age_group: AgeGroup | None = None
    avatar_color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    status: MemberProfileStatus | None = None


class HouseholdMemberProfileOut(_ReadModel):
    id: UUID
    household_id: UUID
    linked_user_id: UUID | None = None
    display_name: str
    birth_year: int | None = None
    age_group: AgeGroup
    avatar_color: str
    status: MemberProfileStatus
    derived_age_years: int | None = None
    portion_multiplier: Decimal
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class DietaryConstraintCreate(_StrictInput):
    """Structured allergen or diet rule (owner-only write, mirrors `chk_udc_type_code`)."""

    member_user_id: UUID | None = None
    member_profile_id: UUID | None = None
    constraint_type: ConstraintType
    allergen_code: AllergenCode | None = None
    diet_code: DietCode | None = None
    severity: ConstraintSeverity = "strict"

    @model_validator(mode="after")
    def enforce_type_code_xor(self) -> "DietaryConstraintCreate":
        if self.member_user_id is not None and self.member_profile_id is not None:
            raise ValueError(
                "Only one of member_user_id or member_profile_id may be set"
            )
        if self.constraint_type == "allergen":
            if self.allergen_code is None or self.diet_code is not None:
                raise ValueError(
                    "constraint_type='allergen' requires allergen_code and forbids diet_code"
                )
        elif self.diet_code is None or self.allergen_code is not None:
            raise ValueError(
                "constraint_type='diet' requires diet_code and forbids allergen_code"
            )
        return self


class DietaryConstraintOut(_ReadModel):
    id: UUID
    household_id: UUID
    member_user_id: UUID | None = None
    member_profile_id: UUID | None = None
    constraint_type: ConstraintType
    allergen_code: AllergenCode | None = None
    diet_code: DietCode | None = None
    severity: ConstraintSeverity
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class InventoryBatchCreate(_StrictInput):
    """Create a home pantry batch (NO stored expiry_state; derived dynamically).

    Accepts EITHER a canonical catalog `ingredient_id` OR a free-form
    `custom_item_name` (mapped to an inactive fail-closed sentinel with zero
    fabricated allergen `free_of` claims).
    """

    ingredient_id: UUID | None = None
    custom_item_name: str | None = Field(default=None, min_length=1, max_length=120)
    product_id: UUID | None = None
    quantity: Decimal = Field(gt=0, max_digits=10, decimal_places=3)
    unit: str = Field(min_length=1, max_length=32)
    purchased_at: date | None = None
    expires_at: date | None = None
    storage_location: StorageLocation
    opened_at: datetime | None = None
    identity_confidence: IdentityConfidence = "manual"
    verification_status: VerificationStatus = "unverified"
    source: InventorySource = "manual"

    @field_validator("unit")
    @classmethod
    def normalize_unit(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("unit cannot be empty")
        return cleaned

    @model_validator(mode="after")
    def enforce_ingredient_or_custom_xor(self) -> "InventoryBatchCreate":
        has_ing = self.ingredient_id is not None
        has_custom = bool(self.custom_item_name and self.custom_item_name.strip())
        if has_ing == has_custom:
            raise ValueError("Provide either ingredient_id or custom_item_name, not both or neither")
        return self


class InventoryBatchUpdate(_StrictInput):
    """Partial update for a home pantry batch (expiry/storage/opened confirmation).

    Quantity mutations are intentionally excluded so deductions always flow
    through `ConsumptionDeductionCreate` and append-only `consumption_logs`.
    """

    expires_at: date | None = None
    storage_location: StorageLocation | None = None
    opened_at: datetime | None = None
    verification_status: VerificationStatus | None = None

    @model_validator(mode="after")
    def validate_patch_fields(self) -> "InventoryBatchUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided for update")
        if "storage_location" in self.model_fields_set and self.storage_location is None:
            raise ValueError("storage_location cannot be null")
        if "verification_status" in self.model_fields_set and self.verification_status is None:
            raise ValueError("verification_status cannot be null")
        return self


class InventoryBatchOut(_ReadModel):
    """Mirrors `public.v_user_inventory_status` (dynamic derived expiry)."""

    id: UUID
    household_id: UUID
    ingredient_id: UUID
    custom_item_name: str | None = None
    ingredient_name_ar: str | None = None
    ingredient_name_en: str | None = None
    product_id: UUID | None = None
    quantity: Decimal = Field(ge=0)
    unit: str
    canonical_qty: Decimal = Field(ge=0)
    canonical_unit: CanonicalUnit
    purchased_at: date | None = None
    expires_at: date | None = None
    storage_location: StorageLocation
    opened_at: datetime | None = None
    is_opened: bool
    identity_confidence: IdentityConfidence
    verification_status: VerificationStatus
    source: InventorySource
    derived_expiry_status: DerivedExpiryStatus
    days_until_expiry: int | None = None
    created_at: datetime
    updated_at: datetime


class ConsumptionDeductionCreate(_StrictInput):
    """Explicitly confirmed deduction from a `valid` inventory batch (append-only)."""

    inventory_batch_id: UUID
    event_type: ConsumptionEventType
    qty_deducted: Decimal = Field(gt=0, max_digits=10, decimal_places=3)
    canonical_unit: CanonicalUnit
    is_confirmed: Literal[True] = True
    recipe_id: UUID | None = None
    estimated_value_egp: Decimal | None = Field(
        default=None,
        ge=0,
        max_digits=12,
        decimal_places=2,
    )


class ConsumptionLogOut(_ReadModel):
    id: UUID
    household_id: UUID
    inventory_batch_id: UUID
    ingredient_id: UUID
    recipe_id: UUID | None = None
    event_type: ConsumptionEventType
    qty_deducted: Decimal = Field(gt=0)
    canonical_unit: CanonicalUnit
    is_confirmed: bool
    estimated_value_egp: Decimal | None = None
    logged_by: UUID
    logged_at: datetime


# ---------------------------------------------------------------------------
# Context 3 — Store Commerce & Checkout
# ---------------------------------------------------------------------------
class StoreInventoryReservationOut(_ReadModel):
    """Provisional stock hold returned when checkout reserves store inventory."""

    id: UUID
    order_id: UUID
    order_item_id: UUID
    store_id: UUID
    store_offer_id: UUID
    qty: int = Field(gt=0)
    expires_at: datetime | None = None


class StorefrontOfferOut(_ReadModel):
    """Customer-safe product offer with final sell price and sellable quantity."""

    store_offer_id: UUID
    store_id: UUID
    product: ProductOut
    price_egp: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    markdown_pct: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)
    sell_price_egp: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    sellable_qty: int = Field(gt=0)
    last_updated: datetime


# ---------------------------------------------------------------------------
# Phase 2A — Hybrid RAG Recipe Search, per_100g Comparison & Copilot
# ---------------------------------------------------------------------------
def _validate_household_scope(
    *,
    household_id: UUID | None,
    target_scope: TargetScope,
    target_member_ids: list[UUID],
) -> None:
    if target_member_ids and household_id is None:
        raise ValueError("household_id is required when target_member_ids is provided")
    if target_scope == "selected_members":
        if household_id is None:
            raise ValueError("household_id is required for target_scope='selected_members'")
        if not target_member_ids:
            raise ValueError(
                "target_member_ids cannot be empty for target_scope='selected_members'"
            )


class RecipeSearchRequest(_StrictInput):
    """Input payload for Hybrid RAG recipe retrieval with fail-closed safety."""

    query_text: str = Field(default="", max_length=300)
    household_id: UUID | None = None
    target_scope: TargetScope = "whole_household"
    target_member_ids: list[UUID] = Field(default_factory=list, max_length=25)
    cuisine: str | None = Field(default=None, min_length=1, max_length=60)
    top_k: int = Field(default=5, ge=1, le=200)
    near_expiry_days: int = Field(default=3, ge=0, le=30)

    @model_validator(mode="after")
    def validate_scope(self) -> "RecipeSearchRequest":
        _validate_household_scope(
            household_id=self.household_id,
            target_scope=self.target_scope,
            target_member_ids=self.target_member_ids,
        )
        return self


class RecipeCitationOut(_ReadModel):
    """Mirrors `app.services.rag.RecipeCitation`."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    source: str
    source_url: str
    data_source_id: UUID | None = None
    license_status: str
    is_verified: bool


class RecipeIngredientLineOut(_ReadModel):
    """Mirrors `app.services.rag.RecipeIngredientLine`."""

    ingredient_id: UUID
    slug: str
    name_ar: str
    name_en: str
    quantity: Decimal
    unit: str
    canonical_qty: Decimal
    canonical_unit: CanonicalUnit
    is_optional: bool
    display_note: str | None = None
    measure_status: MeasureStatus


class RetrievedRecipeOut(_ReadModel):
    """Mirrors `app.services.rag.RetrievedRecipe`."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    cuisine: str | None = None
    servings: int
    prep_time_min: int | None = None
    cook_time_min: int | None = None
    instructions_ar: str | None = None
    instructions_en: str | None = None
    image_url: str | None = None
    tags: list[str]
    citation: RecipeCitationOut
    rrf_score: Decimal
    vector_rank: int | None = None
    fts_rank: int | None = None
    cosine_distance: Decimal | None = None
    ingredients: list[RecipeIngredientLineOut]
    matched_pantry_slugs: list[str]
    near_expiry_matched_slugs: list[str]
    missing_ingredient_slugs: list[str]
    pantry_coverage_ratio: Decimal
    has_unverified_units: bool


class ExcludedRecipeDiagnosticOut(_ReadModel):
    """Mirrors `app.services.rag.ExcludedRecipeDiagnostic`."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    worst_state: AllergenSafetyState
    notices_ar: list[str]


class RecipeSearchResponse(_ReadModel):
    """Mirrors `app.services.rag.HybridRetrievalResult`."""

    query_text: str
    retrieval_mode: RetrievalMode
    active_allergens: list[AllergenCode]
    recipes: list[RetrievedRecipeOut]
    excluded_by_allergen: list[ExcludedRecipeDiagnosticOut]
    excluded_counts_by_state: dict[str, int]
    safety_notices_ar: list[str]


class NutritionComparisonItemOut(_ReadModel):
    """Mirrors `app.services.copilot.NutritionComparisonItem`."""

    item_kind: Literal["ingredient", "product"]
    item_id: UUID
    slug_or_barcode: str
    name_ar: str
    name_en: str
    state: PreparationState
    calories_100g: Decimal | None = None
    protein_100g: Decimal | None = None
    carbs_100g: Decimal | None = None
    fat_100g: Decimal | None = None
    sugar_100g: Decimal | None = None
    fiber_100g: Decimal | None = None
    sodium_mg_100g: Decimal | None = None
    protein_per_100_kcal: Decimal | None = None
    price_egp: Decimal | None = None
    price_per_100g_egp: Decimal | None = None
    price_observed_at: datetime | None = None
    is_estimated: bool
    is_verified: bool
    source_url: str | None = None


class Per100gComparisonOut(_ReadModel):
    """Mirrors `app.services.copilot.Per100gComparisonResult`."""

    metric: ComparisonMetric
    higher_is_better: bool
    ranked_items: list[NutritionComparisonItemOut]
    unranked_items: list[NutritionComparisonItemOut]
    winner_slug_or_barcode: str | None = None
    state_mismatch_warning_ar: str | None = None
    summary_ar: str


class GroundedRecipeRecommendationOut(_ReadModel):
    """Mirrors `app.services.copilot.GroundedRecipeRecommendation`."""

    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    reason_ar: str
    source_url: str
    is_verified_recipe: bool
    matched_pantry_slugs: list[str]
    near_expiry_matched_slugs: list[str]
    missing_ingredient_slugs: list[str]
    pantry_coverage_ratio: Decimal
    has_unverified_units: bool


class CopilotAskRequest(_StrictInput):
    """Input payload for grounded Arabic Copilot answers and per-100g comparisons."""

    query_text: str = Field(default="", max_length=500)
    household_id: UUID | None = None
    target_scope: TargetScope = "whole_household"
    target_member_ids: list[UUID] = Field(default_factory=list, max_length=25)
    cuisine: str | None = Field(default=None, min_length=1, max_length=60)
    top_k: int = Field(default=5, ge=1, le=10)
    near_expiry_days: int = Field(default=3, ge=0, le=30)
    compare_ingredient_slugs: list[str] = Field(default_factory=list, max_length=10)
    compare_product_ids: list[UUID] = Field(default_factory=list, max_length=10)
    compare_metric: ComparisonMetric = "protein_100g"
    compare_state: PreparationState = "raw"

    @field_validator("compare_ingredient_slugs")
    @classmethod
    def normalize_compare_slugs(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in values:
            slug = raw.strip().lower()
            if not slug:
                raise ValueError("compare_ingredient_slugs entries cannot be empty")
            cleaned.append(slug)
        return cleaned

    @model_validator(mode="after")
    def validate_scope(self) -> "CopilotAskRequest":
        _validate_household_scope(
            household_id=self.household_id,
            target_scope=self.target_scope,
            target_member_ids=self.target_member_ids,
        )
        return self


class CopilotAskResponse(_ReadModel):
    """Mirrors `app.services.copilot.CopilotAnswer`."""

    answer_ar: str
    generation_mode: GenerationMode
    model_used: str | None = None
    needs_clarification: bool
    clarifying_question_ar: str | None = None
    recommendations: list[GroundedRecipeRecommendationOut]
    safety_notices_ar: list[str]
    excluded_counts_by_state: dict[str, int]
    comparison: Per100gComparisonOut | None = None
    citations: list[RecipeCitationOut]


class VoiceTranscribeRequest(_StrictInput):
    """Base64-encoded short microphone clip for Arabic speech-to-text."""

    audio_base64: str = Field(min_length=8, max_length=2_800_000)
    mime_type: str = Field(default="audio/webm", min_length=5, max_length=80)


class VoiceTranscribeResponse(_ReadModel):
    """Transcribed Arabic text from a short microphone recording."""

    transcript: str
    model_used: str


class RecipeInteractionCreate(_StrictInput):
    """Append-only household recipe reaction (save, cook, skip, dislike, view)."""

    recipe_id: UUID
    event_type: RecipeInteractionEvent
    context_json: dict[str, Any] = Field(default_factory=dict)


class RecipeInteractionOut(_ReadModel):
    id: UUID
    household_id: UUID
    user_id: UUID
    recipe_id: UUID
    event_type: RecipeInteractionEvent
    context_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class RecipeInteractionSummaryOut(_ReadModel):
    saved_recipe_ids: list[UUID] = Field(default_factory=list)
    disliked_recipe_ids: list[UUID] = Field(default_factory=list)
    cooked_recipe_ids: list[UUID] = Field(default_factory=list)
    cooked_this_week_count: int = 0


# ---------------------------------------------------------------------------
# Context 3 — Public Stores, Addresses, Carts, Checkout & Orders
# ---------------------------------------------------------------------------
class StoreFeatureFlags(_ReadModel):
    enable_fefo_batches: bool = True
    require_barcode_scan: bool = True
    enable_substitutions: bool = True
    require_manual_order_confirm: bool = True
    enable_automated_offers: bool = True
    enable_cod: bool = True
    enable_instapay: bool = True
    enable_promo_banners: bool = True
    enable_meal_planner: bool = True
    enable_ai_copilot: bool = True
    enable_customer_feedback: bool = True
    enable_client_error_logging: bool = True
    enable_pos: bool = True


class PublicStoreOut(_ReadModel):
    id: UUID
    name_ar: str
    name_en: str | None = None
    delivery_fee_egp: Decimal = Decimal("0.00")
    free_delivery_threshold_egp: Decimal | None = None
    min_order_egp: Decimal = Decimal("0.00")
    store_is_open: bool = True
    feature_flags: StoreFeatureFlags = Field(default_factory=StoreFeatureFlags)
    client_app_version: int = 1
    maintenance_mode: bool = False
    maintenance_message_ar: str | None = None
    maintenance_message_en: str | None = None


class CustomerAddressCreate(_StrictInput):
    label: str = Field(default="home", min_length=1, max_length=60)
    district: str = Field(min_length=1, max_length=120)
    street: str = Field(min_length=1, max_length=200)
    building: str = Field(min_length=1, max_length=60)
    floor: str | None = Field(default=None, max_length=30)
    apartment: str | None = Field(default=None, max_length=30)
    landmark: str | None = Field(default=None, max_length=200)
    phone: str = Field(min_length=6, max_length=32)
    lat: Decimal = Field(default=Decimal("30.044400"), ge=Decimal("-90"), le=Decimal("90"))
    lng: Decimal = Field(default=Decimal("31.235700"), ge=Decimal("-180"), le=Decimal("180"))
    is_default: bool = False
    is_shared_with_household: bool = True


class CustomerAddressOut(_ReadModel):
    id: UUID
    household_id: UUID
    user_id: UUID
    label: str
    district: str
    street: str
    building: str
    floor: str | None = None
    apartment: str | None = None
    landmark: str | None = None
    phone: str
    lat: Decimal
    lng: Decimal
    is_default: bool
    is_shared_with_household: bool
    created_at: datetime
    updated_at: datetime


class CartItemUpsert(_StrictInput):
    store_offer_id: UUID
    qty: int = Field(ge=0, le=50)


class CartItemOut(_ReadModel):
    id: UUID
    store_offer_id: UUID
    product_id: UUID
    name_ar: str
    name_en: str | None = None
    image_url: str | None = None
    qty: int
    unit_price_egp: Decimal
    markdown_pct: Decimal
    sell_price_egp: Decimal
    line_total_egp: Decimal
    sellable_qty: int


class CartOut(_ReadModel):
    cart_id: UUID | None = None
    store_id: UUID
    household_id: UUID
    items: list[CartItemOut] = Field(default_factory=list)
    subtotal_egp: Decimal = Decimal("0.00")
    offer_discount_egp: Decimal = Decimal("0.00")
    applied_offer_id: UUID | None = None
    applied_offer_title: str | None = None
    delivery_fee_egp: Decimal = Decimal("0.00")
    estimated_total_egp: Decimal = Decimal("0.00")


class CheckoutCreate(_StrictInput):
    address_id: UUID
    payment_method: PaymentMethod
    payment_reference: str | None = Field(default=None, max_length=120)


class CustomerOrderItemOut(_ReadModel):
    id: UUID
    product_id: UUID
    name_ar: str
    name_en: str | None = None
    image_url: str | None = None
    qty: int
    picked_qty: int
    unit_price_egp: Decimal
    item_discount_egp: Decimal
    substitution_status: str
    proposed_substitute_offer_id: UUID | None = None
    proposed_substitute_price_egp: Decimal | None = None
    substitution_price_diff_egp: Decimal | None = None
    substitution_reason: str | None = None
    proposed_substitute_name_ar: str | None = None
    proposed_substitute_name_en: str | None = None


class OrderOut(_ReadModel):
    id: UUID
    order_number: str
    store_id: UUID
    household_id: UUID
    status: OrderStatus
    payment_method: PaymentMethod
    gross_sales_egp: Decimal
    order_discount_egp: Decimal
    customer_delivery_fee_egp: Decimal
    payable_total_egp: Decimal
    dispatched_at: datetime | None = None
    arrived_at_door_at: datetime | None = None
    delivered_at: datetime | None = None
    delivery_failed_at: datetime | None = None
    delivery_failure_reason: str | None = None
    driver_name: str | None = None
    driver_phone: str | None = None
    created_at: datetime
    items: list[CustomerOrderItemOut] = Field(default_factory=list)
    reservations_count: int = 0
    inventory_synced: bool = False


class OrderInventorySyncOut(_ReadModel):
    order_id: UUID
    already_synced: bool = False
    added_batches: list[InventoryBatchOut] = Field(default_factory=list)
    skipped_items: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Context 2 — Lean LangGraph Meal Planner & Pack-Level Cost Engine
# ---------------------------------------------------------------------------
MealPlanMealType = Literal["breakfast", "lunch", "dinner", "snack"]
PricingStatus = Literal["store_offer", "catalog_price", "user_market", "unpriced"]
MealPlanStatus = Literal["draft", "active", "completed", "archived"]


class MealPlanGenerateRequest(_StrictInput):
    """Input payload for deterministic-first Lean LangGraph meal plan generation."""

    days: int = Field(default=3, ge=1, le=7)
    meals_per_day: int = Field(default=2, ge=1, le=3)
    servings: int | None = Field(default=None, ge=1, le=20)
    budget_egp: Decimal | None = Field(
        default=None, ge=Decimal("0"), max_digits=12, decimal_places=2
    )
    cuisine: str | None = Field(default=None, min_length=1, max_length=60)
    query_text: str = Field(default="", max_length=300)
    start_date: date | None = None
    target_scope: TargetScope = "whole_household"
    target_member_ids: list[UUID] = Field(default_factory=list, max_length=25)
    prioritize_near_expiry: bool = True
    save_plan: bool = True


class MealPlanUpdateRequest(_StrictInput):
    """Rename, change budget, or update status on a saved meal plan."""

    title: str | None = Field(default=None, min_length=1, max_length=160)
    budget_egp: Decimal | None = Field(
        default=None, ge=Decimal("0"), max_digits=12, decimal_places=2
    )
    status: MealPlanStatus | None = None


class MealPlanItemAddRequest(_StrictInput):
    """Add a safe catalog recipe to an existing meal plan."""

    recipe_id: UUID
    planned_date: date
    meal_type: MealPlanMealType
    servings: int = Field(default=2, ge=1, le=20)


class MealPlanItemUpdateRequest(_StrictInput):
    """Swap recipe, reschedule, change servings, or toggle cooked state."""

    recipe_id: UUID | None = None
    planned_date: date | None = None
    meal_type: MealPlanMealType | None = None
    servings: int | None = Field(default=None, ge=1, le=20)
    is_cooked: bool | None = None


class MealPlanShoppingItemPriceUpdate(_StrictInput):
    """User-entered real-market pack count and pack price (pure Decimal math)."""

    packs_to_buy: int = Field(ge=0, le=999)
    unit_pack_price_egp: Decimal = Field(
        ge=Decimal("0"), max_digits=12, decimal_places=2
    )
    pack_size_value: Decimal | None = Field(
        default=None, gt=Decimal("0"), max_digits=10, decimal_places=3
    )
    save_to_household_prices: bool = True


class MealPlanItemOut(_ReadModel):
    id: UUID | None = None
    recipe_id: UUID
    slug: str
    title_ar: str
    title_en: str
    image_url: str | None = None
    cuisine: str | None = None
    planned_date: date
    meal_type: MealPlanMealType
    servings: int
    is_cooked: bool = False
    source_url: str
    matched_pantry_slugs: list[str] = Field(default_factory=list)
    near_expiry_matched_slugs: list[str] = Field(default_factory=list)
    missing_ingredient_slugs: list[str] = Field(default_factory=list)
    pantry_coverage_ratio: Decimal = Decimal("0.0000")
    has_unverified_units: bool = False
    explanation_ar: str | None = None


class MealPlanShoppingItemOut(_ReadModel):
    id: UUID | None = None
    ingredient_id: UUID
    slug: str
    name_ar: str
    name_en: str
    required_canonical_qty: Decimal
    available_home_qty: Decimal
    missing_canonical_qty: Decimal
    canonical_unit: CanonicalUnit
    pricing_status: PricingStatus
    selected_product_id: UUID | None = None
    selected_product_name_ar: str | None = None
    selected_product_name_en: str | None = None
    selected_store_offer_id: UUID | None = None
    store_id: UUID | None = None
    pack_size_value: Decimal | None = None
    packs_to_buy: int = 0
    unit_pack_price_egp: Decimal = Decimal("0.00")
    line_pack_cost_egp: Decimal = Decimal("0.00")
    line_consumption_cost_egp: Decimal = Decimal("0.00")
    is_checked: bool = False


class UseItFirstItemOut(_ReadModel):
    ingredient_slug: str
    name_ar: str
    name_en: str
    days_until_expiry: int | None = None
    recipes_using_count: int = 0


class MealPlanGenerateOut(_ReadModel):
    plan_id: UUID | None = None
    shopping_list_id: UUID | None = None
    title: str
    start_date: date
    end_date: date
    days: int
    meals_per_day: int
    servings: int
    budget_egp: Decimal | None = None
    estimated_pack_cost_egp: Decimal = Decimal("0.00")
    estimated_consumption_cost_egp: Decimal = Decimal("0.00")
    budget_exceeded: bool = False
    budget_gap_egp: Decimal = Decimal("0.00")
    generation_mode: str
    model_used: str | None = None
    summary_ar: str
    summary_en: str
    items: list[MealPlanItemOut] = Field(default_factory=list)
    shopping_items: list[MealPlanShoppingItemOut] = Field(default_factory=list)
    use_it_first_items: list[UseItFirstItemOut] = Field(default_factory=list)
    unverified_ingredients: list[str] = Field(default_factory=list)
    unpriced_ingredients: list[str] = Field(default_factory=list)
    safety_notices_ar: list[str] = Field(default_factory=list)
    excluded_counts_by_state: dict[str, int] = Field(default_factory=dict)
    active_allergens: list[AllergenCode] = Field(default_factory=list)


class SavedMealPlanSummaryOut(_ReadModel):
    id: UUID
    title: str
    start_date: date
    end_date: date
    household_size: int
    budget_egp: Decimal | None = None
    estimated_pack_cost_egp: Decimal
    estimated_consumption_cost_egp: Decimal
    status: str
    created_at: datetime
    items: list[MealPlanItemOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Context 3 — Store Operations (/picker), Staff RBAC & Commercial BI (/admin)
# ---------------------------------------------------------------------------
StaffRoleTemplate = Literal[
    "store_admin",
    "dispatch_manager",
    "picker_packer",
    "delivery_driver",
    "catalog_pricing_manager",
    "cashier",
]
StaffPermissionKey = Literal[
    "can_view_costs",
    "can_edit_prices",
    "can_manage_staff",
    "can_cancel_orders",
    "can_settle_cash",
    "can_operate_pos",
]
WasteReason = Literal[
    "expired",
    "damaged_shelf",
    "returned_perishable",
    "lost",
    "theft",
]
RefundAdjustmentType = Literal[
    "partial_refund",
    "full_cancel",
    "return_to_stock",
    "return_to_waste",
    "price_adjustment",
]
MarginStatus = Literal["loss", "low_margin", "healthy"]


class StaffPermissionsOut(BaseModel):
    can_view_costs: bool = False
    can_edit_prices: bool = False
    can_manage_staff: bool = False
    can_cancel_orders: bool = False
    can_settle_cash: bool = False
    can_operate_pos: bool = False


class StaffMembershipOut(_ReadModel):
    id: UUID
    store_id: UUID
    store_name_ar: str | None = None
    store_name_en: str | None = None
    user_id: UUID
    full_name: str = ""
    role_template: StaffRoleTemplate
    permissions_override: dict[str, bool] = Field(default_factory=dict)
    effective_permissions: StaffPermissionsOut
    is_active: bool
    created_at: datetime
    updated_at: datetime


class StoreBootstrapStatusOut(BaseModel):
    store_id: UUID
    has_active_admin: bool


class StaffMemberCreate(_StrictInput):
    email: str | None = Field(default=None, min_length=3, max_length=255)
    user_id: UUID | None = None
    role_template: StaffRoleTemplate
    permissions_override: dict[str, bool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_email_or_user_id(self) -> "StaffMemberCreate":
        if bool(self.email and self.email.strip()) == (self.user_id is not None):
            raise ValueError("Provide either email or user_id, not both or neither")
        return self


class StaffMemberUpdate(_StrictInput):
    role_template: StaffRoleTemplate | None = None
    permissions_override: dict[str, bool] | None = None
    is_active: bool | None = None


class PickerBatchOut(_ReadModel):
    id: UUID
    lot_code: str | None = None
    on_hand_qty: int
    expires_at: date | None = None
    verification_status: str
    derived_expiry_status: DerivedExpiryStatus
    days_until_expiry: int | None = None


class PickerOrderItemOut(_ReadModel):
    id: UUID
    store_offer_id: UUID
    product_id: UUID
    name_ar: str
    name_en: str | None = None
    barcode: str | None = None
    image_url: str | None = None
    qty: int
    picked_qty: int
    unit_price_egp: Decimal
    item_discount_egp: Decimal
    substitution_status: str
    substituted_from_product_id: UUID | None = None
    proposed_substitute_offer_id: UUID | None = None
    proposed_substitute_price_egp: Decimal | None = None
    substitution_price_diff_egp: Decimal | None = None
    substitution_reason: str | None = None
    available_batches: list[PickerBatchOut] = Field(default_factory=list)


class PickerOrderOut(_ReadModel):
    id: UUID
    order_number: str
    store_id: UUID
    household_id: UUID
    status: OrderStatus
    payment_method: PaymentMethod
    gross_sales_egp: Decimal
    order_discount_egp: Decimal
    customer_delivery_fee_egp: Decimal
    payable_total_egp: Decimal
    district: str | None = None
    street: str | None = None
    phone: str | None = None
    confirmed_at: datetime | None = None
    picking_started_at: datetime | None = None
    packed_at: datetime | None = None
    dispatched_at: datetime | None = None
    arrived_at_door_at: datetime | None = None
    delivered_at: datetime | None = None
    delivery_failed_at: datetime | None = None
    delivery_failure_reason: str | None = None
    driver_name: str | None = None
    driver_phone: str | None = None
    created_at: datetime
    items: list[PickerOrderItemOut] = Field(default_factory=list)


class OrderDispatchRequest(_StrictInput):
    driver_name: str | None = Field(default=None, max_length=120)
    driver_phone: str | None = Field(default=None, max_length=32)


class PickerAllocateRequest(_StrictInput):
    scanned_barcode: str = Field(default="", max_length=64)
    qty_to_pick: int | None = Field(default=None, ge=1, le=500)


class SafeSubstituteCandidateOut(_ReadModel):
    store_offer_id: UUID
    product_id: UUID
    name_ar: str
    name_en: str | None = None
    barcode: str | None = None
    image_url: str | None = None
    sell_price_egp: Decimal
    price_diff_egp: Decimal
    sellable_qty: int
    allergen_state: AllergenSafetyState


class SubstitutionProposeRequest(_StrictInput):
    substitute_offer_id: UUID
    reason: str = Field(default="المنتج الأصلي غير متوفر حاليًا", min_length=2, max_length=240)


class SubstitutionDecisionRequest(_StrictInput):
    decision: Literal["approve", "reject"]


class PrepaidConfirmRequest(_StrictInput):
    external_reference: str | None = Field(default=None, max_length=120)


class WasteLogCreate(_StrictInput):
    store_offer_id: UUID
    batch_id: UUID | None = None
    qty: int = Field(gt=0, le=10000)
    reason: WasteReason
    notes: str | None = Field(default=None, max_length=400)


class WasteLogOut(_ReadModel):
    id: UUID
    store_id: UUID
    store_offer_id: UUID
    product_name_ar: str | None = None
    product_name_en: str | None = None
    batch_id: UUID | None = None
    order_id: UUID | None = None
    qty: int
    unit_cost_egp: Decimal
    total_cost_egp: Decimal
    reason: WasteReason
    notes: str | None = None
    logged_by: UUID
    logged_at: datetime


class ReconciliationReportOut(BaseModel):
    expired_reservations_released: int = 0
    released_qty_total: int = 0
    offer_drift_count: int = 0
    drifted_offers: list[dict[str, Any]] = Field(default_factory=list)


class DailyProfitRowOut(_ReadModel):
    day_date: date
    store_id: UUID
    recognized_orders_count: int
    gross_sales_egp: Decimal
    discounts_egp: Decimal
    refunds_egp: Decimal
    net_sales_egp: Decimal
    cogs_egp: Decimal
    gross_profit_egp: Decimal
    shrinkage_egp: Decimal
    contribution_profit_egp: Decimal
    prorated_overhead_egp: Decimal
    operating_profit_egp: Decimal


class ForecastTierOut(BaseModel):
    horizon_days: int
    low_net_sales_egp: Decimal
    base_net_sales_egp: Decimal
    high_net_sales_egp: Decimal
    low_gross_profit_egp: Decimal
    base_gross_profit_egp: Decimal
    high_gross_profit_egp: Decimal


class AdminProfitDashboardOut(BaseModel):
    store_id: UUID
    days: int
    recognized_orders_count: int
    gross_sales_egp: Decimal
    discounts_egp: Decimal
    refunds_egp: Decimal
    net_sales_egp: Decimal
    cogs_egp: Decimal
    gross_profit_egp: Decimal
    shrinkage_egp: Decimal
    contribution_profit_egp: Decimal
    prorated_overhead_egp: Decimal
    operating_profit_egp: Decimal
    daily_rows: list[DailyProfitRowOut] = Field(default_factory=list)
    forecast_7d: ForecastTierOut
    forecast_30d: ForecastTierOut


class WhatIfSimulationRequest(_StrictInput):
    days: int = Field(default=30, ge=7, le=90)
    price_change_pct: Decimal = Field(default=Decimal("0"), ge=Decimal("-50"), le=Decimal("100"))
    cost_change_pct: Decimal = Field(default=Decimal("0"), ge=Decimal("-50"), le=Decimal("100"))
    markdown_recovery_pct: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), le=Decimal("100"))


class WhatIfSimulationOut(BaseModel):
    base_net_sales_egp: Decimal
    base_cogs_egp: Decimal
    base_shrinkage_egp: Decimal
    base_contribution_profit_egp: Decimal
    projected_net_sales_egp: Decimal
    projected_cogs_egp: Decimal
    projected_shrinkage_egp: Decimal
    projected_contribution_profit_egp: Decimal
    profit_delta_egp: Decimal


class SkuMarginHealthOut(_ReadModel):
    store_offer_id: UUID
    store_id: UUID
    product_id: UUID
    name_ar: str
    name_en: str | None = None
    brand: str | None = None
    category: str | None = None
    barcode: str | None = None
    pack_size_value: Decimal | None = None
    pack_size_unit: CanonicalUnit | None = None
    is_perishable: bool = False
    image_url: str | None = None
    primary_ingredient_id: UUID | None = None
    primary_ingredient_name_ar: str | None = None
    price_egp: Decimal
    cost_price_egp: Decimal
    markdown_pct: Decimal
    min_margin_pct: Decimal | None = None
    on_hand_qty: int
    reserved_qty: int
    sellable_qty: int
    gross_margin_pct: Decimal | None = None
    margin_status: MarginStatus
    is_active: bool
    last_updated: datetime


class StoreProductCreate(_StrictInput):
    name_ar: str = Field(min_length=1, max_length=200)
    name_en: str | None = Field(default=None, max_length=200)
    brand: str | None = Field(default=None, max_length=120)
    category: str | None = Field(default=None, max_length=120)
    barcode: str | None = Field(default=None, max_length=64)
    pack_size_value: Decimal = Field(default=Decimal("1"), gt=Decimal("0"), max_digits=12, decimal_places=3)
    pack_size_unit: CanonicalUnit = "pcs"
    is_perishable: bool = False
    image_url: str | None = Field(default=None, max_length=600)
    primary_ingredient_id: UUID | None = None
    price_egp: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=2)
    cost_price_egp: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=2)
    markdown_pct: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100"), max_digits=5, decimal_places=2)
    min_margin_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=5, decimal_places=2)
    initial_qty: int = Field(default=0, ge=0, le=50000)
    initial_expires_at: date | None = None
    initial_lot_code: str | None = Field(default=None, max_length=80)
    is_active: bool = True


class StoreOfferCatalogUpdate(_StrictInput):
    name_ar: str | None = Field(default=None, min_length=1, max_length=200)
    name_en: str | None = Field(default=None, max_length=200)
    brand: str | None = Field(default=None, max_length=120)
    category: str | None = Field(default=None, max_length=120)
    barcode: str | None = Field(default=None, max_length=64)
    pack_size_value: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=12, decimal_places=3)
    pack_size_unit: CanonicalUnit | None = None
    is_perishable: bool | None = None
    image_url: str | None = Field(default=None, max_length=600)
    primary_ingredient_id: UUID | None = None
    price_egp: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=12, decimal_places=2)
    cost_price_egp: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=12, decimal_places=2)
    markdown_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=5, decimal_places=2)
    min_margin_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=5, decimal_places=2)
    on_hand_qty: int | None = Field(default=None, ge=0, le=50000)
    is_active: bool | None = None


BannerTheme = Literal["brand", "emerald", "navy", "sunset"]
BannerCtaTarget = Literal["store", "recipes", "meal_plan", "category"]


class StoreBannerCreate(_StrictInput):
    title_ar: str = Field(min_length=1, max_length=140)
    title_en: str | None = Field(default=None, max_length=140)
    subtitle_ar: str | None = Field(default=None, max_length=240)
    subtitle_en: str | None = Field(default=None, max_length=240)
    badge_text_ar: str | None = Field(default=None, max_length=40)
    badge_text_en: str | None = Field(default=None, max_length=40)
    image_url: str | None = Field(default=None, max_length=600)
    gradient_theme: BannerTheme = "brand"
    cta_target: BannerCtaTarget = "store"
    cta_value: str | None = Field(default=None, max_length=120)
    sort_order: int = Field(default=0, ge=-100, le=1000)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    is_active: bool = True


class StoreBannerUpdate(_StrictInput):
    title_ar: str | None = Field(default=None, min_length=1, max_length=140)
    title_en: str | None = Field(default=None, max_length=140)
    subtitle_ar: str | None = Field(default=None, max_length=240)
    subtitle_en: str | None = Field(default=None, max_length=240)
    badge_text_ar: str | None = Field(default=None, max_length=40)
    badge_text_en: str | None = Field(default=None, max_length=40)
    image_url: str | None = Field(default=None, max_length=600)
    gradient_theme: BannerTheme | None = None
    cta_target: BannerCtaTarget | None = None
    cta_value: str | None = Field(default=None, max_length=120)
    sort_order: int | None = Field(default=None, ge=-100, le=1000)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    is_active: bool | None = None


class StoreBannerOut(_ReadModel):
    id: UUID
    store_id: UUID
    title_ar: str
    title_en: str | None = None
    subtitle_ar: str | None = None
    subtitle_en: str | None = None
    badge_text_ar: str | None = None
    badge_text_en: str | None = None
    image_url: str | None = None
    gradient_theme: BannerTheme
    cta_target: BannerCtaTarget
    cta_value: str | None = None
    sort_order: int = 0
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    is_active: bool = True
    created_at: datetime
    updated_at: datetime


class StoreOfferAdminUpdate(_StrictInput):
    price_egp: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=12, decimal_places=2)
    cost_price_egp: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=12, decimal_places=2)
    markdown_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=5, decimal_places=2)
    min_margin_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=5, decimal_places=2)
    is_active: bool | None = None


class StoreBatchReceiveCreate(_StrictInput):
    store_offer_id: UUID
    lot_code: str | None = Field(default=None, max_length=80)
    qty: int = Field(gt=0, le=50000)
    expires_at: date
    unit_cost_egp: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=2)


class NearExpiryBatchOut(_ReadModel):
    batch_id: UUID
    store_offer_id: UUID
    product_id: UUID
    name_ar: str
    name_en: str | None = None
    lot_code: str | None = None
    on_hand_qty: int
    expires_at: date
    days_until_expiry: int
    unit_cost_egp: Decimal
    at_risk_cost_egp: Decimal
    current_price_egp: Decimal
    markdown_pct: Decimal


class RefundAdjustmentCreate(_StrictInput):
    order_id: UUID
    order_item_id: UUID | None = None
    adjustment_type: RefundAdjustmentType
    qty: int = Field(default=0, ge=0, le=1000)
    sales_adjustment_egp: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), max_digits=12, decimal_places=2)
    is_perishable: bool = False
    inspection_passed: bool = False
    reason: str = Field(min_length=2, max_length=300)


class RefundAdjustmentOut(_ReadModel):
    id: UUID
    store_id: UUID
    order_id: UUID
    order_number: str | None = None
    order_item_id: UUID | None = None
    adjustment_type: RefundAdjustmentType
    qty: int
    sales_adjustment_egp: Decimal
    cogs_reversal_egp: Decimal
    is_perishable: bool
    inspection_passed: bool
    waste_log_id: UUID | None = None
    reason: str
    actor_id: UUID
    created_at: datetime


class StoreSettingsOut(_ReadModel):
    store_id: UUID
    min_margin_pct: Decimal
    customer_delivery_fee_egp: Decimal
    free_delivery_threshold_egp: Decimal | None = None
    min_order_egp: Decimal = Decimal("0.00")
    store_is_open: bool = True
    monthly_fixed_overhead_egp: Decimal
    sla_pick_minutes: int
    sla_delivery_minutes: int = 30
    default_driver_trip_cost_egp: Decimal = Decimal("15.00")
    reservation_ttl_minutes: int
    near_expiry_days: int
    feature_flags: StoreFeatureFlags = Field(default_factory=StoreFeatureFlags)
    client_app_version: int = 1
    maintenance_mode: bool = False
    maintenance_message_ar: str | None = None
    maintenance_message_en: str | None = None
    last_system_restart_at: datetime | None = None
    updated_at: datetime


class StoreSettingsUpdate(_StrictInput):
    min_margin_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=5, decimal_places=2)
    customer_delivery_fee_egp: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=12, decimal_places=2)
    free_delivery_threshold_egp: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=12, decimal_places=2)
    min_order_egp: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=12, decimal_places=2)
    store_is_open: bool | None = None
    monthly_fixed_overhead_egp: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=12, decimal_places=2)
    sla_pick_minutes: int | None = Field(default=None, gt=0, le=240)
    sla_delivery_minutes: int | None = Field(default=None, ge=5, le=240)
    default_driver_trip_cost_egp: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=12, decimal_places=2)
    reservation_ttl_minutes: int | None = Field(default=None, gt=0, le=120)
    near_expiry_days: int | None = Field(default=None, ge=0, le=365)
    feature_flags: dict[str, bool] | None = None
    maintenance_mode: bool | None = None
    maintenance_message_ar: str | None = Field(default=None, max_length=400)
    maintenance_message_en: str | None = Field(default=None, max_length=400)


class AuditLogOut(_ReadModel):
    id: UUID
    store_id: UUID | None = None
    actor_id: UUID | None = None
    actor_role: str | None = None
    action: str
    entity_type: str
    entity_id: UUID | None = None
    before_json: dict[str, Any] | None = None
    after_json: dict[str, Any] | None = None
    created_at: datetime


class TransactionLogOut(_ReadModel):
    id: UUID
    user_id: UUID | None = None
    user_name: str | None = None
    household_id: UUID | None = None
    store_id: UUID | None = None
    order_id: UUID | None = None
    event_type: str
    details_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


ErrorSeverity = Literal["warning", "error", "critical"]
ErrorSource = Literal["backend", "frontend"]


class ClientErrorCreate(_StrictInput):
    store_id: UUID | None = None
    endpoint_or_path: str = Field(min_length=1, max_length=300)
    message: str = Field(min_length=1, max_length=800)
    severity: ErrorSeverity = "error"
    http_status: int | None = Field(default=None, ge=100, le=599)
    error_code: str | None = Field(default=None, max_length=80)
    stack_excerpt: str | None = Field(default=None, max_length=1200)


class AppErrorLogOut(_ReadModel):
    id: UUID
    source: ErrorSource
    severity: ErrorSeverity
    store_id: UUID | None = None
    user_id: UUID | None = None
    endpoint_or_path: str
    http_status: int | None = None
    error_code: str | None = None
    message: str
    stack_excerpt: str | None = None
    user_agent: str | None = None
    request_id: str | None = None
    is_resolved: bool
    resolved_by: UUID | None = None
    resolved_at: datetime | None = None
    created_at: datetime


FeedbackCategory = Literal["bug", "feature_request", "missing_product", "order_issue", "general"]
FeedbackStatus = Literal["new", "in_review", "resolved", "dismissed"]


class CustomerFeedbackCreate(_StrictInput):
    store_id: UUID | None = None
    household_id: UUID | None = None
    category: FeedbackCategory = "general"
    rating: int | None = Field(default=None, ge=1, le=5)
    message: str = Field(min_length=3, max_length=1500)
    page_path: str | None = Field(default=None, max_length=200)
    contact_info: str | None = Field(default=None, max_length=120)


class CustomerFeedbackOut(_ReadModel):
    id: UUID
    store_id: UUID | None = None
    user_id: UUID | None = None
    user_name: str | None = None
    household_id: UUID | None = None
    category: FeedbackCategory
    rating: int | None = None
    message: str
    page_path: str | None = None
    contact_info: str | None = None
    status: FeedbackStatus
    admin_note: str | None = None
    admin_reply: str | None = None
    replied_at: datetime | None = None
    handled_by: UUID | None = None
    created_at: datetime
    updated_at: datetime


class CustomerFeedbackAdminUpdate(_StrictInput):
    status: FeedbackStatus | None = None
    admin_note: str | None = Field(default=None, max_length=600)
    admin_reply: str | None = Field(default=None, max_length=800)
    send_notification: bool = False


# ---------------------------------------------------------------------------
# Payroll, Operating Expenses, Supplier Purchases & Bulk Import (0003l)
# ---------------------------------------------------------------------------
ExpenseCategory = Literal[
    "payroll", "rent", "utilities", "packaging",
    "marketing", "maintenance", "delivery", "other",
]
ExpensePaymentMethod = Literal["cash", "bank_transfer", "instapay", "petty_cash"]
PurchasePaymentStatus = Literal["paid", "partial", "credit"]


class StoreExpenseCreate(_StrictInput):
    category: ExpenseCategory
    title: str = Field(min_length=2, max_length=180)
    payee_name: str | None = Field(default=None, max_length=120)
    amount_egp: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=2)
    expense_date: date | None = None
    payment_method: ExpensePaymentMethod = "cash"
    notes: str | None = Field(default=None, max_length=400)


class StoreExpenseOut(_ReadModel):
    id: UUID
    store_id: UUID
    category: ExpenseCategory
    title: str
    payee_name: str | None = None
    amount_egp: Decimal
    expense_date: date
    payment_method: ExpensePaymentMethod
    notes: str | None = None
    created_by: UUID | None = None
    created_at: datetime


class SupplierPurchaseCreate(_StrictInput):
    store_offer_id: UUID | None = None
    product_name_snapshot: str = Field(min_length=1, max_length=200)
    supplier_name: str = Field(min_length=1, max_length=160)
    invoice_number: str | None = Field(default=None, max_length=80)
    qty: int = Field(gt=0, le=50000)
    unit_cost_egp: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=2)
    purchase_date: date | None = None
    expires_at: date | None = None
    payment_status: PurchasePaymentStatus = "paid"
    paid_amount_egp: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=12, decimal_places=2)
    notes: str | None = Field(default=None, max_length=400)


class SupplierPurchasePaymentUpdate(_StrictInput):
    payment_status: PurchasePaymentStatus
    paid_amount_egp: Decimal = Field(ge=Decimal("0"), max_digits=12, decimal_places=2)


class SupplierPurchaseOut(_ReadModel):
    id: UUID
    store_id: UUID
    store_offer_id: UUID | None = None
    product_name_snapshot: str
    supplier_name: str
    invoice_number: str | None = None
    qty: int
    unit_cost_egp: Decimal
    total_cost_egp: Decimal
    purchase_date: date
    expires_at: date | None = None
    payment_status: PurchasePaymentStatus
    paid_amount_egp: Decimal
    batch_id: UUID | None = None
    notes: str | None = None
    created_by: UUID | None = None
    created_at: datetime


class StoreFinanceSummaryOut(BaseModel):
    store_id: UUID
    days: int
    total_payroll_egp: Decimal
    total_other_expenses_egp: Decimal
    total_expenses_egp: Decimal
    total_purchases_egp: Decimal
    purchases_cash_paid_egp: Decimal
    purchases_credit_due_egp: Decimal


class BulkImportRequest(_StrictInput):
    filename: str = Field(min_length=3, max_length=180)
    content_base64: str = Field(min_length=4, max_length=6_000_000)
    dry_run: bool = True


class BulkImportRowPreview(BaseModel):
    row_number: int
    action: Literal["create", "update", "error"]
    name_ar: str = ""
    barcode: str | None = None
    price_egp: str | None = None
    cost_price_egp: str | None = None
    initial_qty: int = 0
    image_url: str | None = None
    error: str | None = None


class BulkImportResultOut(BaseModel):
    dry_run: bool
    total_rows: int
    valid_rows: int
    new_count: int
    update_count: int
    error_count: int
    applied_created: int = 0
    applied_updated: int = 0
    rows: list[BulkImportRowPreview] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# CRM, Notifications, Targeted & Automated Offers + Order Cancel (0003n)
# ---------------------------------------------------------------------------
class NotificationOut(_ReadModel):
    id: UUID
    user_id: UUID
    household_id: UUID | None = None
    store_id: UUID | None = None
    order_id: UUID | None = None
    notification_type: str
    title: str
    body: str
    payload_json: dict[str, Any] = Field(default_factory=dict)
    read_at: datetime | None = None
    created_at: datetime


class AdminNotificationSendRequest(_StrictInput):
    target_user_id: UUID | None = None
    customer_segment: CustomerSegment | None = None
    title: str = Field(min_length=2, max_length=120)
    body: str = Field(min_length=2, max_length=600)
    notification_type: str = Field(default="admin_message", max_length=60)


class CustomerCrmSummaryOut(_ReadModel):
    user_id: UUID
    full_name: str = ""
    phone: str | None = None
    customer_segment: CustomerSegment = "new"
    computed_segment: CustomerSegment = "new"
    orders_count: int = 0
    delivered_count: int = 0
    total_spent_egp: Decimal = Decimal("0.00")
    last_order_at: datetime | None = None


DiscountType = Literal["percent", "fixed"]
AutomationTrigger = Literal["first_order_delivered", "nth_order_delivered", "winback_inactive"]


class StoreOfferPromoCreate(_StrictInput):
    target_user_id: UUID | None = None
    customer_segment: CustomerSegment | None = None
    store_offer_id: UUID | None = None
    title_ar: str = Field(min_length=2, max_length=140)
    title_en: str | None = Field(default=None, max_length=140)
    discount_type: DiscountType
    discount_value: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=2)
    min_order_egp: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), max_digits=12, decimal_places=2)
    max_uses_per_user: int = Field(default=1, ge=1, le=100)
    valid_days: int = Field(default=14, ge=1, le=365)
    is_active: bool = True
    notify_customers: bool = True


class StoreOfferPromoUpdate(_StrictInput):
    title_ar: str | None = Field(default=None, min_length=2, max_length=140)
    is_active: bool | None = None
    valid_until: datetime | None = None


class StoreOfferPromoOut(_ReadModel):
    id: UUID
    store_id: UUID
    target_user_id: UUID | None = None
    target_user_name: str | None = None
    customer_segment: CustomerSegment | None = None
    store_offer_id: UUID | None = None
    product_name_ar: str | None = None
    title_ar: str | None = None
    title_en: str | None = None
    discount_type: DiscountType
    discount_value: Decimal
    min_order_egp: Decimal
    max_uses_per_user: int = 1
    valid_from: datetime
    valid_until: datetime
    is_active: bool
    automation_rule_id: UUID | None = None
    created_at: datetime


class OfferAutomationCreate(_StrictInput):
    name_ar: str = Field(min_length=2, max_length=140)
    trigger_type: AutomationTrigger
    trigger_threshold: int = Field(default=1, ge=1, le=500)
    store_offer_id: UUID | None = None
    discount_type: DiscountType
    discount_value: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=2)
    min_order_egp: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), max_digits=12, decimal_places=2)
    valid_days: int = Field(default=7, ge=1, le=180)
    notif_title_ar: str = Field(min_length=2, max_length=120)
    notif_body_ar: str = Field(min_length=2, max_length=400)
    is_active: bool = True


class OfferAutomationUpdate(_StrictInput):
    name_ar: str | None = Field(default=None, min_length=2, max_length=140)
    is_active: bool | None = None
    discount_value: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=12, decimal_places=2)
    notif_title_ar: str | None = Field(default=None, min_length=2, max_length=120)
    notif_body_ar: str | None = Field(default=None, min_length=2, max_length=400)


class OfferAutomationOut(_ReadModel):
    id: UUID
    store_id: UUID
    name_ar: str
    trigger_type: AutomationTrigger
    trigger_threshold: int
    store_offer_id: UUID | None = None
    product_name_ar: str | None = None
    discount_type: DiscountType
    discount_value: Decimal
    min_order_egp: Decimal
    valid_days: int
    notif_title_ar: str
    notif_body_ar: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class OrderCancelRequest(_StrictInput):
    reason: str | None = Field(default=None, max_length=300)


# ---------------------------------------------------------------------------
# MVP 1D — Dispatch Tower (/dispatch), Driver PWA (/driver), GPS, OTP & COD
# ---------------------------------------------------------------------------
AssignmentStatus = Literal[
    "assigned", "en_route", "arrived_at_door", "delivered", "delivery_failed", "reassigned"
]
PodMethod = Literal["otp", "photo_doorstep", "photo_doorman"]
CodStatus = Literal["pending_collection", "collected_by_driver", "settled", "shortage_open"]
SlaState = Literal["on_track", "warning", "breached", "completed"]


class DispatchDriverOut(_ReadModel):
    user_id: UUID
    full_name: str = ""
    phone: str | None = None
    role_template: StaffRoleTemplate
    active_assignments_count: int = 0
    open_cod_egp: Decimal = Decimal("0.00")
    last_lat: Decimal | None = None
    last_lng: Decimal | None = None
    last_ping_at: datetime | None = None


class OrderSlaOut(BaseModel):
    apt_minutes: int | None = None
    adt_minutes: int | None = None
    sla_pick_minutes: int = 10
    sla_delivery_minutes: int = 30
    pick_breached: bool = False
    delivery_breached: bool = False
    sla_state: SlaState = "on_track"


class DispatchBoardOrderOut(_ReadModel):
    id: UUID
    order_number: str
    store_id: UUID
    status: OrderStatus
    payment_method: PaymentMethod
    payable_total_egp: Decimal
    district: str | None = None
    street: str | None = None
    building: str | None = None
    phone: str | None = None
    customer_lat: Decimal | None = None
    customer_lng: Decimal | None = None
    packed_at: datetime | None = None
    dispatched_at: datetime | None = None
    arrived_at_door_at: datetime | None = None
    delivered_at: datetime | None = None
    delivery_failed_at: datetime | None = None
    delivery_failure_reason: str | None = None
    driver_id: UUID | None = None
    driver_name: str | None = None
    driver_phone: str | None = None
    assignment_id: UUID | None = None
    assignment_status: AssignmentStatus | None = None
    last_driver_lat: Decimal | None = None
    last_driver_lng: Decimal | None = None
    last_driver_ping_at: datetime | None = None
    sla: OrderSlaOut
    created_at: datetime


class DispatchBoardOut(BaseModel):
    store_id: UUID
    store_name_ar: str
    store_lat: Decimal
    store_lng: Decimal
    sla_pick_minutes: int
    sla_delivery_minutes: int
    open_cod_total_egp: Decimal = Decimal("0.00")
    sla_breach_count: int = 0
    drivers: list[DispatchDriverOut] = Field(default_factory=list)
    orders: list[DispatchBoardOrderOut] = Field(default_factory=list)


class AssignDriverRequest(_StrictInput):
    driver_id: UUID
    dispatch_now: bool = True
    notes: str | None = Field(default=None, max_length=300)


class DriverAssignmentOut(_ReadModel):
    id: UUID
    store_id: UUID
    order_id: UUID
    order_number: str
    order_status: OrderStatus
    payment_method: PaymentMethod
    payable_total_egp: Decimal
    status: AssignmentStatus
    assigned_at: datetime
    en_route_at: datetime | None = None
    arrived_at_door_at: datetime | None = None
    completed_at: datetime | None = None
    otp_expires_at: datetime | None = None
    otp_attempts: int = 0
    pod_method: PodMethod | None = None
    failure_reason: str | None = None
    district: str | None = None
    street: str | None = None
    building: str | None = None
    floor: str | None = None
    apartment: str | None = None
    landmark: str | None = None
    phone: str | None = None
    customer_lat: Decimal | None = None
    customer_lng: Decimal | None = None
    google_maps_url: str
    items_count: int = 0


class DriverPingCreate(_StrictInput):
    lat: Decimal = Field(ge=Decimal("-90"), le=Decimal("90"))
    lng: Decimal = Field(ge=Decimal("-180"), le=Decimal("180"))
    accuracy_m: Decimal | None = Field(default=None, ge=Decimal("0"))
    heading_deg: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("360"))
    speed_mps: Decimal | None = Field(default=None, ge=Decimal("0"))


class DriverPingOut(_ReadModel):
    id: UUID
    order_id: UUID
    assignment_id: UUID
    lat: Decimal
    lng: Decimal
    recorded_at: datetime
    expires_at: datetime


class CompleteDeliveryRequest(_StrictInput):
    pod_method: PodMethod = "otp"
    otp_code: str | None = Field(default=None, min_length=4, max_length=4)
    pod_photo_url: str | None = Field(default=None, max_length=600)
    collected_cod_egp: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=12, decimal_places=2)
    notes: str | None = Field(default=None, max_length=300)


class FailDeliveryRequest(_StrictInput):
    reason: Literal[
        "customer_unreachable",
        "wrong_address",
        "customer_refused",
        "cash_unavailable",
        "damaged_in_transit",
        "other",
    ]
    notes: str | None = Field(default=None, max_length=300)


class CodCustodyOut(_ReadModel):
    id: UUID
    store_id: UUID
    order_id: UUID
    order_number: str
    assignment_id: UUID | None = None
    driver_id: UUID
    driver_name: str = ""
    expected_cod_egp: Decimal
    collected_cod_egp: Decimal
    settled_egp: Decimal
    shortage_egp: Decimal
    status: CodStatus
    collected_at: datetime | None = None
    settled_at: datetime | None = None
    notes: str | None = None
    created_at: datetime


class SettleCodRequest(_StrictInput):
    settled_egp: Decimal = Field(ge=Decimal("0"), max_digits=12, decimal_places=2)
    notes: str | None = Field(default=None, max_length=300)


class CustomerTrackingOut(_ReadModel):
    order_id: UUID
    order_number: str
    order_status: OrderStatus
    assignment_status: AssignmentStatus | None = None
    driver_name: str | None = None
    driver_phone: str | None = None
    store_lat: Decimal | None = None
    store_lng: Decimal | None = None
    customer_lat: Decimal | None = None
    customer_lng: Decimal | None = None
    live_tracking_active: bool = False
    driver_lat: Decimal | None = None
    driver_lng: Decimal | None = None
    driver_ping_at: datetime | None = None
    arrived_at_door_at: datetime | None = None
    delivered_at: datetime | None = None
    delivery_failed_at: datetime | None = None
    delivery_failure_reason: str | None = None
    otp_expires_at: datetime | None = None
    otp_attempts: int = 0
    realtime_channel: str | None = None


class CustomerOtpRefreshOut(BaseModel):
    order_id: UUID
    otp_code: str
    expires_at: datetime
    attempts_remaining: int


# ---------------------------------------------------------------------------
# Context 3 — Omnichannel Store POS (/pos) & Admin System Recovery
# ---------------------------------------------------------------------------
PosPaymentMethod = Literal["cash", "card", "instapay", "wallet", "split"]
PosRefundMethod = Literal["cash", "card", "instapay", "wallet"]
PosCashMovementType = Literal["paid_in", "paid_out"]
PosReturnDisposition = Literal["return_to_stock", "return_to_waste"]
SystemRestartAction = Literal["soft_recovery", "force_client_reload", "hard_redeploy"]


class PosShiftOpenRequest(_StrictInput):
    opening_float_egp: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0.00"), max_digits=12, decimal_places=2
    )
    notes: str | None = Field(default=None, max_length=400)


class PosShiftCloseRequest(_StrictInput):
    counted_cash_egp: Decimal = Field(ge=Decimal("0.00"), max_digits=12, decimal_places=2)
    notes: str | None = Field(default=None, max_length=400)


class PosCashMovementCreate(_StrictInput):
    movement_type: PosCashMovementType
    amount_egp: Decimal = Field(gt=Decimal("0.00"), max_digits=12, decimal_places=2)
    reason: str = Field(min_length=2, max_length=240)


class PosCashMovementOut(_ReadModel):
    id: UUID
    shift_id: UUID
    store_id: UUID
    movement_type: PosCashMovementType
    amount_egp: Decimal
    reason: str
    actor_id: UUID
    created_at: datetime


class PosShiftOut(_ReadModel):
    id: UUID
    store_id: UUID
    cashier_id: UUID
    cashier_name: str = ""
    status: Literal["open", "closed"]
    opening_float_egp: Decimal
    expected_cash_egp: Decimal | None = None
    counted_cash_egp: Decimal | None = None
    variance_egp: Decimal | None = None
    cash_sales_egp: Decimal = Decimal("0.00")
    card_sales_egp: Decimal = Decimal("0.00")
    instapay_sales_egp: Decimal = Decimal("0.00")
    cash_refunds_egp: Decimal = Decimal("0.00")
    paid_in_egp: Decimal = Decimal("0.00")
    paid_out_egp: Decimal = Decimal("0.00")
    sales_count: int = 0
    notes: str | None = None
    opened_at: datetime
    closed_at: datetime | None = None
    closed_by: UUID | None = None


class PosCatalogItemOut(_ReadModel):
    store_offer_id: UUID
    product_id: UUID
    name_ar: str
    name_en: str | None = None
    brand: str | None = None
    barcode: str | None = None
    image_url: str | None = None
    price_egp: Decimal
    sellable_qty: int
    package_quantity: Decimal | None = None
    package_unit: str | None = None


class PosSaleLineInput(_StrictInput):
    store_offer_id: UUID
    qty: Decimal = Field(gt=Decimal("0.000"), le=Decimal("999.000"), max_digits=12, decimal_places=3)
    item_discount_egp: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0.00"), max_digits=12, decimal_places=2
    )


class PosSaleCreate(_StrictInput):
    shift_id: UUID
    items: list[PosSaleLineInput] = Field(min_length=1, max_length=200)
    discount_egp: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0.00"), max_digits=12, decimal_places=2
    )
    payment_method: PosPaymentMethod = "cash"
    cash_paid_egp: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0.00"), max_digits=12, decimal_places=2
    )
    card_paid_egp: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0.00"), max_digits=12, decimal_places=2
    )
    instapay_paid_egp: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0.00"), max_digits=12, decimal_places=2
    )
    tendered_cash_egp: Decimal | None = Field(
        default=None, ge=Decimal("0.00"), max_digits=12, decimal_places=2
    )
    payment_reference: str | None = Field(default=None, max_length=120)
    customer_query: str | None = Field(default=None, max_length=160)
    notes: str | None = Field(default=None, max_length=400)


class PosSaleItemOut(_ReadModel):
    id: UUID
    sale_id: UUID
    store_offer_id: UUID
    product_id: UUID
    product_name_ar: str
    product_name_en: str | None = None
    barcode: str | None = None
    qty: Decimal
    unit_price_egp: Decimal
    item_discount_egp: Decimal
    line_total_egp: Decimal
    returned_qty: Decimal = Decimal("0.000")


class PosSaleOut(_ReadModel):
    id: UUID
    store_id: UUID
    shift_id: UUID
    receipt_number: str
    cashier_id: UUID
    cashier_name: str = ""
    customer_id: UUID | None = None
    customer_name: str | None = None
    customer_phone: str | None = None
    status: Literal["completed", "partially_refunded", "refunded"]
    payment_method: PosPaymentMethod
    gross_sales_egp: Decimal
    discount_egp: Decimal
    net_sales_egp: Decimal
    cash_paid_egp: Decimal
    card_paid_egp: Decimal
    instapay_paid_egp: Decimal
    tendered_cash_egp: Decimal
    change_due_egp: Decimal
    payment_reference: str | None = None
    notes: str | None = None
    created_at: datetime
    items: list[PosSaleItemOut] = Field(default_factory=list)


class PosReturnCreate(_StrictInput):
    sale_item_id: UUID
    shift_id: UUID | None = None
    qty: Decimal = Field(gt=Decimal("0.000"), le=Decimal("999.000"), max_digits=12, decimal_places=3)
    disposition: PosReturnDisposition = "return_to_waste"
    refund_method: PosRefundMethod = "cash"
    reason: str = Field(min_length=2, max_length=300)


class PosReturnOut(_ReadModel):
    id: UUID
    store_id: UUID
    sale_id: UUID
    sale_item_id: UUID
    shift_id: UUID | None = None
    qty: Decimal
    disposition: PosReturnDisposition
    refund_method: PosRefundMethod
    sales_adjustment_egp: Decimal
    cogs_reversal_egp: Decimal
    reason: str
    actor_id: UUID
    sale_status: Literal["completed", "partially_refunded", "refunded"]
    created_at: datetime


class SystemStatusOut(_ReadModel):
    store_id: UUID
    db_ok: bool
    db_latency_ms: int
    pool_size: int = 0
    pool_available: int = 0
    client_app_version: int = 1
    maintenance_mode: bool = False
    maintenance_message_ar: str | None = None
    maintenance_message_en: str | None = None
    last_system_restart_at: datetime | None = None
    open_pos_shifts: int = 0
    vercel_deploy_hook_configured: bool = False
    server_time_utc: datetime


class SystemRestartRequest(_StrictInput):
    action: SystemRestartAction
    reason: str | None = Field(default=None, max_length=300)
    confirm_phrase: str | None = Field(default=None, max_length=40)
    maintenance_mode: bool | None = None
    maintenance_message_ar: str | None = Field(default=None, max_length=400)
    maintenance_message_en: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def validate_hard_redeploy_confirm(self) -> "SystemRestartRequest":
        if self.action == "hard_redeploy":
            if (self.confirm_phrase or "").strip().upper() != "RESTART":
                raise ValueError("Type RESTART to confirm a full server redeploy")
        return self


class SystemRestartOut(_ReadModel):
    action: SystemRestartAction
    ok: bool
    message_ar: str
    message_en: str
    client_app_version: int
    maintenance_mode: bool
    released_reservations: int = 0
    cleared_rate_limit_keys: int = 0
    redeploy_triggered: bool = False
    pool_reinitialized: bool = False
    performed_at: datetime
