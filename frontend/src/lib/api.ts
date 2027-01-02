const configuredApiUrl = (
  (import.meta.env.VITE_API_URL as string | undefined) ||
  (import.meta.env.VITE_API_BASE_URL as string | undefined)
)
  ?.trim()
  .replace(/\/$/, "");

export const API_URL: string =
  configuredApiUrl ||
  (import.meta.env.PROD
    ? "https://foodwise-ai-eta.vercel.app"
    : "http://localhost:8000");

export type MeasureStatus = "verified" | "taste_only" | "unverified";
export type PreparationState = "raw" | "cooked" | "as_sold";
export type ComparisonMetric =
  | "protein_100g"
  | "calories_100g"
  | "fiber_100g"
  | "sugar_100g"
  | "fat_100g"
  | "carbs_100g"
  | "sodium_mg_100g"
  | "price_per_100g_egp"
  | "protein_per_100_kcal";

export interface NutritionComparisonItem {
  item_kind: "ingredient" | "product";
  item_id: string;
  slug_or_barcode: string;
  name_ar: string;
  name_en: string;
  state: PreparationState;
  calories_100g: string | null;
  protein_100g: string | null;
  carbs_100g: string | null;
  fat_100g: string | null;
  sugar_100g: string | null;
  fiber_100g: string | null;
  sodium_mg_100g: string | null;
  protein_per_100_kcal: string | null;
  price_egp: string | null;
  price_per_100g_egp: string | null;
  is_estimated: boolean;
  is_verified: boolean;
}

export interface Per100gComparison {
  metric: ComparisonMetric;
  higher_is_better: boolean;
  ranked_items: NutritionComparisonItem[];
  unranked_items: NutritionComparisonItem[];
  winner_slug_or_barcode: string | null;
  state_mismatch_warning_ar: string | null;
  summary_ar: string;
}

export interface RecipeCitation {
  recipe_id?: string;
  slug: string;
  title_ar: string;
  title_en?: string;
  source?: string;
  source_url: string;
  is_verified?: boolean;
}

export interface RecipeIngredientLine {
  ingredient_id: string;
  slug: string;
  name_ar: string;
  name_en: string;
  quantity: string;
  unit: string;
  canonical_qty: string;
  canonical_unit: CanonicalUnit;
  is_optional: boolean;
  display_note: string | null;
  measure_status: MeasureStatus;
}

export interface Recommendation {
  recipe_id?: string;
  slug: string;
  title_ar: string;
  title_en: string;
  reason_ar: string;
  source_url: string;
  is_verified_recipe?: boolean;
  matched_pantry_slugs?: string[];
  near_expiry_matched_slugs?: string[];
  missing_ingredient_slugs: string[];
  pantry_coverage_ratio?: string;
  has_unverified_units: boolean;
}

export interface CopilotAnswer {
  answer_ar: string;
  generation_mode: string;
  model_used: string | null;
  needs_clarification: boolean;
  clarifying_question_ar?: string | null;
  recommendations: Recommendation[];
  safety_notices_ar: string[];
  excluded_counts_by_state: Record<string, number>;
  comparison?: Per100gComparison | null;
  citations: RecipeCitation[];
}

export interface RecipeHit {
  recipe_id: string;
  slug: string;
  title_ar: string;
  title_en: string;
  image_url: string | null;
  cuisine: string | null;
  servings: number;
  prep_time_min: number | null;
  cook_time_min: number | null;
  instructions_ar: string | null;
  instructions_en: string | null;
  tags: string[];
  citation: RecipeCitation;
  ingredients: RecipeIngredientLine[];
  matched_pantry_slugs: string[];
  near_expiry_matched_slugs: string[];
  missing_ingredient_slugs: string[];
  pantry_coverage_ratio: string;
  has_unverified_units: boolean;
}

export interface RecipeSearchResult {
  recipes: RecipeHit[];
  safety_notices_ar: string[];
  excluded_counts_by_state: Record<string, number>;
  active_allergens: AllergenCode[];
}

export interface Product {
  id: string | null;
  barcode: string | null;
  name_ar: string;
  name_en: string | null;
  brand: string | null;
  category: string;
  pack_size_value: string | null;
  pack_size_unit: CanonicalUnit | null;
  pack_size_canonical_g_ml: string | null;
  is_perishable: boolean | null;
  image_url: string | null;
  image_front_url: string | null;
  image_ingredients_url: string | null;
  image_nutrition_url: string | null;
  image_license: string | null;
  image_attribution: string | null;
  ingredients_text: string | null;
  ingredients_text_en: string | null;
  ingredients_text_ar: string | null;
  source_additives_tags: string[];
  source_allergens_tags: string[];
  source_traces_tags: string[];
  data_source: "off" | "manual" | "local_store";
  source_url: string | null;
  is_estimated: boolean;
  is_verified: boolean;
}

export interface StorefrontProduct extends Product {
  id: string;
}

export interface ProductPrice {
  id: string;
  product_id: string;
  store_id: string | null;
  price: string;
  currency: string;
  package_quantity: string;
  unit: "g" | "kg" | "ml" | "l" | "pcs";
  price_per_100_base: string | null;
  observed_at: string;
  source: "open_prices" | "manual_store" | "user_reported" | "admin";
  submitted_by: string | null;
  is_verified: boolean;
  created_at: string;
}

export interface ProductPriceInput {
  product_id: string;
  price: string;
  currency?: string;
  package_quantity: string;
  unit: "g" | "kg" | "ml" | "l" | "pcs";
}

export interface UserProfile {
  id: string;
  full_name: string;
  phone: string | null;
  customer_segment: "new" | "vip" | "occasional" | "at_risk";
  preferred_lang: "ar" | "en";
  created_at: string;
  updated_at: string;
}

export interface UserProfileUpdateInput {
  full_name?: string | null;
  phone?: string | null;
  preferred_lang?: "ar" | "en";
}

export interface BarcodeResult {
  barcode: string;
  source: "catalog" | "open_food_facts" | "not_found";
  notice: string | null;
  is_estimated: boolean;
  is_verified: boolean;
  product: Product | null;
  latest_price: ProductPrice | null;
}

export interface StorefrontOffer {
  store_offer_id: string;
  store_id: string;
  product: StorefrontProduct;
  price_egp: string;
  markdown_pct: string;
  sell_price_egp: string;
  sellable_qty: number;
  last_updated: string;
}

export type AllergenCode =
  | "gluten"
  | "crustaceans"
  | "eggs"
  | "fish"
  | "peanuts"
  | "soybeans"
  | "milk"
  | "tree_nuts"
  | "celery"
  | "mustard"
  | "sesame"
  | "sulphites"
  | "lupin"
  | "molluscs";

export type DietCode =
  | "lactose_free"
  | "gluten_free"
  | "vegan"
  | "vegetarian"
  | "low_sugar"
  | "halal"
  | "diabetic_friendly";

export interface Household {
  id: string;
  name: string;
  household_size: number;
  default_budget_egp: string | null;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export type AgeGroup = "infant" | "child" | "teen" | "adult" | "senior";
export type MemberProfileStatus = "active" | "away" | "moved_out" | "passed_away";
export type TargetScope = "whole_household" | "selected_members";
export type RecipeInteractionEvent = "view" | "save" | "cook" | "skip" | "dislike";

export interface HouseholdUpdateInput {
  name?: string;
  household_size?: number;
  default_budget_egp?: string | null;
}

export interface HouseholdMemberProfile {
  id: string;
  household_id: string;
  linked_user_id: string | null;
  display_name: string;
  birth_year: number | null;
  age_group: AgeGroup;
  avatar_color: string;
  status: MemberProfileStatus;
  derived_age_years: number | null;
  portion_multiplier: string;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface HouseholdMemberProfileInput {
  display_name: string;
  birth_year?: number | null;
  age_group: AgeGroup;
  avatar_color?: string;
}

export interface HouseholdMemberProfileUpdateInput {
  display_name?: string;
  birth_year?: number | null;
  age_group?: AgeGroup;
  avatar_color?: string;
  status?: MemberProfileStatus;
}

export type PaymentMethod = "cod" | "instapay" | "wallet";
export type OrderStatus =
  | "pending"
  | "confirmed"
  | "picking"
  | "packed"
  | "out_for_delivery"
  | "delivered"
  | "delivery_failed"
  | "cancelled";

export interface StoreFeatureFlags {
  enable_fefo_batches: boolean;
  require_barcode_scan: boolean;
  enable_substitutions: boolean;
  require_manual_order_confirm: boolean;
  enable_automated_offers: boolean;
  enable_cod: boolean;
  enable_instapay: boolean;
  enable_promo_banners: boolean;
  enable_meal_planner: boolean;
  enable_ai_copilot: boolean;
  enable_customer_feedback: boolean;
  enable_client_error_logging: boolean;
  enable_pos: boolean;
}

export const DEFAULT_STORE_FEATURE_FLAGS: StoreFeatureFlags = {
  enable_fefo_batches: true,
  require_barcode_scan: true,
  enable_substitutions: true,
  require_manual_order_confirm: true,
  enable_automated_offers: true,
  enable_cod: true,
  enable_instapay: true,
  enable_promo_banners: true,
  enable_meal_planner: true,
  enable_ai_copilot: true,
  enable_customer_feedback: true,
  enable_client_error_logging: true,
  enable_pos: true,
};

export interface PublicStore {
  id: string;
  name_ar: string;
  name_en: string | null;
  delivery_fee_egp: string;
  free_delivery_threshold_egp?: string | null;
  min_order_egp?: string;
  store_is_open?: boolean;
  feature_flags?: StoreFeatureFlags;
  client_app_version?: number;
  maintenance_mode?: boolean;
  maintenance_message_ar?: string | null;
  maintenance_message_en?: string | null;
}

export interface CustomerAddress {
  id: string;
  household_id: string;
  user_id: string;
  label: string;
  district: string;
  street: string;
  building: string;
  floor: string | null;
  apartment: string | null;
  landmark: string | null;
  phone: string;
  lat: string;
  lng: string;
  is_default: boolean;
  is_shared_with_household: boolean;
  created_at: string;
  updated_at: string;
}

export interface CustomerAddressInput {
  label?: string;
  district: string;
  street: string;
  building: string;
  floor?: string | null;
  apartment?: string | null;
  landmark?: string | null;
  phone: string;
  is_default?: boolean;
  is_shared_with_household?: boolean;
}

export interface CartItemOut {
  id: string;
  store_offer_id: string;
  product_id: string;
  name_ar: string;
  name_en: string | null;
  image_url: string | null;
  qty: number;
  unit_price_egp: string;
  markdown_pct: string;
  sell_price_egp: string;
  line_total_egp: string;
  sellable_qty: number;
}

export interface CartOut {
  cart_id: string | null;
  store_id: string;
  household_id: string;
  items: CartItemOut[];
  subtotal_egp: string;
  offer_discount_egp?: string;
  applied_offer_id?: string | null;
  applied_offer_title?: string | null;
  delivery_fee_egp: string;
  estimated_total_egp: string;
}

export interface CheckoutInput {
  address_id: string;
  payment_method: PaymentMethod;
  payment_reference?: string | null;
}

export interface CustomerOrderItemOut {
  id: string;
  product_id: string;
  name_ar: string;
  name_en: string | null;
  image_url: string | null;
  qty: number;
  picked_qty: number;
  unit_price_egp: string;
  item_discount_egp: string;
  substitution_status: string;
  proposed_substitute_offer_id?: string | null;
  proposed_substitute_price_egp?: string | null;
  substitution_price_diff_egp?: string | null;
  substitution_reason?: string | null;
  proposed_substitute_name_ar?: string | null;
  proposed_substitute_name_en?: string | null;
}

export interface OrderOut {
  id: string;
  order_number: string;
  store_id: string;
  household_id: string;
  status: OrderStatus;
  payment_method: PaymentMethod;
  gross_sales_egp: string;
  order_discount_egp: string;
  customer_delivery_fee_egp: string;
  payable_total_egp: string;
  dispatched_at?: string | null;
  arrived_at_door_at?: string | null;
  delivered_at?: string | null;
  delivery_failed_at?: string | null;
  delivery_failure_reason?: string | null;
  driver_name?: string | null;
  driver_phone?: string | null;
  created_at: string;
  items: CustomerOrderItemOut[];
  reservations_count: number;
  inventory_synced?: boolean;
}

export interface OrderInventorySyncResult {
  order_id: string;
  already_synced: boolean;
  added_batches: InventoryBatch[];
  skipped_items: string[];
}

export type MealPlanMealType = "breakfast" | "lunch" | "dinner" | "snack";
export type PricingStatus = "store_offer" | "catalog_price" | "user_market" | "unpriced";
export type MealPlanStatus = "draft" | "active" | "completed" | "archived";

export interface MealPlanGenerateInput {
  days?: number;
  meals_per_day?: number;
  servings?: number | null;
  budget_egp?: string | null;
  cuisine?: string | null;
  query_text?: string;
  start_date?: string | null;
  target_scope?: TargetScope;
  target_member_ids?: string[];
  prioritize_near_expiry?: boolean;
  save_plan?: boolean;
}

export interface MealPlanUpdateInput {
  title?: string;
  budget_egp?: string | null;
  status?: MealPlanStatus;
}

export interface MealPlanItemAddInput {
  recipe_id: string;
  planned_date: string;
  meal_type: MealPlanMealType;
  servings?: number;
}

export interface MealPlanItemUpdateInput {
  recipe_id?: string;
  planned_date?: string;
  meal_type?: MealPlanMealType;
  servings?: number;
  is_cooked?: boolean;
}

export interface MealPlanShoppingItemPriceUpdateInput {
  packs_to_buy: number;
  unit_pack_price_egp: string;
  pack_size_value?: string | null;
  save_to_household_prices?: boolean;
}

export interface MealPlanItemOut {
  id?: string | null;
  recipe_id: string;
  slug: string;
  title_ar: string;
  title_en: string;
  image_url: string | null;
  cuisine: string | null;
  planned_date: string;
  meal_type: MealPlanMealType;
  servings: number;
  is_cooked?: boolean;
  source_url: string;
  matched_pantry_slugs: string[];
  near_expiry_matched_slugs: string[];
  missing_ingredient_slugs: string[];
  pantry_coverage_ratio: string;
  has_unverified_units: boolean;
  explanation_ar: string | null;
}

export interface MealPlanShoppingItemOut {
  id?: string | null;
  ingredient_id: string;
  slug: string;
  name_ar: string;
  name_en: string;
  required_canonical_qty: string;
  available_home_qty: string;
  missing_canonical_qty: string;
  canonical_unit: CanonicalUnit;
  pricing_status: PricingStatus;
  selected_product_id: string | null;
  selected_product_name_ar: string | null;
  selected_product_name_en: string | null;
  selected_store_offer_id: string | null;
  store_id: string | null;
  pack_size_value: string | null;
  packs_to_buy: number;
  unit_pack_price_egp: string;
  line_pack_cost_egp: string;
  line_consumption_cost_egp: string;
  is_checked?: boolean;
}

export interface UseItFirstItemOut {
  ingredient_slug: string;
  name_ar: string;
  name_en: string;
  days_until_expiry: number | null;
  recipes_using_count: number;
}

export interface MealPlanGenerateResult {
  plan_id: string | null;
  shopping_list_id: string | null;
  title: string;
  start_date: string;
  end_date: string;
  days: number;
  meals_per_day: number;
  servings: number;
  budget_egp: string | null;
  estimated_pack_cost_egp: string;
  estimated_consumption_cost_egp: string;
  budget_exceeded: boolean;
  budget_gap_egp: string;
  generation_mode: string;
  model_used: string | null;
  summary_ar: string;
  summary_en: string;
  items: MealPlanItemOut[];
  shopping_items: MealPlanShoppingItemOut[];
  use_it_first_items: UseItFirstItemOut[];
  unverified_ingredients: string[];
  unpriced_ingredients: string[];
  safety_notices_ar: string[];
  excluded_counts_by_state: Record<string, number>;
  active_allergens: AllergenCode[];
}

export interface SavedMealPlanSummary {
  id: string;
  title: string;
  start_date: string;
  end_date: string;
  household_size: number;
  budget_egp: string | null;
  estimated_pack_cost_egp: string;
  estimated_consumption_cost_egp: string;
  status: string;
  created_at: string;
  items: MealPlanItemOut[];
}

export interface RecipeInteractionSummary {
  saved_recipe_ids: string[];
  disliked_recipe_ids: string[];
  cooked_recipe_ids: string[];
  cooked_this_week_count: number;
}

export interface DietaryConstraint {
  id: string;
  household_id: string;
  member_user_id: string | null;
  member_profile_id: string | null;
  constraint_type: "allergen" | "diet";
  allergen_code: AllergenCode | null;
  diet_code: DietCode | null;
  severity: "strict" | "avoid";
  created_by: string;
  created_at: string;
  updated_at: string;
}

export type DietaryConstraintInput =
  | {
      member_user_id?: string | null;
      member_profile_id?: string | null;
      constraint_type: "allergen";
      allergen_code: AllergenCode;
      severity?: "strict" | "avoid";
    }
  | {
      member_user_id?: string | null;
      member_profile_id?: string | null;
      constraint_type: "diet";
      diet_code: DietCode;
      severity?: "strict" | "avoid";
    };

export type CanonicalUnit = "g" | "ml" | "pcs";
export type StorageLocation = "fridge" | "freezer" | "pantry";
export type DerivedExpiryStatus = "valid" | "expired" | "unknown";

export interface Ingredient {
  id: string;
  slug: string;
  name_en: string;
  name_ar: string;
  category: string;
  canonical_unit: CanonicalUnit;
  is_perishable: boolean;
  default_storage: StorageLocation;
  is_active: boolean;
}

export interface InventoryBatch {
  id: string;
  household_id: string;
  ingredient_id: string;
  custom_item_name?: string | null;
  ingredient_name_ar?: string | null;
  ingredient_name_en?: string | null;
  product_id: string | null;
  quantity: string;
  unit: string;
  canonical_qty: string;
  canonical_unit: CanonicalUnit;
  purchased_at: string | null;
  expires_at: string | null;
  storage_location: StorageLocation;
  opened_at: string | null;
  is_opened: boolean;
  identity_confidence: "confirmed" | "barcode_matched" | "receipt_ocr" | "manual";
  verification_status: "unverified" | "user_confirmed";
  source: "barcode" | "manual" | "receipt" | "store_order";
  derived_expiry_status: DerivedExpiryStatus;
  days_until_expiry: number | null;
  created_at: string;
  updated_at: string;
}

export interface InventoryBatchInput {
  ingredient_id?: string | null;
  custom_item_name?: string | null;
  product_id?: string | null;
  quantity: string;
  unit: CanonicalUnit | "kg" | "l";
  purchased_at?: string | null;
  expires_at?: string | null;
  storage_location: StorageLocation;
  opened_at?: string | null;
  identity_confidence?: "confirmed" | "barcode_matched" | "receipt_ocr" | "manual";
  verification_status?: "unverified" | "user_confirmed";
  source?: "barcode" | "manual" | "receipt" | "store_order";
}

export interface InventoryBatchUpdateInput {
  expires_at?: string | null;
  storage_location?: StorageLocation;
  opened_at?: string | null;
  verification_status?: "unverified" | "user_confirmed";
}

export interface ConsumptionLog {
  id: string;
  household_id: string;
  inventory_batch_id: string;
  ingredient_id: string;
  recipe_id: string | null;
  event_type: "cooked" | "consumed_raw" | "wasted_expired" | "wasted_spoiled" | "adjusted";
  qty_deducted: string;
  canonical_unit: CanonicalUnit;
  is_confirmed: boolean;
  estimated_value_egp: string | null;
  logged_by: string;
  logged_at: string;
}

export interface InventoryDeductionInput {
  inventory_batch_id: string;
  event_type: ConsumptionLog["event_type"];
  qty_deducted: string;
  canonical_unit: CanonicalUnit;
  is_confirmed: true;
  recipe_id?: string | null;
  estimated_value_egp?: string | null;
}

export interface InventoryDeductionResult {
  batch: InventoryBatch;
  consumption_log: ConsumptionLog;
}

// ---------------------------------------------------------------------------
// Store Operations (/picker), Staff RBAC & Commercial BI (/admin)
// ---------------------------------------------------------------------------
export type StaffRoleTemplate =
  | "store_admin"
  | "dispatch_manager"
  | "picker_packer"
  | "delivery_driver"
  | "catalog_pricing_manager"
  | "cashier";

export type StaffPermissionKey =
  | "can_view_costs"
  | "can_edit_prices"
  | "can_manage_staff"
  | "can_cancel_orders"
  | "can_settle_cash"
  | "can_operate_pos";

export type WasteReason =
  | "expired"
  | "damaged_shelf"
  | "returned_perishable"
  | "lost"
  | "theft";

export type RefundAdjustmentType =
  | "partial_refund"
  | "full_cancel"
  | "return_to_stock"
  | "return_to_waste"
  | "price_adjustment";

export type MarginStatus = "loss" | "low_margin" | "healthy";

export interface StaffPermissions {
  can_view_costs: boolean;
  can_edit_prices: boolean;
  can_manage_staff: boolean;
  can_cancel_orders: boolean;
  can_settle_cash: boolean;
  can_operate_pos: boolean;
}

export interface StaffMembership {
  id: string;
  store_id: string;
  store_name_ar: string | null;
  store_name_en: string | null;
  user_id: string;
  full_name: string;
  role_template: StaffRoleTemplate;
  permissions_override: Partial<Record<StaffPermissionKey, boolean>>;
  effective_permissions: StaffPermissions;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface StoreBootstrapStatus {
  store_id: string;
  has_active_admin: boolean;
}

export interface PickerBatch {
  id: string;
  lot_code: string | null;
  on_hand_qty: number;
  expires_at: string | null;
  verification_status: string;
  derived_expiry_status: DerivedExpiryStatus;
  days_until_expiry: number | null;
}

export interface PickerOrderItem {
  id: string;
  store_offer_id: string;
  product_id: string;
  name_ar: string;
  name_en: string | null;
  barcode: string | null;
  image_url: string | null;
  qty: number;
  picked_qty: number;
  unit_price_egp: string;
  item_discount_egp: string;
  substitution_status: string;
  substituted_from_product_id: string | null;
  proposed_substitute_offer_id: string | null;
  proposed_substitute_price_egp: string | null;
  substitution_price_diff_egp: string | null;
  substitution_reason: string | null;
  available_batches: PickerBatch[];
}

export interface PickerOrder {
  id: string;
  order_number: string;
  store_id: string;
  household_id: string;
  status: OrderStatus;
  payment_method: PaymentMethod;
  gross_sales_egp: string;
  order_discount_egp: string;
  customer_delivery_fee_egp: string;
  payable_total_egp: string;
  district: string | null;
  street: string | null;
  phone: string | null;
  confirmed_at: string | null;
  picking_started_at: string | null;
  packed_at: string | null;
  dispatched_at?: string | null;
  arrived_at_door_at?: string | null;
  delivered_at?: string | null;
  delivery_failed_at?: string | null;
  delivery_failure_reason?: string | null;
  driver_name?: string | null;
  driver_phone?: string | null;
  created_at: string;
  items: PickerOrderItem[];
}

export type ExpenseCategory =
  | "payroll"
  | "rent"
  | "utilities"
  | "packaging"
  | "marketing"
  | "maintenance"
  | "delivery"
  | "other";
export type ExpensePaymentMethod = "cash" | "bank_transfer" | "instapay" | "petty_cash";
export type PurchasePaymentStatus = "paid" | "partial" | "credit";

export interface StoreExpense {
  id: string;
  store_id: string;
  category: ExpenseCategory;
  title: string;
  payee_name: string | null;
  amount_egp: string;
  expense_date: string;
  payment_method: ExpensePaymentMethod;
  notes: string | null;
  created_at: string;
}

export interface SupplierPurchase {
  id: string;
  store_id: string;
  store_offer_id: string | null;
  product_name_snapshot: string;
  supplier_name: string;
  invoice_number: string | null;
  qty: number;
  unit_cost_egp: string;
  total_cost_egp: string;
  purchase_date: string;
  expires_at: string | null;
  payment_status: PurchasePaymentStatus;
  paid_amount_egp: string;
  batch_id: string | null;
  notes: string | null;
  created_at: string;
}

export interface StoreFinanceSummary {
  store_id: string;
  days: number;
  total_payroll_egp: string;
  total_other_expenses_egp: string;
  total_expenses_egp: string;
  total_purchases_egp: string;
  purchases_cash_paid_egp: string;
  purchases_credit_due_egp: string;
}

export interface BulkImportRowPreview {
  row_number: number;
  action: "create" | "update" | "error";
  name_ar: string;
  barcode: string | null;
  price_egp: string | null;
  cost_price_egp: string | null;
  initial_qty: number;
  image_url: string | null;
  error: string | null;
}

export interface BulkImportResult {
  dry_run: boolean;
  total_rows: number;
  valid_rows: number;
  new_count: number;
  update_count: number;
  error_count: number;
  applied_created: number;
  applied_updated: number;
  rows: BulkImportRowPreview[];
}

export interface SafeSubstituteCandidate {
  store_offer_id: string;
  product_id: string;
  name_ar: string;
  name_en: string | null;
  barcode: string | null;
  image_url: string | null;
  sell_price_egp: string;
  price_diff_egp: string;
  sellable_qty: number;
  allergen_state: string;
}

export interface WasteLog {
  id: string;
  store_id: string;
  store_offer_id: string;
  product_name_ar: string | null;
  product_name_en: string | null;
  batch_id: string | null;
  order_id: string | null;
  qty: number;
  unit_cost_egp: string;
  total_cost_egp: string;
  reason: WasteReason;
  notes: string | null;
  logged_by: string;
  logged_at: string;
}

export interface ReconciliationReport {
  expired_reservations_released: number;
  released_qty_total: number;
  offer_drift_count: number;
  drifted_offers: Array<{
    store_offer_id: string;
    name_ar: string;
    on_hand_qty: number;
    batch_sum_qty: number;
  }>;
}

export interface DailyProfitRow {
  day_date: string;
  store_id: string;
  recognized_orders_count: number;
  gross_sales_egp: string;
  discounts_egp: string;
  refunds_egp: string;
  net_sales_egp: string;
  cogs_egp: string;
  gross_profit_egp: string;
  shrinkage_egp: string;
  contribution_profit_egp: string;
  prorated_overhead_egp: string;
  operating_profit_egp: string;
}

export interface ForecastTier {
  horizon_days: number;
  low_net_sales_egp: string;
  base_net_sales_egp: string;
  high_net_sales_egp: string;
  low_gross_profit_egp: string;
  base_gross_profit_egp: string;
  high_gross_profit_egp: string;
}

export interface AdminProfitDashboard {
  store_id: string;
  days: number;
  recognized_orders_count: number;
  gross_sales_egp: string;
  discounts_egp: string;
  refunds_egp: string;
  net_sales_egp: string;
  cogs_egp: string;
  gross_profit_egp: string;
  shrinkage_egp: string;
  contribution_profit_egp: string;
  prorated_overhead_egp: string;
  operating_profit_egp: string;
  daily_rows: DailyProfitRow[];
  forecast_7d: ForecastTier;
  forecast_30d: ForecastTier;
}

export interface WhatIfSimulation {
  base_net_sales_egp: string;
  base_cogs_egp: string;
  base_shrinkage_egp: string;
  base_contribution_profit_egp: string;
  projected_net_sales_egp: string;
  projected_cogs_egp: string;
  projected_shrinkage_egp: string;
  projected_contribution_profit_egp: string;
  profit_delta_egp: string;
}

export interface SkuMarginHealth {
  store_offer_id: string;
  store_id: string;
  product_id: string;
  name_ar: string;
  name_en: string | null;
  brand?: string | null;
  category?: string | null;
  barcode: string | null;
  pack_size_value?: string | null;
  pack_size_unit?: CanonicalUnit | null;
  is_perishable?: boolean;
  image_url?: string | null;
  primary_ingredient_id?: string | null;
  primary_ingredient_name_ar?: string | null;
  price_egp: string;
  cost_price_egp: string;
  markdown_pct: string;
  min_margin_pct: string | null;
  on_hand_qty: number;
  reserved_qty: number;
  sellable_qty: number;
  gross_margin_pct: string | null;
  margin_status: MarginStatus;
  is_active: boolean;
  last_updated: string;
}

export interface StoreProductCreateInput {
  name_ar: string;
  name_en?: string | null;
  brand?: string | null;
  category?: string | null;
  barcode?: string | null;
  pack_size_value: string;
  pack_size_unit: CanonicalUnit;
  is_perishable: boolean;
  image_url?: string | null;
  primary_ingredient_id?: string | null;
  price_egp: string;
  cost_price_egp: string;
  markdown_pct?: string;
  min_margin_pct?: string | null;
  initial_qty: number;
  initial_expires_at?: string | null;
  initial_lot_code?: string | null;
  is_active: boolean;
}

export interface StoreOfferCatalogUpdateInput {
  name_ar?: string;
  name_en?: string | null;
  brand?: string | null;
  category?: string | null;
  barcode?: string | null;
  pack_size_value?: string;
  pack_size_unit?: CanonicalUnit;
  is_perishable?: boolean;
  image_url?: string | null;
  primary_ingredient_id?: string | null;
  price_egp?: string;
  cost_price_egp?: string;
  markdown_pct?: string;
  min_margin_pct?: string | null;
  on_hand_qty?: number;
  is_active?: boolean;
}

export type BannerTheme = "brand" | "emerald" | "navy" | "sunset";
export type BannerCtaTarget = "store" | "recipes" | "meal_plan" | "category";

export interface StoreBanner {
  id: string;
  store_id: string;
  title_ar: string;
  title_en: string | null;
  subtitle_ar: string | null;
  subtitle_en: string | null;
  badge_text_ar: string | null;
  badge_text_en: string | null;
  image_url: string | null;
  gradient_theme: BannerTheme;
  cta_target: BannerCtaTarget;
  cta_value: string | null;
  sort_order: number;
  starts_at: string | null;
  ends_at: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface StoreBannerInput {
  title_ar: string;
  title_en?: string | null;
  subtitle_ar?: string | null;
  subtitle_en?: string | null;
  badge_text_ar?: string | null;
  badge_text_en?: string | null;
  image_url?: string | null;
  gradient_theme: BannerTheme;
  cta_target: BannerCtaTarget;
  cta_value?: string | null;
  sort_order: number;
  starts_at?: string | null;
  ends_at?: string | null;
  is_active: boolean;
}

export interface TransactionLogEntry {
  id: string;
  user_id: string | null;
  user_name: string | null;
  household_id: string | null;
  store_id: string | null;
  order_id: string | null;
  event_type: string;
  details_json: Record<string, unknown>;
  created_at: string;
}

export interface AppErrorLogEntry {
  id: string;
  source: "backend" | "frontend";
  severity: "warning" | "error" | "critical";
  store_id: string | null;
  user_id: string | null;
  endpoint_or_path: string;
  http_status: number | null;
  error_code: string | null;
  message: string;
  stack_excerpt: string | null;
  user_agent: string | null;
  request_id: string | null;
  is_resolved: boolean;
  resolved_by: string | null;
  resolved_at: string | null;
  created_at: string;
}

export type FeedbackCategory =
  | "bug"
  | "feature_request"
  | "missing_product"
  | "order_issue"
  | "general";
export type FeedbackStatus = "new" | "in_review" | "resolved" | "dismissed";

export interface CustomerFeedbackEntry {
  id: string;
  store_id: string | null;
  user_id: string | null;
  user_name: string | null;
  household_id: string | null;
  category: FeedbackCategory;
  rating: number | null;
  message: string;
  page_path: string | null;
  contact_info: string | null;
  status: FeedbackStatus;
  admin_note: string | null;
  admin_reply?: string | null;
  replied_at?: string | null;
  handled_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface NotificationEntry {
  id: string;
  user_id: string;
  household_id: string | null;
  store_id: string | null;
  order_id: string | null;
  notification_type: string;
  title: string;
  body: string;
  payload_json: Record<string, unknown>;
  read_at: string | null;
  created_at: string;
}

export type CustomerSegment = "new" | "vip" | "occasional" | "at_risk";
export type DiscountType = "percent" | "fixed";
export type AutomationTrigger = "first_order_delivered" | "nth_order_delivered" | "winback_inactive";

export interface CustomerCrmSummary {
  user_id: string;
  full_name: string;
  phone: string | null;
  customer_segment: CustomerSegment;
  computed_segment: CustomerSegment;
  orders_count: number;
  delivered_count: number;
  total_spent_egp: string;
  last_order_at: string | null;
}

export interface StoreOfferPromo {
  id: string;
  store_id: string;
  target_user_id: string | null;
  target_user_name: string | null;
  customer_segment: CustomerSegment | null;
  store_offer_id: string | null;
  product_name_ar: string | null;
  title_ar: string | null;
  title_en: string | null;
  discount_type: DiscountType;
  discount_value: string;
  min_order_egp: string;
  max_uses_per_user: number;
  valid_from: string;
  valid_until: string;
  is_active: boolean;
  automation_rule_id: string | null;
  created_at: string;
}

export interface OfferAutomation {
  id: string;
  store_id: string;
  name_ar: string;
  trigger_type: AutomationTrigger;
  trigger_threshold: number;
  store_offer_id: string | null;
  product_name_ar: string | null;
  discount_type: DiscountType;
  discount_value: string;
  min_order_egp: string;
  valid_days: number;
  notif_title_ar: string;
  notif_body_ar: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface NearExpiryBatch {
  batch_id: string;
  store_offer_id: string;
  product_id: string;
  name_ar: string;
  name_en: string | null;
  lot_code: string | null;
  on_hand_qty: number;
  expires_at: string;
  days_until_expiry: number;
  unit_cost_egp: string;
  at_risk_cost_egp: string;
  current_price_egp: string;
  markdown_pct: string;
}

export interface RefundAdjustment {
  id: string;
  store_id: string;
  order_id: string;
  order_number: string | null;
  order_item_id: string | null;
  adjustment_type: RefundAdjustmentType;
  qty: number;
  sales_adjustment_egp: string;
  cogs_reversal_egp: string;
  is_perishable: boolean;
  inspection_passed: boolean;
  waste_log_id: string | null;
  reason: string;
  actor_id: string;
  created_at: string;
}

export interface StoreSettings {
  store_id: string;
  min_margin_pct: string;
  customer_delivery_fee_egp: string;
  free_delivery_threshold_egp: string | null;
  min_order_egp: string;
  store_is_open: boolean;
  monthly_fixed_overhead_egp: string;
  sla_pick_minutes: number;
  sla_delivery_minutes?: number;
  default_driver_trip_cost_egp?: string;
  reservation_ttl_minutes: number;
  near_expiry_days: number;
  feature_flags: StoreFeatureFlags;
  client_app_version?: number;
  maintenance_mode?: boolean;
  maintenance_message_ar?: string | null;
  maintenance_message_en?: string | null;
  last_system_restart_at?: string | null;
  updated_at: string;
}

export interface AuditLogEntry {
  id: string;
  store_id: string | null;
  actor_id: string | null;
  actor_role: string | null;
  action: string;
  entity_type: string;
  entity_id: string | null;
  before_json: Record<string, unknown> | null;
  after_json: Record<string, unknown> | null;
  created_at: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}, token?: string | null): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json", Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${API_URL}${path}`, { ...init, headers: { ...headers, ...(init.headers as object) } });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export const api = {
  health: () => request<{ status: string; database: string }>("/health"),
  copilot: (
    query_text: string,
    household_id: string | null,
    token: string | null,
    compare?: {
      compare_ingredient_slugs?: string[];
      compare_metric?: ComparisonMetric;
      compare_state?: PreparationState;
      target_scope?: TargetScope;
      target_member_ids?: string[];
    },
  ) =>
    request<CopilotAnswer>(
      "/api/v1/copilot/ask",
      {
        method: "POST",
        body: JSON.stringify({
          query_text,
          household_id,
          ...(compare ?? {}),
        }),
      },
      token,
    ),
  searchRecipes: (
    query_text: string,
    household_id: string | null,
    token: string | null,
    options: {
      cuisine?: string | null;
      topK?: number;
      targetScope?: TargetScope;
      targetMemberIds?: string[];
    } = {},
  ) =>
    request<RecipeSearchResult>(
      "/api/v1/recipes/search",
      {
        method: "POST",
        body: JSON.stringify({
          query_text,
          household_id,
          cuisine: options.cuisine?.trim() || null,
          top_k: options.topK ?? 25,
          ...(options.targetScope ? { target_scope: options.targetScope } : {}),
          ...(options.targetMemberIds && options.targetMemberIds.length > 0
            ? { target_member_ids: options.targetMemberIds }
            : {}),
        }),
      },
      token,
    ),
  barcode: (ean: string) => request<BarcodeResult>(`/api/v1/products/barcode/${encodeURIComponent(ean)}`),
  transcribeVoice: (audio_base64: string, mime_type: string, token?: string | null) =>
    request<{ transcript: string; model_used: string }>(
      "/api/v1/voice/transcribe",
      { method: "POST", body: JSON.stringify({ audio_base64, mime_type }) },
      token,
    ),
  submitPrice: (payload: ProductPriceInput, token: string) =>
    request<ProductPrice>("/api/v1/prices", { method: "POST", body: JSON.stringify(payload) }, token),
  profile: (token: string) => request<UserProfile>("/api/v1/profile", {}, token),
  updateProfile: (payload: UserProfileUpdateInput, token: string) =>
    request<UserProfile>("/api/v1/profile", { method: "PATCH", body: JSON.stringify(payload) }, token),
  stores: () => request<PublicStore[]>("/api/v1/stores"),
  storeCategories: (storeId: string) =>
    request<string[]>(`/api/v1/stores/${encodeURIComponent(storeId)}/categories`),
  storefrontOffers: (
    storeId: string,
    options: { query?: string; category?: string; limit?: number; offset?: number } = {},
  ) => {
    const params = new URLSearchParams();
    if (options.query?.trim()) params.set("q", options.query.trim());
    if (options.category?.trim()) params.set("category", options.category.trim());
    if (options.limit !== undefined) params.set("limit", String(options.limit));
    if (options.offset !== undefined) params.set("offset", String(options.offset));
    const query = params.toString();
    return request<StorefrontOffer[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/offers${query ? `?${query}` : ""}`,
    );
  },
  addresses: (householdId: string, token: string) =>
    request<CustomerAddress[]>(
      `/api/v1/households/${encodeURIComponent(householdId)}/addresses`,
      {},
      token,
    ),
  createAddress: (householdId: string, payload: CustomerAddressInput, token: string) =>
    request<CustomerAddress>(
      `/api/v1/households/${encodeURIComponent(householdId)}/addresses`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  deleteAddress: (householdId: string, addressId: string, token: string) =>
    request<void>(
      `/api/v1/households/${encodeURIComponent(householdId)}/addresses/${encodeURIComponent(addressId)}`,
      { method: "DELETE" },
      token,
    ),
  cart: (householdId: string, storeId: string, token: string) =>
    request<CartOut>(
      `/api/v1/households/${encodeURIComponent(householdId)}/stores/${encodeURIComponent(storeId)}/cart`,
      {},
      token,
    ),
  upsertCartItem: (
    householdId: string,
    storeId: string,
    payload: { store_offer_id: string; qty: number },
    token: string,
  ) =>
    request<CartOut>(
      `/api/v1/households/${encodeURIComponent(householdId)}/stores/${encodeURIComponent(storeId)}/cart/items`,
      { method: "PUT", body: JSON.stringify(payload) },
      token,
    ),
  removeCartItem: (
    householdId: string,
    storeId: string,
    storeOfferId: string,
    token: string,
  ) =>
    request<CartOut>(
      `/api/v1/households/${encodeURIComponent(householdId)}/stores/${encodeURIComponent(storeId)}/cart/items/${encodeURIComponent(storeOfferId)}`,
      { method: "DELETE" },
      token,
    ),
  checkoutCart: (
    householdId: string,
    storeId: string,
    payload: CheckoutInput,
    token: string,
  ) =>
    request<OrderOut>(
      `/api/v1/households/${encodeURIComponent(householdId)}/stores/${encodeURIComponent(storeId)}/checkout`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  orders: (householdId: string, token: string) =>
    request<OrderOut[]>(
      `/api/v1/households/${encodeURIComponent(householdId)}/orders`,
      {},
      token,
    ),
  households: (token: string) => request<Household[]>("/api/v1/households", {}, token),
  createHousehold: (
    payload: { name: string; household_size?: number; default_budget_egp?: string | null },
    token: string,
  ) => request<Household>("/api/v1/households", { method: "POST", body: JSON.stringify(payload) }, token),
  updateHousehold: (householdId: string, payload: HouseholdUpdateInput, token: string) =>
    request<Household>(
      `/api/v1/households/${encodeURIComponent(householdId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  memberProfiles: (householdId: string, token: string, includeArchived = false) =>
    request<HouseholdMemberProfile[]>(
      `/api/v1/households/${encodeURIComponent(householdId)}/member-profiles${includeArchived ? "?include_archived=true" : ""}`,
      {},
      token,
    ),
  createMemberProfile: (
    householdId: string,
    payload: HouseholdMemberProfileInput,
    token: string,
  ) =>
    request<HouseholdMemberProfile>(
      `/api/v1/households/${encodeURIComponent(householdId)}/member-profiles`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateMemberProfile: (
    householdId: string,
    profileId: string,
    payload: HouseholdMemberProfileUpdateInput,
    token: string,
  ) =>
    request<HouseholdMemberProfile>(
      `/api/v1/households/${encodeURIComponent(householdId)}/member-profiles/${encodeURIComponent(profileId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  deleteMemberProfile: (householdId: string, profileId: string, token: string) =>
    request<void>(
      `/api/v1/households/${encodeURIComponent(householdId)}/member-profiles/${encodeURIComponent(profileId)}`,
      { method: "DELETE" },
      token,
    ),
  dietaryConstraints: (householdId: string, token: string) =>
    request<DietaryConstraint[]>(
      `/api/v1/households/${encodeURIComponent(householdId)}/dietary-constraints`,
      {},
      token,
    ),
  addDietaryConstraint: (householdId: string, payload: DietaryConstraintInput, token: string) =>
    request<DietaryConstraint>(
      `/api/v1/households/${encodeURIComponent(householdId)}/dietary-constraints`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  deleteDietaryConstraint: (householdId: string, constraintId: string, token: string) =>
    request<void>(
      `/api/v1/households/${encodeURIComponent(householdId)}/dietary-constraints/${encodeURIComponent(constraintId)}`,
      { method: "DELETE" },
      token,
    ),
  logRecipeInteraction: (
    householdId: string,
    payload: { recipe_id: string; event_type: RecipeInteractionEvent; context_json?: Record<string, unknown> },
    token: string,
  ) =>
    request<{ id: string }>(
      `/api/v1/households/${encodeURIComponent(householdId)}/recipe-interactions`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  recipeInteractionSummary: (householdId: string, token: string) =>
    request<RecipeInteractionSummary>(
      `/api/v1/households/${encodeURIComponent(householdId)}/recipe-interactions/summary`,
      {},
      token,
    ),
  ingredients: (query: string, limit = 25) =>
    request<Ingredient[]>(`/api/v1/ingredients?q=${encodeURIComponent(query)}&limit=${limit}`),
  inventory: (householdId: string, token: string) =>
    request<InventoryBatch[]>(`/api/v1/households/${encodeURIComponent(householdId)}/inventory`, {}, token),
  addInventoryBatch: (householdId: string, payload: InventoryBatchInput, token: string) =>
    request<InventoryBatch>(
      `/api/v1/households/${encodeURIComponent(householdId)}/inventory`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateInventoryBatch: (
    householdId: string,
    batchId: string,
    payload: InventoryBatchUpdateInput,
    token: string,
  ) =>
    request<InventoryBatch>(
      `/api/v1/households/${encodeURIComponent(householdId)}/inventory/${encodeURIComponent(batchId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  deleteInventoryBatch: (householdId: string, batchId: string, token: string) =>
    request<void>(
      `/api/v1/households/${encodeURIComponent(householdId)}/inventory/${encodeURIComponent(batchId)}`,
      { method: "DELETE" },
      token,
    ),
  deductInventoryBatch: (householdId: string, payload: InventoryDeductionInput, token: string) =>
    request<InventoryDeductionResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/inventory/deduct`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  syncOrderToInventory: (householdId: string, orderId: string, token: string) =>
    request<OrderInventorySyncResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/orders/${encodeURIComponent(orderId)}/sync-inventory`,
      { method: "POST" },
      token,
    ),
  generateMealPlan: (householdId: string, payload: MealPlanGenerateInput, token: string) =>
    request<MealPlanGenerateResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/generate`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  mealPlans: (householdId: string, token: string) =>
    request<SavedMealPlanSummary[]>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans`,
      {},
      token,
    ),
  getMealPlan: (householdId: string, planId: string, token: string) =>
    request<MealPlanGenerateResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/${encodeURIComponent(planId)}`,
      {},
      token,
    ),
  updateMealPlan: (
    householdId: string,
    planId: string,
    payload: MealPlanUpdateInput,
    token: string,
  ) =>
    request<MealPlanGenerateResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/${encodeURIComponent(planId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  deleteMealPlan: (householdId: string, planId: string, token: string) =>
    request<void>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/${encodeURIComponent(planId)}`,
      { method: "DELETE" },
      token,
    ),
  addMealPlanItem: (
    householdId: string,
    planId: string,
    payload: MealPlanItemAddInput,
    token: string,
  ) =>
    request<MealPlanGenerateResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/${encodeURIComponent(planId)}/items`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateMealPlanItem: (
    householdId: string,
    planId: string,
    itemId: string,
    payload: MealPlanItemUpdateInput,
    token: string,
  ) =>
    request<MealPlanGenerateResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/${encodeURIComponent(planId)}/items/${encodeURIComponent(itemId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  deleteMealPlanItem: (
    householdId: string,
    planId: string,
    itemId: string,
    token: string,
  ) =>
    request<MealPlanGenerateResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/${encodeURIComponent(planId)}/items/${encodeURIComponent(itemId)}`,
      { method: "DELETE" },
      token,
    ),
  updateMealPlanShoppingItemPrice: (
    householdId: string,
    planId: string,
    shoppingItemId: string,
    payload: MealPlanShoppingItemPriceUpdateInput,
    token: string,
  ) =>
    request<MealPlanGenerateResult>(
      `/api/v1/households/${encodeURIComponent(householdId)}/meal-plans/${encodeURIComponent(planId)}/shopping-items/${encodeURIComponent(shoppingItemId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  myStaffMemberships: (token: string) =>
    request<StaffMembership[]>("/api/v1/staff/me", {}, token),
  storeBootstrapStatus: (storeId: string) =>
    request<StoreBootstrapStatus>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/bootstrap-status`,
    ),
  bootstrapFounder: (storeId: string, token: string) =>
    request<StaffMembership>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/staff/bootstrap-founder`,
      { method: "POST" },
      token,
    ),
  pickerOrders: (storeId: string, token: string, status?: OrderStatus | "") =>
    request<PickerOrder[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/picker/orders${status ? `?status=${encodeURIComponent(status)}` : ""}`,
      {},
      token,
    ),
  confirmPrepaidOrder: (
    storeId: string,
    orderId: string,
    external_reference: string | null,
    token: string,
  ) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/orders/${encodeURIComponent(orderId)}/confirm-prepaid`,
      { method: "POST", body: JSON.stringify({ external_reference }) },
      token,
    ),
  startOrderPicking: (storeId: string, orderId: string, token: string) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/orders/${encodeURIComponent(orderId)}/start-picking`,
      { method: "POST" },
      token,
    ),
  allocateOrderItem: (
    storeId: string,
    orderId: string,
    itemId: string,
    payload: { scanned_barcode: string; qty_to_pick?: number | null },
    token: string,
  ) =>
    request<{
      order_item_id: string;
      picked_qty: number;
      weighted_unit_cost_egp: string;
      allocations_count: number;
    }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/orders/${encodeURIComponent(orderId)}/items/${encodeURIComponent(itemId)}/allocate`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  packOrder: (storeId: string, orderId: string, token: string) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/orders/${encodeURIComponent(orderId)}/pack`,
      { method: "POST" },
      token,
    ),
  safeSubstitutes: (
    storeId: string,
    orderId: string,
    itemId: string,
    token: string,
  ) =>
    request<SafeSubstituteCandidate[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/orders/${encodeURIComponent(orderId)}/items/${encodeURIComponent(itemId)}/safe-substitutes`,
      {},
      token,
    ),
  proposeSubstitution: (
    storeId: string,
    orderId: string,
    itemId: string,
    payload: { substitute_offer_id: string; reason: string },
    token: string,
  ) =>
    request<{
      order_item_id: string;
      substitution_status: string;
      price_diff_egp: string;
    }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/orders/${encodeURIComponent(orderId)}/items/${encodeURIComponent(itemId)}/propose-substitution`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  decideSubstitution: (
    householdId: string,
    orderId: string,
    itemId: string,
    decision: "approve" | "reject",
    token: string,
  ) =>
    request<{
      order_item_id: string;
      substitution_status: string;
      new_order_item_id?: string;
    }>(
      `/api/v1/households/${encodeURIComponent(householdId)}/orders/${encodeURIComponent(orderId)}/items/${encodeURIComponent(itemId)}/substitution-decision`,
      { method: "POST", body: JSON.stringify({ decision }) },
      token,
    ),
  storeWasteLogs: (storeId: string, token: string, limit = 50) =>
    request<WasteLog[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/waste?limit=${limit}`,
      {},
      token,
    ),
  logStoreWaste: (
    storeId: string,
    payload: {
      store_offer_id: string;
      batch_id?: string | null;
      qty: number;
      reason: WasteReason;
      notes?: string | null;
    },
    token: string,
  ) =>
    request<WasteLog>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/waste`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  reconcileStore: (storeId: string, token: string) =>
    request<ReconciliationReport>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/reconcile`,
      { method: "POST" },
      token,
    ),
  adminStaff: (storeId: string, token: string) =>
    request<StaffMembership[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/staff`,
      {},
      token,
    ),
  addAdminStaff: (
    storeId: string,
    payload: {
      email: string;
      role_template: StaffRoleTemplate;
      permissions_override: Partial<Record<StaffPermissionKey, boolean>>;
    },
    token: string,
  ) =>
    request<StaffMembership>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/staff`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateAdminStaff: (
    storeId: string,
    membershipId: string,
    payload: {
      role_template?: StaffRoleTemplate;
      permissions_override?: Partial<Record<StaffPermissionKey, boolean>>;
      is_active?: boolean;
    },
    token: string,
  ) =>
    request<StaffMembership>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/staff/${encodeURIComponent(membershipId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  adminPnl: (storeId: string, days: number, token: string) =>
    request<AdminProfitDashboard>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/pnl?days=${days}`,
      {},
      token,
    ),
  adminWhatIf: (
    storeId: string,
    payload: {
      days: number;
      price_change_pct: string;
      cost_change_pct: string;
      markdown_recovery_pct: string;
    },
    token: string,
  ) =>
    request<WhatIfSimulation>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/what-if`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  adminMargins: (storeId: string, token: string) =>
    request<SkuMarginHealth[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/margins`,
      {},
      token,
    ),
  updateAdminOffer: (
    storeId: string,
    offerId: string,
    payload: {
      price_egp?: string;
      cost_price_egp?: string;
      markdown_pct?: string;
      min_margin_pct?: string;
      is_active?: boolean;
    },
    token: string,
  ) =>
    request<{ store_offer_id: string; updated: boolean }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/offers/${encodeURIComponent(offerId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  receiveAdminBatch: (
    storeId: string,
    payload: {
      store_offer_id: string;
      lot_code?: string | null;
      qty: number;
      expires_at: string;
      unit_cost_egp: string;
    },
    token: string,
  ) =>
    request<{ batch_id: string; qty: number }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/batches`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  adminNearExpiry: (storeId: string, horizonDays: number, token: string) =>
    request<NearExpiryBatch[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/near-expiry?horizon_days=${horizonDays}`,
      {},
      token,
    ),
  adminRefunds: (storeId: string, token: string, limit = 50) =>
    request<RefundAdjustment[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/refunds?limit=${limit}`,
      {},
      token,
    ),
  recordAdminRefund: (
    storeId: string,
    payload: {
      order_id: string;
      order_item_id?: string | null;
      adjustment_type: RefundAdjustmentType;
      qty: number;
      sales_adjustment_egp: string;
      is_perishable: boolean;
      inspection_passed: boolean;
      reason: string;
    },
    token: string,
  ) =>
    request<RefundAdjustment>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/refunds`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  adminSettings: (storeId: string, token: string) =>
    request<StoreSettings>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/settings`,
      {},
      token,
    ),
  updateAdminSettings: (
    storeId: string,
    payload: Partial<{
      min_margin_pct: string;
      customer_delivery_fee_egp: string;
      free_delivery_threshold_egp: string | null;
      min_order_egp: string;
      store_is_open: boolean;
      monthly_fixed_overhead_egp: string;
      sla_pick_minutes: number;
      reservation_ttl_minutes: number;
      near_expiry_days: number;
      feature_flags: Partial<StoreFeatureFlags>;
    }>,
    token: string,
  ) =>
    request<StoreSettings>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/settings`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  adminAuditLogs: (storeId: string, token: string, limit = 80) =>
    request<AuditLogEntry[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/audit-logs?limit=${limit}`,
      {},
      token,
    ),
  publicBanners: (storeId: string) =>
    request<StoreBanner[]>(`/api/v1/stores/${encodeURIComponent(storeId)}/banners`),
  adminBanners: (storeId: string, token: string) =>
    request<StoreBanner[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/banners`,
      {},
      token,
    ),
  createAdminBanner: (storeId: string, payload: StoreBannerInput, token: string) =>
    request<StoreBanner>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/banners`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateAdminBanner: (
    storeId: string,
    bannerId: string,
    payload: Partial<StoreBannerInput>,
    token: string,
  ) =>
    request<StoreBanner>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/banners/${encodeURIComponent(bannerId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  deleteAdminBanner: (storeId: string, bannerId: string, token: string) =>
    request<{ deleted: boolean; banner_id: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/banners/${encodeURIComponent(bannerId)}`,
      { method: "DELETE" },
      token,
    ),
  createAdminProduct: (storeId: string, payload: StoreProductCreateInput, token: string) =>
    request<{ product_id: string; store_offer_id: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/products`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateAdminOfferCatalog: (
    storeId: string,
    offerId: string,
    payload: StoreOfferCatalogUpdateInput,
    token: string,
  ) =>
    request<{ store_offer_id: string; updated: boolean }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/offers/${encodeURIComponent(offerId)}/catalog`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  reportClientError: (
    payload: {
      store_id?: string | null;
      endpoint_or_path: string;
      message: string;
      severity?: "warning" | "error" | "critical";
      http_status?: number | null;
      error_code?: string | null;
      stack_excerpt?: string | null;
    },
    token?: string | null,
  ) =>
    request<{ accepted: boolean }>(
      "/api/v1/telemetry/client-error",
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  submitFeedback: (
    payload: {
      store_id?: string | null;
      household_id?: string | null;
      category: FeedbackCategory;
      rating?: number | null;
      message: string;
      page_path?: string | null;
      contact_info?: string | null;
    },
    token?: string | null,
  ) =>
    request<CustomerFeedbackEntry>(
      "/api/v1/feedback",
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  adminTransactions: (storeId: string, token: string, eventType?: string, limit = 100) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (eventType?.trim()) qs.set("event_type", eventType.trim());
    return request<TransactionLogEntry[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/transactions?${qs.toString()}`,
      {},
      token,
    );
  },
  adminErrorLogs: (
    storeId: string,
    token: string,
    opts?: { source?: "backend" | "frontend"; unresolvedOnly?: boolean; limit?: number },
  ) => {
    const qs = new URLSearchParams({ limit: String(opts?.limit ?? 100) });
    if (opts?.source) qs.set("source", opts.source);
    if (opts?.unresolvedOnly) qs.set("unresolved_only", "true");
    return request<AppErrorLogEntry[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/error-logs?${qs.toString()}`,
      {},
      token,
    );
  },
  resolveAdminErrorLog: (storeId: string, errorId: string, token: string, isResolved = true) =>
    request<AppErrorLogEntry>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/error-logs/${encodeURIComponent(errorId)}/resolve?is_resolved=${String(isResolved)}`,
      { method: "PATCH" },
      token,
    ),
  purgeAdminErrorLogs: (storeId: string, token: string, olderThanDays = 30) =>
    request<{ deleted: number }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/error-logs/purge?older_than_days=${olderThanDays}`,
      { method: "POST" },
      token,
    ),
  adminFeedback: (storeId: string, token: string, status?: FeedbackStatus | "", limit = 100) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (status) qs.set("status", status);
    return request<CustomerFeedbackEntry[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/feedback?${qs.toString()}`,
      {},
      token,
    );
  },
  updateAdminFeedback: (
    storeId: string,
    feedbackId: string,
    payload: {
      status?: FeedbackStatus;
      admin_note?: string | null;
      admin_reply?: string | null;
      send_notification?: boolean;
    },
    token: string,
  ) =>
    request<CustomerFeedbackEntry>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/feedback/${encodeURIComponent(feedbackId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  notifications: (token: string, limit = 40) =>
    request<NotificationEntry[]>(`/api/v1/notifications?limit=${limit}`, {}, token),
  markNotificationRead: (notificationId: string, token: string) =>
    request<{ updated: boolean }>(
      `/api/v1/notifications/${encodeURIComponent(notificationId)}/read`,
      { method: "POST" },
      token,
    ),
  markAllNotificationsRead: (token: string) =>
    request<{ updated: number }>("/api/v1/notifications/read-all", { method: "POST" }, token),
  myStoreOffers: (storeId: string, token: string) =>
    request<StoreOfferPromo[]>(`/api/v1/stores/${encodeURIComponent(storeId)}/my-offers`, {}, token),
  cancelCustomerOrder: (householdId: string, orderId: string, reason: string | null, token: string) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/households/${encodeURIComponent(householdId)}/orders/${encodeURIComponent(orderId)}/cancel`,
      { method: "POST", body: JSON.stringify({ reason }) },
      token,
    ),
  cancelStoreOrder: (storeId: string, orderId: string, reason: string | null, token: string) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/picker/orders/${encodeURIComponent(orderId)}/cancel`,
      { method: "POST", body: JSON.stringify({ reason }) },
      token,
    ),
  adminCustomers: (storeId: string, token: string, segment?: CustomerSegment | "") => {
    const qs = segment ? `?segment=${encodeURIComponent(segment)}` : "";
    return request<CustomerCrmSummary[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/customers${qs}`,
      {},
      token,
    );
  },
  sendAdminNotification: (
    storeId: string,
    payload: {
      target_user_id?: string | null;
      customer_segment?: CustomerSegment | null;
      title: string;
      body: string;
      notification_type?: string;
    },
    token: string,
  ) =>
    request<{ sent_count: number }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/notifications/send`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  adminPromoOffers: (storeId: string, token: string) =>
    request<StoreOfferPromo[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/offers-promo`,
      {},
      token,
    ),
  createAdminPromoOffer: (
    storeId: string,
    payload: {
      target_user_id?: string | null;
      customer_segment?: CustomerSegment | null;
      store_offer_id?: string | null;
      title_ar: string;
      discount_type: DiscountType;
      discount_value: string;
      min_order_egp?: string;
      max_uses_per_user?: number;
      valid_days?: number;
      notify_customers?: boolean;
    },
    token: string,
  ) =>
    request<StoreOfferPromo>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/offers-promo`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateAdminPromoOffer: (
    storeId: string,
    offerId: string,
    payload: { is_active?: boolean; title_ar?: string },
    token: string,
  ) =>
    request<StoreOfferPromo>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/offers-promo/${encodeURIComponent(offerId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  deleteAdminPromoOffer: (storeId: string, offerId: string, token: string) =>
    request<{ deleted: boolean }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/offers-promo/${encodeURIComponent(offerId)}`,
      { method: "DELETE" },
      token,
    ),
  adminAutomations: (storeId: string, token: string) =>
    request<OfferAutomation[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/automations`,
      {},
      token,
    ),
  createAdminAutomation: (
    storeId: string,
    payload: {
      name_ar: string;
      trigger_type: AutomationTrigger;
      trigger_threshold?: number;
      store_offer_id?: string | null;
      discount_type: DiscountType;
      discount_value: string;
      min_order_egp?: string;
      valid_days?: number;
      notif_title_ar: string;
      notif_body_ar: string;
      is_active?: boolean;
    },
    token: string,
  ) =>
    request<OfferAutomation>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/automations`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateAdminAutomation: (
    storeId: string,
    ruleId: string,
    payload: { is_active?: boolean },
    token: string,
  ) =>
    request<OfferAutomation>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/automations/${encodeURIComponent(ruleId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  deleteAdminAutomation: (storeId: string, ruleId: string, token: string) =>
    request<{ deleted: boolean }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/automations/${encodeURIComponent(ruleId)}`,
      { method: "DELETE" },
      token,
    ),
  confirmStoreOrder: (
    storeId: string,
    orderId: string,
    externalReference: string | null,
    token: string,
  ) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/picker/orders/${encodeURIComponent(orderId)}/confirm`,
      { method: "POST", body: JSON.stringify({ external_reference: externalReference }) },
      token,
    ),
  dispatchStoreOrder: (
    storeId: string,
    orderId: string,
    payload: { driver_name?: string | null; driver_phone?: string | null },
    token: string,
  ) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/picker/orders/${encodeURIComponent(orderId)}/dispatch`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  deliverStoreOrder: (storeId: string, orderId: string, token: string) =>
    request<{ order_id: string; status: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/picker/orders/${encodeURIComponent(orderId)}/deliver`,
      { method: "POST" },
      token,
    ),
  adminFinanceSummary: (storeId: string, days: number, token: string) =>
    request<StoreFinanceSummary>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/finance-summary?days=${days}`,
      {},
      token,
    ),
  adminExpenses: (storeId: string, token: string, days = 90) =>
    request<StoreExpense[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/expenses?days=${days}`,
      {},
      token,
    ),
  createAdminExpense: (
    storeId: string,
    payload: {
      category: ExpenseCategory;
      title: string;
      payee_name?: string | null;
      amount_egp: string;
      expense_date?: string | null;
      payment_method: ExpensePaymentMethod;
      notes?: string | null;
    },
    token: string,
  ) =>
    request<StoreExpense>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/expenses`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  deleteAdminExpense: (storeId: string, expenseId: string, token: string) =>
    request<{ deleted: boolean }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/expenses/${encodeURIComponent(expenseId)}`,
      { method: "DELETE" },
      token,
    ),
  adminPurchases: (storeId: string, token: string, days = 90) =>
    request<SupplierPurchase[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/purchases?days=${days}`,
      {},
      token,
    ),
  createAdminPurchase: (
    storeId: string,
    payload: {
      store_offer_id?: string | null;
      product_name_snapshot: string;
      supplier_name: string;
      invoice_number?: string | null;
      qty: number;
      unit_cost_egp: string;
      purchase_date?: string | null;
      expires_at?: string | null;
      payment_status: PurchasePaymentStatus;
      paid_amount_egp?: string | null;
      notes?: string | null;
    },
    token: string,
  ) =>
    request<SupplierPurchase>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/purchases`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  updateAdminPurchasePayment: (
    storeId: string,
    purchaseId: string,
    payload: { payment_status: PurchasePaymentStatus; paid_amount_egp: string },
    token: string,
  ) =>
    request<SupplierPurchase>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/purchases/${encodeURIComponent(purchaseId)}`,
      { method: "PATCH", body: JSON.stringify(payload) },
      token,
    ),
  bulkImportAdminProducts: (
    storeId: string,
    payload: { filename: string; content_base64: string; dry_run: boolean },
    token: string,
  ) =>
    request<BulkImportResult>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/admin/products/bulk-import`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  dispatchBoard: (storeId: string, token: string) =>
    request<DispatchBoard>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/dispatch/board`,
      {},
      token,
    ),
  dispatchDrivers: (storeId: string, token: string) =>
    request<DispatchDriver[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/dispatch/drivers`,
      {},
      token,
    ),
  assignDriver: (
    storeId: string,
    orderId: string,
    payload: { driver_id: string; dispatch_now: boolean; notes?: string | null },
    token: string,
  ) =>
    request<{ assignment_id: string; order_id: string; status: string; order_status: string; driver_name: string }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/dispatch/orders/${encodeURIComponent(orderId)}/assign`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  dispatchCodCustody: (storeId: string, token: string, status?: CodStatus | "") => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return request<CodCustodyEntry[]>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/dispatch/cod-custody${qs}`,
      {},
      token,
    );
  },
  settleCodCustody: (
    storeId: string,
    custodyId: string,
    payload: { settled_egp: string; notes?: string | null },
    token: string,
  ) =>
    request<CodCustodyEntry>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/dispatch/cod-custody/${encodeURIComponent(custodyId)}/settle`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  purgeLocationPings: (storeId: string, token: string) =>
    request<{ deleted: number }>(
      `/api/v1/stores/${encodeURIComponent(storeId)}/dispatch/pings/purge`,
      { method: "POST" },
      token,
    ),
  driverAssignments: (token: string) =>
    request<DriverAssignment[]>("/api/v1/driver/assignments", {}, token),
  driverStartRoute: (assignmentId: string, token: string) =>
    request<{ assignment_id: string; status: string; order_status: string }>(
      `/api/v1/driver/assignments/${encodeURIComponent(assignmentId)}/start`,
      { method: "POST" },
      token,
    ),
  driverPing: (
    assignmentId: string,
    payload: { lat: number; lng: number; accuracy_m?: number; heading_deg?: number; speed_mps?: number },
    token: string,
  ) =>
    request<{ id: string; order_id: string; assignment_id: string; lat: string; lng: string; recorded_at: string }>(
      `/api/v1/driver/assignments/${encodeURIComponent(assignmentId)}/ping`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  driverMarkArrived: (assignmentId: string, token: string) =>
    request<{ assignment_id: string; order_id: string; status: string; otp_expires_at: string }>(
      `/api/v1/driver/assignments/${encodeURIComponent(assignmentId)}/arrived`,
      { method: "POST" },
      token,
    ),
  driverCompleteDelivery: (
    assignmentId: string,
    payload: {
      pod_method: PodMethod;
      otp_code?: string | null;
      pod_photo_url?: string | null;
      collected_cod_egp?: string | null;
      notes?: string | null;
    },
    token: string,
  ) =>
    request<{ assignment_id: string; order_id: string; status: string }>(
      `/api/v1/driver/assignments/${encodeURIComponent(assignmentId)}/complete`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  driverFailDelivery: (
    assignmentId: string,
    payload: { reason: DeliveryFailureReason; notes?: string | null },
    token: string,
  ) =>
    request<{ assignment_id: string; order_id: string; status: string }>(
      `/api/v1/driver/assignments/${encodeURIComponent(assignmentId)}/fail`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  customerOrderTracking: (householdId: string, orderId: string, token: string) =>
    request<CustomerTracking>(
      `/api/v1/households/${encodeURIComponent(householdId)}/orders/${encodeURIComponent(orderId)}/tracking`,
      {},
      token,
    ),
  refreshCustomerOtp: (householdId: string, orderId: string, token: string) =>
    request<CustomerOtpRefresh>(
      `/api/v1/households/${encodeURIComponent(householdId)}/orders/${encodeURIComponent(orderId)}/otp/refresh`,
      { method: "POST" },
      token,
    ),
  // -------------------------------------------------------------------------
  // Omnichannel Store POS (/pos) & Admin System Recovery
  // -------------------------------------------------------------------------
  posActiveShift: (storeId: string, token: string) =>
    request<PosShift | null>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/shifts/active`,
      {},
      token,
    ),
  posOpenShift: (
    storeId: string,
    payload: { opening_float_egp: string; notes?: string | null },
    token: string,
  ) =>
    request<PosShift>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/shifts/open`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  posShifts: (storeId: string, token: string, limit = 25) =>
    request<PosShift[]>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/shifts?limit=${limit}`,
      {},
      token,
    ),
  posRecordCashMovement: (
    storeId: string,
    shiftId: string,
    payload: { movement_type: "paid_in" | "paid_out"; amount_egp: string; reason: string },
    token: string,
  ) =>
    request<PosCashMovement>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/shifts/${encodeURIComponent(shiftId)}/cash-movements`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  posCloseShift: (
    storeId: string,
    shiftId: string,
    payload: { counted_cash_egp: string; notes?: string | null },
    token: string,
  ) =>
    request<PosShift>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/shifts/${encodeURIComponent(shiftId)}/close`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  posCatalog: (
    storeId: string,
    token: string,
    opts?: { q?: string; barcode?: string; limit?: number },
  ) => {
    const sp = new URLSearchParams();
    if (opts?.q) sp.set("q", opts.q);
    if (opts?.barcode) sp.set("barcode", opts.barcode);
    if (opts?.limit) sp.set("limit", String(opts.limit));
    const qs = sp.toString();
    return request<PosCatalogItem[]>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/catalog${qs ? `?${qs}` : ""}`,
      {},
      token,
    );
  },
  posCreateSale: (
    storeId: string,
    payload: {
      shift_id: string;
      items: Array<{ store_offer_id: string; qty: string; item_discount_egp?: string }>;
      discount_egp?: string;
      payment_method: PosPaymentMethod;
      cash_paid_egp?: string;
      card_paid_egp?: string;
      instapay_paid_egp?: string;
      tendered_cash_egp?: string | null;
      payment_reference?: string | null;
      customer_query?: string | null;
      notes?: string | null;
    },
    token: string,
  ) =>
    request<PosSale>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/sales`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  posSales: (storeId: string, token: string, q?: string, limit = 30) => {
    const sp = new URLSearchParams({ limit: String(limit) });
    if (q) sp.set("q", q);
    return request<PosSale[]>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/sales?${sp.toString()}`,
      {},
      token,
    );
  },
  posCreateReturn: (
    storeId: string,
    saleId: string,
    payload: {
      sale_item_id: string;
      shift_id?: string | null;
      qty: string;
      disposition: "return_to_stock" | "return_to_waste";
      refund_method: "cash" | "card" | "instapay" | "wallet";
      reason: string;
    },
    token: string,
  ) =>
    request<PosReturnResult>(
      `/api/v1/pos/${encodeURIComponent(storeId)}/sales/${encodeURIComponent(saleId)}/returns`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
  myPosReceipts: (token: string, limit = 25) =>
    request<PosSale[]>(`/api/v1/pos/my-receipts?limit=${limit}`, {}, token),
  adminSystemStatus: (storeId: string, token: string) =>
    request<SystemStatus>(
      `/api/v1/admin/stores/${encodeURIComponent(storeId)}/system/status`,
      {},
      token,
    ),
  adminSystemRestart: (
    storeId: string,
    payload: {
      action: SystemRestartAction;
      reason?: string | null;
      confirm_phrase?: string | null;
      maintenance_mode?: boolean | null;
      maintenance_message_ar?: string | null;
      maintenance_message_en?: string | null;
    },
    token: string,
  ) =>
    request<SystemRestartResult>(
      `/api/v1/admin/stores/${encodeURIComponent(storeId)}/system/restart`,
      { method: "POST", body: JSON.stringify(payload) },
      token,
    ),
};

export type AssignmentStatus =
  | "assigned"
  | "en_route"
  | "arrived_at_door"
  | "delivered"
  | "delivery_failed"
  | "reassigned";
export type PodMethod = "otp" | "photo_doorstep" | "photo_doorman";
export type CodStatus = "pending_collection" | "collected_by_driver" | "settled" | "shortage_open";
export type DeliveryFailureReason =
  | "customer_unreachable"
  | "wrong_address"
  | "customer_refused"
  | "cash_unavailable"
  | "damaged_in_transit"
  | "other";

export interface DispatchDriver {
  user_id: string;
  full_name: string;
  phone: string | null;
  role_template: StaffRoleTemplate;
  active_assignments_count: number;
  open_cod_egp: string;
  last_lat: string | null;
  last_lng: string | null;
  last_ping_at: string | null;
}

export interface OrderSla {
  apt_minutes: number | null;
  adt_minutes: number | null;
  sla_pick_minutes: number;
  sla_delivery_minutes: number;
  pick_breached: boolean;
  delivery_breached: boolean;
  sla_state: "on_track" | "warning" | "breached" | "completed";
}

export interface DispatchBoardOrder {
  id: string;
  order_number: string;
  store_id: string;
  status: OrderStatus;
  payment_method: PaymentMethod;
  payable_total_egp: string;
  district: string | null;
  street: string | null;
  building: string | null;
  phone: string | null;
  customer_lat: string | null;
  customer_lng: string | null;
  packed_at: string | null;
  dispatched_at: string | null;
  arrived_at_door_at: string | null;
  delivered_at: string | null;
  delivery_failed_at: string | null;
  delivery_failure_reason: string | null;
  driver_id: string | null;
  driver_name: string | null;
  driver_phone: string | null;
  assignment_id: string | null;
  assignment_status: AssignmentStatus | null;
  last_driver_lat: string | null;
  last_driver_lng: string | null;
  last_driver_ping_at: string | null;
  sla: OrderSla;
  created_at: string;
}

export interface DispatchBoard {
  store_id: string;
  store_name_ar: string;
  store_lat: string;
  store_lng: string;
  sla_pick_minutes: number;
  sla_delivery_minutes: number;
  open_cod_total_egp: string;
  sla_breach_count: number;
  drivers: DispatchDriver[];
  orders: DispatchBoardOrder[];
}

export interface DriverAssignment {
  id: string;
  store_id: string;
  order_id: string;
  order_number: string;
  order_status: OrderStatus;
  payment_method: PaymentMethod;
  payable_total_egp: string;
  status: AssignmentStatus;
  assigned_at: string;
  en_route_at: string | null;
  arrived_at_door_at: string | null;
  completed_at: string | null;
  otp_expires_at: string | null;
  otp_attempts: number;
  pod_method: PodMethod | null;
  failure_reason: string | null;
  district: string | null;
  street: string | null;
  building: string | null;
  floor: string | null;
  apartment: string | null;
  landmark: string | null;
  phone: string | null;
  customer_lat: string | null;
  customer_lng: string | null;
  google_maps_url: string;
  items_count: number;
}

export interface CodCustodyEntry {
  id: string;
  store_id: string;
  order_id: string;
  order_number: string;
  assignment_id: string | null;
  driver_id: string;
  driver_name: string;
  expected_cod_egp: string;
  collected_cod_egp: string;
  settled_egp: string;
  shortage_egp: string;
  status: CodStatus;
  collected_at: string | null;
  settled_at: string | null;
  notes: string | null;
  created_at: string;
}

export interface CustomerTracking {
  order_id: string;
  order_number: string;
  order_status: OrderStatus;
  assignment_status: AssignmentStatus | null;
  driver_name: string | null;
  driver_phone: string | null;
  store_lat: string | null;
  store_lng: string | null;
  customer_lat: string | null;
  customer_lng: string | null;
  live_tracking_active: boolean;
  driver_lat: string | null;
  driver_lng: string | null;
  driver_ping_at: string | null;
  arrived_at_door_at: string | null;
  delivered_at: string | null;
  delivery_failed_at: string | null;
  delivery_failure_reason: string | null;
  otp_expires_at: string | null;
  otp_attempts: number;
  realtime_channel: string | null;
}

export interface CustomerOtpRefresh {
  order_id: string;
  otp_code: string;
  expires_at: string;
  attempts_remaining: number;
}

export type PosPaymentMethod = "cash" | "card" | "instapay" | "wallet" | "split";
export type SystemRestartAction = "soft_recovery" | "force_client_reload" | "hard_redeploy";

export interface PosCashMovement {
  id: string;
  shift_id: string;
  store_id: string;
  movement_type: "paid_in" | "paid_out";
  amount_egp: string;
  reason: string;
  actor_id: string;
  created_at: string;
}

export interface PosShift {
  id: string;
  store_id: string;
  cashier_id: string;
  cashier_name: string;
  status: "open" | "closed";
  opening_float_egp: string;
  expected_cash_egp: string | null;
  counted_cash_egp: string | null;
  variance_egp: string | null;
  cash_sales_egp: string;
  card_sales_egp: string;
  instapay_sales_egp: string;
  cash_refunds_egp: string;
  paid_in_egp: string;
  paid_out_egp: string;
  sales_count: number;
  notes: string | null;
  opened_at: string;
  closed_at: string | null;
  closed_by: string | null;
}

export interface PosCatalogItem {
  store_offer_id: string;
  product_id: string;
  name_ar: string;
  name_en: string | null;
  brand: string | null;
  barcode: string | null;
  image_url: string | null;
  price_egp: string;
  sellable_qty: number;
  package_quantity: string | null;
  package_unit: string | null;
}

export interface PosSaleItem {
  id: string;
  sale_id: string;
  store_offer_id: string;
  product_id: string;
  product_name_ar: string;
  product_name_en: string | null;
  barcode: string | null;
  qty: string;
  unit_price_egp: string;
  item_discount_egp: string;
  line_total_egp: string;
  returned_qty: string;
}

export interface PosSale {
  id: string;
  store_id: string;
  shift_id: string;
  receipt_number: string;
  cashier_id: string;
  cashier_name: string;
  customer_id: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  status: "completed" | "partially_refunded" | "refunded";
  payment_method: PosPaymentMethod;
  gross_sales_egp: string;
  discount_egp: string;
  net_sales_egp: string;
  cash_paid_egp: string;
  card_paid_egp: string;
  instapay_paid_egp: string;
  tendered_cash_egp: string;
  change_due_egp: string;
  payment_reference: string | null;
  notes: string | null;
  created_at: string;
  items: PosSaleItem[];
}

export interface PosReturnResult {
  id: string;
  store_id: string;
  sale_id: string;
  sale_item_id: string;
  shift_id: string | null;
  qty: string;
  disposition: "return_to_stock" | "return_to_waste";
  refund_method: "cash" | "card" | "instapay" | "wallet";
  sales_adjustment_egp: string;
  cogs_reversal_egp: string;
  reason: string;
  actor_id: string;
  sale_status: "completed" | "partially_refunded" | "refunded";
  created_at: string;
}

export interface SystemStatus {
  store_id: string;
  db_ok: boolean;
  db_latency_ms: number;
  pool_size: number;
  pool_available: number;
  client_app_version: number;
  maintenance_mode: boolean;
  maintenance_message_ar: string | null;
  maintenance_message_en: string | null;
  last_system_restart_at: string | null;
  open_pos_shifts: number;
  vercel_deploy_hook_configured: boolean;
  server_time_utc: string;
}

export interface SystemRestartResult {
  action: SystemRestartAction;
  ok: boolean;
  message_ar: string;
  message_en: string;
  client_app_version: number;
  maintenance_mode: boolean;
  released_reservations: number;
  cleared_rate_limit_keys: number;
  redeploy_triggered: boolean;
  pool_reinitialized: boolean;
  performed_at: string;
}
