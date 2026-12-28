const configuredApiUrl = (
  (import.meta.env.VITE_API_URL as string | undefined) ||
  (import.meta.env.VITE_API_BASE_URL as string | undefined)
)
  ?.trim()
  .replace(/\/$/, "");

export const API_URL: string =
  configuredApiUrl ||
  (import.meta.env.PROD
    ? "https://foodwise-djb1.onrender.com"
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
export type OrderStatus = "pending" | "confirmed" | "picking" | "packed" | "cancelled";

export interface PublicStore {
  id: string;
  name_ar: string;
  name_en: string | null;
  delivery_fee_egp: string;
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
};
