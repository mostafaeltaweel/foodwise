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
from typing import Literal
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
    pack_size_value: Decimal = Field(gt=0)
    pack_size_unit: CanonicalUnit
    pack_size_canonical_g_ml: Decimal | None = Field(default=None, gt=0)
    is_perishable: bool = False
    image_url: str | None = None
    data_source: ProductDataSource
    source_url: str | None = None
    is_estimated: bool = False
    is_verified: bool = False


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


class DietaryConstraintCreate(_StrictInput):
    """Structured allergen or diet rule (owner-only write, mirrors `chk_udc_type_code`)."""

    member_user_id: UUID | None = None
    constraint_type: ConstraintType
    allergen_code: AllergenCode | None = None
    diet_code: DietCode | None = None
    severity: ConstraintSeverity = "strict"

    @model_validator(mode="after")
    def enforce_type_code_xor(self) -> "DietaryConstraintCreate":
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
    constraint_type: ConstraintType
    allergen_code: AllergenCode | None = None
    diet_code: DietCode | None = None
    severity: ConstraintSeverity
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class InventoryBatchCreate(_StrictInput):
    """Create a home pantry batch (NO stored expiry_state; derived dynamically)."""

    ingredient_id: UUID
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
