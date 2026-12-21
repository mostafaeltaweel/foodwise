# FoodWise AI — Domain Model & Architectural Specification

> **Status:** v1.2 (Audited & Hardened — Pre-SQL Contract Ready)
> **Source Constitution:** [AGENTS.md](file:///d:/Antigravity/FoodWise%20AI/AGENTS.md)
> **Purpose:** Authoritative business logic, entity relationships, invariants, safety rules, financial semantics, and security matrix governing all subsequent SQL migrations (`database/migrations/0001..0004`), FastAPI services, ETL pipelines, and the React RTL PWA.

---

## 1. Bounded Contexts & 4-Layer Competitive Moat

FoodWise AI unites four customer-to-store layers into one **Modular Monolith** organized across three **Bounded Contexts** so that canonical food truth, household kitchen intelligence, and store commerce evolve safely without coupling or leaking secrets.

```mermaid
flowchart LR
    subgraph MOAT["4-Layer Competitive Moat"]
        L1["1. Home Inventory"] --> L2["2. AI Meal Planning"]
        L2 --> L3["3. Smart Shopping"]
        L3 --> L4["4. Store Fulfillment"]
    end

    subgraph BC["Three Bounded Contexts"]
        C1["Context 1: Canonical Food Knowledge & ETL\n(Ingredients, Units, EU-14 Dual Allergens,\nProducts, Nutrition, FoodKeeper, Prices, Recipes)"]
        C2["Context 2: Household Intelligence - B2C\n(Profiles, Households, Preferences vs. Safety,\nHome Batches, Interactions, Meal Plans, Lists)"]
        C3["Context 3: Store Commerce, Ops & BI - B2B2C\n(Stores, RBAC, Store Offers & Batches, Reservations,\nOrders, Refunds, Waste, Dispatch, GPS, Cash Custody)"]
    end

    C1 -->|"Canonical IDs, Nutrition, Allergens, Recipes"| C2
    C1 -->|"SKU Metadata, Allergens, Ref Prices"| C3
    C2 -->|"Missing Ingredients -> Pack Demand"| C3
    C3 -->|"Live Availability, Pack Prices, Delivery State"| C2
```

### Versioned Milestone Migration Mapping (No Speculative Unused Tables)

Tables are introduced strictly via backward-compatible SQL migrations when their milestone begins:

| Migration | Milestone | Scope Introduced |
| :--- | :--- | :--- |
| `0001_mvp1a.sql` | **MVP 1A** | Pure Customer Auth, Households, Home Inventory Batches (Derived Expiry), FoodKeeper Rules, Unified `data_sources` Lineage Registry, EU-14 `allergens` reference table, Canonical Ingredients/Aliases/Verified Unit Conversions, Products (Barcode/OFF), Price History |
| `0002_mvp1b.sql` | **MVP 1B** | Dual-Level `ingredient_allergens` & `product_allergens`, `product_nutrition` (`raw`/`cooked`), `product_ingredient_matches`, `recipes` + `recipe_ingredients` (`pgvector` + FTS), `user_recipe_interactions`, `evaluation_results`; attaches `consumption_logs.recipe_id` FK |
| `0003_mvp1c.sql` | **MVP 1C** | `meal_plans`/`meal_plan_items`, `shopping_lists`/`shopping_list_items`, `stores`, `store_settings`, `staff_memberships`, `store_offers`, `store_inventory_batches`, `inventory_reservations`, `waste_logs`, `offers`, `customer_addresses`, `carts`/`cart_items`, `orders`/`order_items`, `order_item_batch_allocations`, `refund_adjustment_ledger`, `audit_logs`, `transactions_log`, `notifications`, `push_subscriptions`, BI views (`v_public_store_offers`, `v_customer_order_items`, `v_sku_margin_health`, `v_daily_profit_summary`); attaches `product_prices.store_id` FK |
| `0004_mvp1d.sql` | **MVP 1D** | `delivery_assignments`, `driver_location_pings` (TTL checkpoints), `driver_cash_custody`, Private Realtime Channel authorization policies on `realtime.messages` |
| `Phase 2` | **ML Scale** | Time-series forecast tables/feature views, Colab RecSys model registry, multi-store SaaS tenant billing, Paymob/Fawry payment ledger |

---

## 2. Complete Entity Catalog

> **Numeric Standard:** All monetary fields use `NUMERIC(12,2)` (Python `Decimal`, EGP default currency). All quantities/weights use `NUMERIC(10,3)` or `NUMERIC(10,2)`. All timestamps use `TIMESTAMPTZ` (UTC stored, rendered `Africa/Cairo`). Primary keys use `UUID DEFAULT gen_random_uuid()` unless natural codes are specified.

### 2.1 Context 1 — Canonical Food Knowledge & ETL

| Entity | Migration | Key Columns & Types | Constraints / Invariants |
| :--- | :--- | :--- | :--- |
| **`data_sources`** | `0001` | `id UUID PK`, `source_name TEXT`, `source_url TEXT`, `license TEXT`, `retrieved_at TIMESTAMPTZ`, `source_version TEXT`, `checksum TEXT`, `verification_status TEXT` (`verified`/`experimental`/`needs_review`/`deprecated`), `notes TEXT` | `UNIQUE (source_name, source_version)`; unified provenance registry referenced by products, recipes, nutrition, storage rules, allergens, and price observations |
| **`ingredients`** | `0001` | `id UUID PK`, `slug TEXT UNIQUE`, `name_en TEXT`, `name_ar TEXT`, `category TEXT`, `canonical_unit TEXT` (`g`/`ml`/`pcs`), `is_perishable BOOLEAN`, `default_storage TEXT` (`fridge`/`freezer`/`pantry`), `is_active BOOLEAN` | `canonical_unit IN ('g','ml','pcs')`; sole canonical bridge between recipes, home pantry, and store SKUs |
| **`ingredient_aliases`** | `0001` | `id UUID PK`, `ingredient_id UUID FK`, `alias TEXT`, `lang TEXT` (`ar`/`en`/`arz`), `source TEXT`, `is_verified BOOLEAN` | `UNIQUE (lower(alias), lang)`; resolves *"صدور فراخ"*, *"صدور دجاج"*, and *"Chicken Breast"* to one `ingredient_id` |
| **`unit_conversions`** | `0001` | `id UUID PK`, `ingredient_id UUID FK NULL`, `from_unit TEXT`, `to_canonical_unit TEXT`, `factor NUMERIC(12,4)`, `is_verified BOOLEAN DEFAULT false`, `notes TEXT` | `factor > 0`; `ingredient_id IS NULL` for universal SI conversions (`kg→g`, `l→ml`), **mandatory ingredient-specific rows** for household measures (`1 cup flour → g` ≠ `1 cup milk → ml`); automated math executes **ONLY when `is_verified = true`** — missing/unverified conversion blocks calculation (**never guessed by Gemini**) |
| **`products`** | `0001` | `id UUID PK`, `barcode TEXT UNIQUE NULL`, `name_ar TEXT`, `name_en TEXT`, `brand TEXT`, `category TEXT`, `pack_size_value NUMERIC(10,2)`, `pack_size_unit TEXT` (`g`/`ml`/`pcs`), `pack_size_canonical_g_ml NUMERIC(10,2)`, `is_perishable BOOLEAN`, `image_url TEXT`, `data_source_id UUID FK data_sources`, `data_source TEXT` (`off`/`manual`/`local_store`), `source_url TEXT`, `is_estimated BOOLEAN`, `is_verified BOOLEAN`, `updated_at TIMESTAMPTZ` | `pack_size_value > 0`; barcode lookup fallback from Open Food Facts sets `is_estimated=true, is_verified=false` (never auto-priced) |
| **`food_storage_rules`** | `0001` | `id UUID PK`, `ingredient_id UUID FK NULL`, `food_category TEXT`, `storage_location TEXT` (`fridge`/`freezer`/`pantry`), `opened_state TEXT` (`unopened`/`opened`), `cooked_state TEXT` (`raw`/`cooked`/`as_sold`), `recommended_min_days INT`, `recommended_max_days INT`, `guidance_note TEXT`, `data_source_id UUID FK data_sources`, `source TEXT` (`usda_foodkeeper`), `source_url TEXT` | `recommended_max_days >= recommended_min_days >= 0`; **guidance only — never overrides printed `Use By` dates** |
| **`product_prices`** | `0001` | `id UUID PK`, `product_id UUID FK`, `store_id UUID NULL` (FK attached in `0003_mvp1c`), `price NUMERIC(12,2)`, `currency CHAR(3) DEFAULT 'EGP'`, `package_quantity NUMERIC(10,2)`, `unit TEXT`, `price_per_100_base NUMERIC(12,4)` (computed), `observed_at TIMESTAMPTZ`, `data_source_id UUID FK data_sources`, `source TEXT` (`open_prices`/`manual_store`/`user_reported`/`admin`), `submitted_by UUID NULL`, `is_verified BOOLEAN` | `price > 0`, `package_quantity > 0`; append-only price observation history — never overwrite past observations |
| **`allergens`** | `0001` | `code TEXT PK` (EU-14 enum: `gluten`, `crustaceans`, `eggs`, `fish`, `peanuts`, `soybeans`, `milk`, `tree_nuts`, `celery`, `mustard`, `sesame`, `sulphites`, `lupin`, `molluscs`), `name_ar TEXT`, `name_en TEXT` | Seeded EU-14 taxonomy in `0001_mvp1a` so `user_dietary_constraints.allergen_code` enforces a real FK from Day 1 |
| **`ingredient_allergens`** | `0002` | `ingredient_id UUID FK`, `allergen_code TEXT FK`, `relation_type TEXT` (`contains`/`may_contain`/`free_of`), `data_source_id UUID FK data_sources`, `source TEXT`, `is_verified BOOLEAN DEFAULT false`, `verified_at TIMESTAMPTZ` | `PK (ingredient_id, allergen_code)`; e.g. `tahini → sesame (contains)` |
| **`product_allergens`** | `0002` | `product_id UUID FK`, `allergen_code TEXT FK`, `relation_type TEXT` (`contains`/`may_contain`/`free_of`), `data_source_id UUID FK data_sources`, `source TEXT` (`label_scan`/`off`/`manufacturer`/`admin`), `is_verified BOOLEAN DEFAULT false`, `verified_at TIMESTAMPTZ`, `notes TEXT` | `PK (product_id, allergen_code)`; captures factory cross-contact (*"may contain traces of peanuts"*); evaluated under 5-state Fail-Closed classification |
| **`product_nutrition`** | `0002` | `id UUID PK`, `product_id UUID FK NULL`, `ingredient_id UUID FK NULL`, `state TEXT` (`raw`/`cooked`/`as_sold`), `calories_100g NUMERIC(8,2)`, `protein_100g NUMERIC(8,2)`, `carbs_100g NUMERIC(8,2)`, `fat_100g NUMERIC(8,2)`, `sugar_100g NUMERIC(8,2)`, `fiber_100g NUMERIC(8,2)`, `sodium_mg_100g NUMERIC(8,2)`, `nutri_score TEXT`, `data_source_id UUID FK data_sources`, `source TEXT` (`usda_fdc`/`off`/`egypt_hf_audited`), `source_url TEXT`, `is_estimated BOOLEAN`, `is_verified BOOLEAN` | `CHECK (product_id IS NOT NULL OR ingredient_id IS NOT NULL)`; `UNIQUE` per `(product_id, state)` or `(ingredient_id, state)` — **never mix raw and cooked weights** |
| **`product_ingredient_matches`** | `0002` | `id UUID PK`, `product_id UUID FK`, `ingredient_id UUID FK`, `match_confidence NUMERIC(4,3)` (`0..1`), `is_primary BOOLEAN`, `is_verified BOOLEAN`, `equivalence_group TEXT` | `UNIQUE (product_id, ingredient_id)`; enables exact Ingredient-to-SKU mapping and equivalence checks during substitution |
| **`recipes`** | `0002` | `id UUID PK`, `slug TEXT UNIQUE`, `title_ar TEXT`, `title_en TEXT`, `cuisine TEXT`, `servings INT`, `prep_time_min INT`, `cook_time_min INT`, `instructions_ar TEXT`, `instructions_en TEXT`, `tags TEXT[]`, `data_source_id UUID FK data_sources`, `source TEXT` (`recipenlg`/`egyptian_reviewed`/`food_com`), `source_url TEXT`, `license_status TEXT`, `youtube_query TEXT`, `fts_vector tsvector` (GIN), `embedding vector(768)` (HNSW cosine), `is_verified BOOLEAN` | `servings > 0`; `source_url` mandatory for RAG citation; unverified external recipes never served as safe |
| **`recipe_ingredients`** | `0002` | `id UUID PK`, `recipe_id UUID FK`, `ingredient_id UUID FK`, `quantity NUMERIC(10,3)`, `unit TEXT`, `canonical_qty NUMERIC(10,3)`, `canonical_unit TEXT` (`g`/`ml`/`pcs`), `preparation_state TEXT` (`raw`/`cooked`), `is_optional BOOLEAN DEFAULT false`, `display_note TEXT` | `quantity > 0`, `canonical_qty > 0`; links recipe strictly to structured `ingredients` (never free-text only) |

### 2.2 Context 2 — Customer-First Household Intelligence (B2C)

| Entity | Migration | Key Columns & Types | Constraints / Invariants |
| :--- | :--- | :--- | :--- |
| **`profiles`** | `0001` | `id UUID PK` (FK `auth.users`), `full_name TEXT`, `phone TEXT`, `customer_segment TEXT` (`new`/`vip`/`occasional`/`at_risk`), `preferred_lang TEXT DEFAULT 'ar'`, `created_at TIMESTAMPTZ` | 1:1 with `auth.users`; NO privilege flags trusted from client-editable profile columns |
| **`households`** | `0001` | `id UUID PK`, `name TEXT`, `household_size INT DEFAULT 1`, `default_budget_egp NUMERIC(12,2) NULL`, `created_by UUID FK profiles`, `created_at TIMESTAMPTZ` | `household_size >= 1`; strict tenant boundary for pantry, meal plans, shopping lists, and dietary rules |
| **`household_memberships`** | `0001` | `household_id UUID FK`, `user_id UUID FK`, `role TEXT` (`household_owner`/`household_member`), `status TEXT` (`active`/`invited`/`removed`), `joined_at TIMESTAMPTZ` | `PK (household_id, user_id)`; every household MUST maintain at least 1 active `household_owner` |
| **`user_memory`** | `0001` | `id UUID PK`, `household_id UUID FK`, `user_id UUID FK NULL`, `preferred_cuisines TEXT[]`, `disliked_ingredients UUID[]`, `max_prep_time_min INT`, `skill_level TEXT`, `notes TEXT`, `updated_at TIMESTAMPTZ` | **Preferences ONLY** — never stores allergen or medical safety rules; personalization cannot override `user_dietary_constraints` |
| **`user_dietary_constraints`** | `0001` | `id UUID PK`, `household_id UUID FK`, `member_user_id UUID NULL FK profiles`, `constraint_type TEXT` (`allergen`/`diet`), `allergen_code TEXT NULL FK allergens(code)` (enforced from `0001_mvp1a`), `diet_code TEXT NULL` (`lactose_free`/`gluten_free`/`vegan`/`vegetarian`/`low_sugar`/`halal`/`diabetic_friendly`), `severity TEXT` (`strict`/`avoid`), `created_by UUID FK profiles` | Only `household_owner` may insert/update/delete; `CHECK` ensures `allergen_code` populated iff `constraint_type='allergen'` |
| **`user_inventory`** | `0001` | `id UUID PK`, `household_id UUID FK`, `ingredient_id UUID FK`, `product_id UUID NULL FK`, `quantity NUMERIC(10,3)`, `unit TEXT`, `canonical_qty NUMERIC(10,3)`, `canonical_unit TEXT`, `purchased_at DATE NULL`, `expires_at DATE NULL`, `storage_location TEXT` (`fridge`/`freezer`/`pantry`), `opened_at TIMESTAMPTZ NULL`, `identity_confidence TEXT` (`confirmed`/`barcode_matched`/`receipt_ocr`/`manual`), `verification_status TEXT` (`unverified`/`user_confirmed`), `source TEXT` (`barcode`/`manual`/`receipt`/`store_order`), `updated_at TIMESTAMPTZ` | `quantity >= 0`; **NO stored `expiry_state` column** (avoids stale `'valid'` rows overnight) — status is **derived dynamically** via `fn_derive_expiry_status(expires_at, verification_status, opened_at, storage_location)` against `Africa/Cairo` `CURRENT_DATE`; barcode scan sets `identity_confidence='barcode_matched'`, NEVER confirms expiry; FEFO orders `opened_at ASC NULLS LAST, expires_at ASC NULLS LAST` |
| **`consumption_logs`** | `0001` | `id UUID PK`, `household_id UUID FK`, `inventory_batch_id UUID FK user_inventory`, `ingredient_id UUID FK`, `recipe_id UUID NULL` (FK attached in `0002_mvp1b`), `event_type TEXT` (`cooked`/`consumed_raw`/`wasted_expired`/`wasted_spoiled`/`adjusted`), `qty_deducted NUMERIC(10,3)`, `canonical_unit TEXT`, `is_confirmed BOOLEAN DEFAULT true`, `estimated_value_egp NUMERIC(12,2) NULL`, `logged_by UUID FK profiles`, `logged_at TIMESTAMPTZ` | `qty_deducted > 0`; cooking deductions execute ONLY after explicit user confirmation (`is_confirmed=true`); distinguishes *confirmed* vs *estimated* household waste/savings |
| **`user_recipe_interactions`** | `0002` | `id UUID PK`, `household_id UUID FK`, `user_id UUID FK`, `recipe_id UUID FK`, `event_type TEXT` (`view`/`save`/`cook`/`skip`/`dislike`), `context_json JSONB`, `created_at TIMESTAMPTZ` | Immutable event log feeding MVP content-based scoring and Phase 2 Colab RecSys (`Recall@K`, `NDCG@K`, `Coverage`, `Diversity`) |
| **`evaluation_results`** | `0002` | `id UUID PK`, `run_id TEXT`, `case_id TEXT`, `category TEXT`, `passed BOOLEAN`, `latency_ms INT`, `details_json JSONB`, `executed_at TIMESTAMPTZ` | Tracks automated `backend/tests/evals.py` regression history |
| **`meal_plans`** | `0003` | `id UUID PK`, `household_id UUID FK`, `created_by UUID FK`, `title TEXT`, `target_scope TEXT DEFAULT 'whole_household'` (`whole_household`/`selected_members`), `target_member_ids UUID[] NULL`, `budget_egp NUMERIC(12,2) NULL`, `household_size INT`, `start_date DATE`, `end_date DATE`, `estimated_pack_cost_egp NUMERIC(12,2)`, `estimated_consumption_cost_egp NUMERIC(12,2)`, `status TEXT` (`draft`/`active`/`completed`/`archived`) | All totals computed deterministically in Python `Decimal`; enforces **UNION** of safety constraints across all targeted members |
| **`meal_plan_items`** | `0003` | `id UUID PK`, `meal_plan_id UUID FK`, `recipe_id UUID FK`, `planned_date DATE`, `meal_type TEXT` (`breakfast`/`lunch`/`dinner`/`snack`), `servings INT`, `is_cooked BOOLEAN DEFAULT false`, `explanation_ar TEXT`, `source_urls TEXT[]` | Grounded exclusively to verified `recipes.id` |
| **`shopping_lists`** | `0003` | `id UUID PK`, `household_id UUID FK`, `meal_plan_id UUID NULL FK`, `title TEXT`, `budget_egp NUMERIC(12,2) NULL`, `total_pack_cost_egp NUMERIC(12,2)`, `budget_exceeded BOOLEAN`, `status TEXT` (`open`/`converted_to_cart`/`archived`) | Budget checked against `total_pack_cost_egp` (actual pack purchase cost), never consumption cost |
| **`shopping_list_items`** | `0003` | `id UUID PK`, `shopping_list_id UUID FK`, `ingredient_id UUID FK`, `required_canonical_qty NUMERIC(10,3)`, `available_home_qty NUMERIC(10,3)`, `missing_canonical_qty NUMERIC(10,3)`, `canonical_unit TEXT`, `selected_product_id UUID NULL FK`, `selected_store_offer_id UUID NULL FK`, `packs_to_buy INT`, `unit_pack_price_egp NUMERIC(12,2)`, `line_pack_cost_egp NUMERIC(12,2)`, `line_consumption_cost_egp NUMERIC(12,2)`, `is_checked BOOLEAN` | `missing_canonical_qty = GREATEST(0, required - available_home)` |

### 2.3 Context 3 — Store Commerce, Fulfillment, Logistics & Profit BI (B2B2C)

| Entity | Migration | Key Columns & Types | Constraints / Invariants |
| :--- | :--- | :--- | :--- |
| **`stores`** | `0003` | `id UUID PK`, `slug TEXT UNIQUE`, `name_ar TEXT`, `name_en TEXT`, `lat NUMERIC(9,6)`, `lng NUMERIC(9,6)`, `delivery_radius_km NUMERIC(5,2)`, `is_active BOOLEAN` | Single flagship store seeded first; `store_id` on every tenant-scoped table |
| **`store_settings`** | `0003` | `store_id UUID PK FK stores`, `min_margin_pct NUMERIC(5,2) DEFAULT 10.00`, `default_actual_delivery_cost_egp NUMERIC(12,2)`, `customer_delivery_fee_egp NUMERIC(12,2)`, `monthly_fixed_overhead_egp NUMERIC(12,2) DEFAULT 0.00`, `sla_pick_minutes INT DEFAULT 10`, `sla_delivery_minutes INT DEFAULT 35`, `reservation_ttl_minutes INT DEFAULT 15`, `gps_retention_hours INT DEFAULT 24`, `updated_at TIMESTAMPTZ` | Admin-only read/write via RLS |
| **`staff_memberships`** | `0003` | `id UUID PK`, `store_id UUID FK`, `user_id UUID FK profiles`, `role_template TEXT` (`store_admin`/`dispatch_manager`/`picker_packer`/`delivery_driver`/`catalog_pricing_manager`), `permissions_override JSONB DEFAULT '{}'::jsonb`, `is_active BOOLEAN DEFAULT true`, `created_by UUID FK profiles`, `updated_at TIMESTAMPTZ` | `UNIQUE (store_id, user_id)`; **Permission Allowlist + No-Escalation Guard** enforced in FastAPI service AND SQL trigger/check |
| **`store_offers`** | `0003` | `id UUID PK`, `store_id UUID FK`, `product_id UUID FK`, `price_egp NUMERIC(12,2)`, **`cost_price_egp NUMERIC(12,2)`**, `on_hand_qty INT`, `reserved_qty INT DEFAULT 0`, `available_qty INT GENERATED ALWAYS AS (on_hand_qty - reserved_qty) STORED`, `min_margin_pct NUMERIC(5,2) NULL`, `markdown_pct NUMERIC(5,2) DEFAULT 0.00`, `is_active BOOLEAN`, `last_updated TIMESTAMPTZ` | `UNIQUE (store_id, product_id)`; `CHECK (on_hand_qty >= reserved_qty AND reserved_qty >= 0)`; `available_qty` is an **internal physical balance only** (may include un-disposed expired batches) — NEVER exposed directly to customers; `cost_price_egp` protected by column-level `REVOKE SELECT` + view `v_public_store_offers` |
| **`store_inventory_batches`** | `0003` | `id UUID PK`, `store_id UUID FK`, `store_offer_id UUID FK`, `lot_code TEXT`, `on_hand_qty INT`, `expires_at DATE NULL`, `verification_status TEXT` (`verified`/`unverified`), `unit_cost_egp NUMERIC(12,2)`, `received_at TIMESTAMPTZ`, `is_near_expiry_flagged BOOLEAN` | `on_hand_qty >= 0`; **NO stored `expiry_state` column** — effective sellability derived dynamically as `verification_status = 'verified' AND expires_at IS NOT NULL AND expires_at >= (CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date` |
| **`inventory_reservations`** | `0003` | `id UUID PK`, `store_id UUID FK`, `store_offer_id UUID FK`, `order_id UUID FK`, `order_item_id UUID FK`, `qty INT`, `status TEXT` (`reserved`/`committed`/`released`/`expired`), `expires_at TIMESTAMPTZ`, `created_at TIMESTAMPTZ`, `resolved_at TIMESTAMPTZ NULL` | `qty > 0`; transitions strictly inside ACID transactions; 1:N batch bindings stored in `order_item_batch_allocations` |
| **`waste_logs`** | `0003` | `id UUID PK`, `store_id UUID FK`, `store_offer_id UUID FK`, `batch_id UUID NULL FK`, `order_id UUID NULL FK`, `qty INT`, `unit_cost_egp NUMERIC(12,2)`, `total_cost_egp NUMERIC(12,2) GENERATED ALWAYS AS (qty * unit_cost_egp) STORED`, `reason TEXT` (`expired`/`damaged_shelf`/`damaged_delivery`/`returned_perishable`/`lost`/`theft`), `notes TEXT`, `logged_by UUID FK`, `logged_at TIMESTAMPTZ` | Append-only; feeds `Shrinkage` in BI views; hidden from customers |
| **`offers`** | `0003` | `id UUID PK`, `store_id UUID FK`, `target_user_id UUID NULL FK profiles`, `customer_segment TEXT NULL` (`new`/`vip`/`occasional`/`at_risk`), `store_offer_id UUID NULL FK`, `discount_type TEXT` (`percent`/`fixed`), `discount_value NUMERIC(12,2)`, `min_order_egp NUMERIC(12,2) DEFAULT 0`, `valid_from TIMESTAMPTZ`, `valid_until TIMESTAMPTZ`, `is_active BOOLEAN` | Per-user RLS ensures Customer A never reads offers targeted solely at Customer B |
| **`customer_addresses`** | `0003` | `id UUID PK`, `household_id UUID FK`, `user_id UUID FK`, `label TEXT`, `district TEXT`, `street TEXT`, `building TEXT`, `floor TEXT`, `apartment TEXT`, `landmark TEXT`, `phone TEXT`, `lat NUMERIC(9,6)`, `lng NUMERIC(9,6)`, `is_default BOOLEAN` | Structured Egyptian address schema for courier accuracy |
| **`carts` & `cart_items`** | `0003` | `carts(id, household_id, store_id, user_id, status, updated_at)`; `cart_items(id, cart_id, store_offer_id, qty, unit_price_preview_egp)` | `qty > 0`; mutable pre-checkout state (prices re-verified at checkout) |
| **`orders`** | `0003` | `id UUID PK`, `order_number TEXT UNIQUE`, `store_id UUID FK`, `household_id UUID FK`, `customer_id UUID FK`, `address_snapshot_json JSONB`, `status TEXT`, `payment_method TEXT` (`cod`/`instapay`/`wallet`), `payment_ref TEXT NULL`, `gross_sales_egp NUMERIC(12,2)`, `order_discount_egp NUMERIC(12,2) DEFAULT 0`, `customer_delivery_fee_egp NUMERIC(12,2) DEFAULT 0`, `actual_delivery_cost_egp NUMERIC(12,2) DEFAULT 0`, `payable_total_egp NUMERIC(12,2)`, `delivery_otp_hash TEXT NULL`, `delivery_otp_expires_at TIMESTAMPTZ NULL`, `delivery_otp_attempts INT DEFAULT 0`, `confirmed_at`, `picking_started_at`, `packed_at`, `dispatched_at`, `arrived_at_door_at`, `delivered_at`, `created_at TIMESTAMPTZ` | Only `household_owner` submits paid orders; immutable money totals once confirmed; **OTP stored as hash only** (`delivery_otp_hash`), `delivery_otp_attempts <= 3` |
| **`order_items`** | `0003` | `id UUID PK`, `order_id UUID FK`, `store_offer_id UUID FK`, `product_id UUID FK`, `qty INT`, `picked_qty INT DEFAULT 0`, **`unit_price_egp NUMERIC(12,2)`**, **`item_discount_egp NUMERIC(12,2) DEFAULT 0`**, **`unit_cost_egp NUMERIC(12,2)`**, `substitution_status TEXT` (`none`/`proposed`/`approved`/`rejected`/`replaced`), `substituted_from_product_id UUID NULL`, `substitution_approved_by UUID NULL`, `substitution_approved_at TIMESTAMPTZ NULL` | **Immutable price/cost snapshots** (original row marked `replaced` and new row appended on pre-pack approved substitution; strictly frozen at `packed`); `unit_cost_egp` hidden from customers via `REVOKE SELECT` + `v_customer_order_items`; batch splits live in `order_item_batch_allocations` |
| **`order_item_batch_allocations`** | `0003` | `id UUID PK`, `store_id UUID FK`, `order_item_id UUID FK order_items`, `reservation_id UUID FK inventory_reservations`, `store_inventory_batch_id UUID FK store_inventory_batches`, `qty INT`, `batch_unit_cost_egp NUMERIC(12,2)`, `allocated_by UUID FK profiles`, `allocated_at TIMESTAMPTZ` | `qty > 0`; `SUM(qty) per order_item_id = order_items.picked_qty <= order_items.qty`; supports **Split-Batch FEFO picks** (e.g. 2 from Batch A + 1 from Batch B) with exact batch cost traceability |
| **`refund_adjustment_ledger`** | `0003` | `id UUID PK`, `store_id UUID FK`, `order_id UUID FK`, `order_item_id UUID NULL FK`, `adjustment_type TEXT` (`partial_refund`/`full_cancel`/`return_to_stock`/`return_to_waste`/`cod_shortage`/`price_adjustment`), `qty INT DEFAULT 0`, `sales_adjustment_egp NUMERIC(12,2) DEFAULT 0`, **`cogs_reversal_egp NUMERIC(12,2) DEFAULT 0`**, `cash_custody_delta_egp NUMERIC(12,2) DEFAULT 0`, `is_perishable BOOLEAN`, `inspection_passed BOOLEAN DEFAULT false`, `waste_log_id UUID NULL FK`, `reason TEXT`, `actor_id UUID FK`, `created_at TIMESTAMPTZ` | **Append-only** (UPDATE/DELETE blocked by trigger); `cogs_reversal_egp` reverses COGS on **BOTH** `return_to_stock` AND `return_to_waste` so returned perishables reclassify cleanly to `waste_logs` without double-counting cost |
| **`audit_logs`** | `0003` | `id UUID PK`, `store_id UUID NULL FK`, `actor_id UUID NULL`, `actor_role TEXT`, `action TEXT`, `entity_type TEXT`, `entity_id UUID NULL`, `before_json JSONB`, `after_json JSONB`, `ip_addr TEXT NULL`, `created_at TIMESTAMPTZ` | **Append-only**; logs RBAC changes, price/cost edits, OTP verification attempts, refunds, cancellations, and delivery milestones — **NEVER stores full GPS trails** |
| **`transactions_log`, `notifications`, `push_subscriptions`** | `0003` | User-scoped activity/audit events, in-app notifications, and Web Push endpoint keys | Strict per-user RLS (`user_id = auth.uid()`) |
| **`delivery_assignments`** | `0004` | `id UUID PK`, `store_id UUID FK`, `order_id UUID UNIQUE FK`, `driver_id UUID FK profiles`, `assigned_by UUID FK profiles`, `status TEXT` (`assigned`/`picked_up`/`out_for_delivery`/`arrived_at_door`/`delivered`/`failed`), `pod_type TEXT NULL` (`otp`/`photo`), `pod_photo_url TEXT NULL`, `failure_reason TEXT NULL`, `failure_photo_url TEXT NULL`, `assigned_at`, `started_at`, `arrived_at`, `completed_at` | Driver can view/mutate ONLY their assigned orders |
| **`driver_location_pings`** | `0004` | `id UUID PK`, `store_id UUID FK`, `order_id UUID FK`, `driver_id UUID FK`, `lat NUMERIC(9,6)`, `lng NUMERIC(9,6)`, `heading NUMERIC(5,2) NULL`, `accuracy_m NUMERIC(6,2) NULL`, `recorded_at TIMESTAMPTZ` | Throttled ~30s operational checkpoints ONLY; purged after `store_settings.gps_retention_hours` (default 24h) |
| **`driver_cash_custody`** | `0004` | `id UUID PK`, `store_id UUID FK`, `driver_id UUID FK`, `order_id UUID NULL FK`, `expected_cod_egp NUMERIC(12,2)`, `collected_cod_egp NUMERIC(12,2)`, `shortage_egp NUMERIC(12,2) GENERATED ALWAYS AS (expected_cod_egp - collected_cod_egp) STORED`, `status TEXT` (`open`/`settled`/`disputed`), `settled_by UUID NULL FK`, `settled_at TIMESTAMPTZ NULL`, `notes TEXT` | Tracks cash liability & COD shortages separately without distorting `Net Sales` |

### Read-Only SQL Views (MVP 1C — Mandatory `security_invoker = true`)

> **PostgreSQL 17 View Security Standard:** Every view below MUST be declared **`WITH (security_invoker = true)`** so queries execute under the caller's privileges and RLS policies rather than bypassing RLS as the view owner.

- **`v_public_store_offers` (`security_invoker = true`):** Exposes `store_offer_id`, `store_id`, `product_id`, `price_egp`, `markdown_pct`, **`sellable_qty`**, `is_available`, `last_updated` — **explicitly omits `cost_price_egp`** and computes:
  - `sellable_qty = GREATEST(0, COALESCE(SUM(b.on_hand_qty) FILTER (WHERE b.verification_status = 'verified' AND b.expires_at IS NOT NULL AND b.expires_at >= (CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date), 0) - store_offers.reserved_qty)`
  - `is_available = (store_offers.is_active AND sellable_qty > 0)` — prevents un-disposed expired or unverified batches from ever appearing purchasable.
- **`v_customer_order_items` (`security_invoker = true`):** Exposes customer-safe order line columns (`id`, `order_id`, `product_id`, `qty`, `picked_qty`, `unit_price_egp`, `item_discount_egp`, `substitution_status`, `substituted_from_product_id`) — **explicitly omits `unit_cost_egp`**.
- **`v_sku_margin_health` (`security_invoker = true`):** Admin/privileged staff only; calculates SKU gross margin `%`, flags `loss` (`<= 0%`), `low_margin` (`< min_margin_pct`), `healthy` (`>= min_margin_pct`).
- **`v_daily_profit_summary` (`security_invoker = true`):** Admin only; aggregates `Gross Sales`, `Discounts`, `Refunds`, `Net Sales`, `COGS`, `Gross Profit`, `Shrinkage`, `Net Delivery Subsidy`, `Contribution Profit`, and `Operating Profit` strictly per Section 8 formulas & Cost Recognition Policy.

---

## 3. Relationships & Cardinality

```mermaid
erDiagram
    HOUSEHOLDS ||--o{ HOUSEHOLD_MEMBERSHIPS : contains
    PROFILES ||--o{ HOUSEHOLD_MEMBERSHIPS : joins
    HOUSEHOLDS ||--o| USER_MEMORY : stores_preferences
    HOUSEHOLDS ||--o{ USER_DIETARY_CONSTRAINTS : enforces_safety
    HOUSEHOLDS ||--o{ USER_INVENTORY : owns_batches
    HOUSEHOLDS ||--o{ CONSUMPTION_LOGS : tracks_usage
    HOUSEHOLDS ||--o{ MEAL_PLANS : schedules
    HOUSEHOLDS ||--o{ SHOPPING_LISTS : plans_purchases
    HOUSEHOLDS ||--o{ CUSTOMER_ADDRESSES : delivers_to
    HOUSEHOLDS ||--o{ ORDERS : places

    INGREDIENTS ||--o{ INGREDIENT_ALIASES : known_as
    INGREDIENTS ||--o{ UNIT_CONVERSIONS : converts
    INGREDIENTS ||--o{ INGREDIENT_ALLERGENS : declares
    INGREDIENTS ||--o{ USER_INVENTORY : classifies
    INGREDIENTS ||--o{ RECIPE_INGREDIENTS : required_in
    INGREDIENTS ||--o{ PRODUCT_INGREDIENT_MATCHES : maps_to

    ALLERGENS ||--o{ INGREDIENT_ALLERGENS : tags_ingredient
    ALLERGENS ||--o{ PRODUCT_ALLERGENS : tags_product

    PRODUCTS ||--o{ PRODUCT_ALLERGENS : declares_factory
    PRODUCTS ||--o{ PRODUCT_NUTRITION : measured_in
    PRODUCTS ||--o{ PRODUCT_PRICES : observed_at
    PRODUCTS ||--o{ PRODUCT_INGREDIENT_MATCHES : fulfills
    PRODUCTS ||--o{ USER_INVENTORY : optional_sku
    PRODUCTS ||--o{ STORE_OFFERS : sold_as

    RECIPES ||--o{ RECIPE_INGREDIENTS : composed_of
    RECIPES ||--o{ USER_RECIPE_INTERACTIONS : receives
    MEAL_PLANS ||--o{ MEAL_PLAN_ITEMS : schedules_recipe
    RECIPES ||--o{ MEAL_PLAN_ITEMS : planned_as
    SHOPPING_LISTS ||--o{ SHOPPING_LIST_ITEMS : lists

    STORES ||--|| STORE_SETTINGS : configured_by
    STORES ||--o{ STAFF_MEMBERSHIPS : employs
    PROFILES ||--o{ STAFF_MEMBERSHIPS : assigned_role
    STORES ||--o{ STORE_OFFERS : stocks
    STORE_OFFERS ||--o{ STORE_INVENTORY_BATCHES : holds_lots
    STORE_OFFERS ||--o{ INVENTORY_RESERVATIONS : reserves
    STORE_OFFERS ||--o{ WASTE_LOGS : records_shrinkage

    DATA_SOURCES ||--o{ PRODUCTS : provenance
    DATA_SOURCES ||--o{ PRODUCT_NUTRITION : provenance
    DATA_SOURCES ||--o{ RECIPES : provenance
    DATA_SOURCES ||--o{ FOOD_STORAGE_RULES : provenance
    DATA_SOURCES ||--o{ PRODUCT_PRICES : provenance
    DATA_SOURCES ||--o{ INGREDIENT_ALLERGENS : provenance
    DATA_SOURCES ||--o{ PRODUCT_ALLERGENS : provenance

    ORDERS ||--o{ ORDER_ITEMS : snapshots
    ORDERS ||--o{ INVENTORY_RESERVATIONS : holds_stock
    ORDERS ||--o{ REFUND_ADJUSTMENT_LEDGER : adjusts
    ORDERS ||--o| DELIVERY_ASSIGNMENTS : dispatched_via
    ORDERS ||--o{ DRIVER_LOCATION_PINGS : checkpoints
    ORDERS ||--o{ DRIVER_CASH_CUSTODY : reconciles_cod
    ORDER_ITEMS ||--o{ ORDER_ITEM_BATCH_ALLOCATIONS : splits_across
    STORE_INVENTORY_BATCHES ||--o{ ORDER_ITEM_BATCH_ALLOCATIONS : fulfills_lot
```

| Relationship | Cardinality | Key Enforcement Rule |
| :--- | :---: | :--- |
| `households ↔ profiles` | `M:N` via `household_memberships` | One profile may belong to multiple households; household isolation scoped by active membership |
| `ingredients ↔ recipes` | `M:N` via `recipe_ingredients` | Normalized canonical quantity + preparation state (`raw`/`cooked`) |
| `ingredients ↔ products` | `M:N` via `product_ingredient_matches` | Confidence score `0..1` + `equivalence_group` for substitutions |
| `ingredients ↔ allergens` AND `products ↔ allergens` | `M:N` dual tables | **Both** checked Fail-Closed (`contains`, `may_contain`, `is_verified`) |
| `store_offers ↔ store_inventory_batches` | `1:N` | Offer-level reserved capacity bounded by valid non-expired batch sum (`sellable_qty`) |
| `order_items ↔ store_inventory_batches` | `M:N` via `order_item_batch_allocations` | Supports split-batch FEFO picking across multiple lots with per-batch cost traceability |
| `orders ↔ refund_adjustment_ledger` | `1:N` append-only | Completed `orders`/`order_items` financial snapshots never mutated in place |
| `orders ↔ delivery_assignments` | `1:0..1` active | One current courier assignment per active dispatch; historical reassignments logged in `audit_logs` |

---

## 4. Source-of-Truth Matrix (Including 4-Layer GPS Separation)

| Domain Data | Sole Source of Truth | Never Decided By |
| :--- | :--- | :--- |
| Home Pantry Quantities & Batches | PostgreSQL `user_inventory` | LLM memory / chat text / barcode alone |
| Store Stock, Reservations & Batches | PostgreSQL `store_offers` + `store_inventory_batches` + `inventory_reservations` | Cached frontend state / vector DB |
| Product Prices & History | PostgreSQL `product_prices` + `store_offers.price_egp` | LLM / stale Kaggle datasets |
| Order Financial Snapshots & P&L | PostgreSQL `order_items` + `refund_adjustment_ledger` + `waste_logs` | LLM / mutable current `store_offers` |
| Allergen Safety | Structured `ingredient_allergens` + `product_allergens` (SQL Fail-Closed) | Vector similarity / ingredient text heuristics / LLM guesses |
| Dietary Constraints | PostgreSQL `user_dietary_constraints` | `user_memory` preferences / LLM assumptions |
| User Preferences & Taste | PostgreSQL `user_memory` + `user_recipe_interactions` | Hardcoded global weights |
| Recipe Ingredients & Citations | PostgreSQL `recipes` + `recipe_ingredients` (`source_url`) | LLM invention |
| Semantic Candidate Retrieval | `pgvector` HNSW + PostgreSQL FTS `tsvector` | Final safety/budget gate (retrieval ONLY) |
| All Math (totals, margins, costs, forecasts) | Python `Decimal` & PostgreSQL `NUMERIC(12,2)` | LLM token generation |
| **GPS Layer 1 — Ephemeral Live Location** | **Supabase Private Realtime Broadcast** (`realtime.messages` auth) | Public unauthenticated channels |
| **GPS Layer 2 — Operational Checkpoints** | **PostgreSQL `driver_location_pings`** (30s throttled, TTL purge) | Indefinite history retention |
| **GPS Layer 3 — Official Delivery State** | **PostgreSQL `orders` & `delivery_assignments`** | Client-side map animations |
| **GPS Layer 4 — Security / Delivery Events** | **PostgreSQL `audit_logs`** (dispatch, arrival, OTP attempts, PoD, failure) | **Never stores full GPS trails** |

---

## 5. RBAC, Household Roles & RLS Access Matrix

### 5.1 RBAC Permission Allowlist & Strict No-Escalation Guard

Allowed override keys inside `staff_memberships.permissions_override` (any unknown key is **rejected** at API and DB constraint level):

`ALLOWED_PERMISSIONS = ["can_view_costs", "can_edit_prices", "can_manage_staff", "can_cancel_orders", "can_settle_cash"]`

| Role Template | Default Permissions | Primary Portal |
| :--- | :--- | :--- |
| `store_admin` | All 5 permissions | `/admin` (all portals) |
| `dispatch_manager` | `can_cancel_orders`, `can_settle_cash` | `/dispatch` |
| `catalog_pricing_manager` | `can_view_costs`, `can_edit_prices` | `/admin` (catalog/pricing tabs) |
| `picker_packer` | *(none — queue & scan only)* | `/picker` |
| `delivery_driver` | *(none — assigned drops only)* | `/driver` |

**No-Escalation Invariant:**
1. An actor modifying `staff_memberships` MUST hold `can_manage_staff = true` for the target `store_id`.
2. Every role template permission **and** every `permissions_override = true` key being granted MUST be a **subset** of the actor's own effective permissions (e.g., a staff member with `can_manage_staff` but without `can_view_costs` CANNOT grant `can_view_costs` to themselves or anyone else).
3. Actors CANNOT elevate their own role or override flags (`target_user_id != actor_id` for privilege expansion).
4. Every staff creation, permission change, suspend, or reactivation writes an immutable `audit_logs` record capturing `before_json` and `after_json`.

### 5.2 Table & Channel Access Matrix (`RLS`)

| Resource | `anon` | `household_member` | `household_owner` | `picker_packer` | `delivery_driver` | `dispatch_manager` | `catalog_pricing_manager` | `store_admin` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `ingredients`, `products`, `recipes`, `v_public_store_offers` | R | R | R | R | R | R | RW | RW |
| `user_inventory`, `shopping_lists`, `meal_plans` | — | RW (own HH) | RW (own HH) | — | — | — | — | — |
| `user_dietary_constraints`, `household_memberships` | — | R (own HH) | RW (own HH) | — | — | — | — | — |
| `store_offers.cost_price_egp` & `order_items.unit_cost_egp` | — | — | — | *(if override)* | — | — | R/RW | RW |
| `orders` (submit & view) | — | R (own HH) | CR (own HH) | R (queue) | R (assigned) | R/U (store) | — | RW |
| `orders` (cancel) | — | — | Cxl (pre-pick) | — | — | *(if perm)* | — | RW |
| `waste_logs` & `refund_adjustment_ledger` | — | — | — | C (damaged) | — | R/C (COD/fail) | R | RW |
| `audit_logs` & `store_settings` | — | — | — | — | — | — | — | R/RW |
| `driver_cash_custody` | — | — | — | — | R (own) | RW (settle) | — | RW |
| `driver_location_pings` | — | — | R (own active) | — | C (own active) | R (store active) | — | R (store) |
| **Private Realtime GPS Channel** (`order:{id}:gps`) | — | — | Sub (own, `out_for_delivery`→`arrived_at_door`) | — | Pub (assigned, stops at `arrived_at_door`) | Sub (store active) | — | Sub (store active) |

> **Legend:** `R` = Read, `C` = Create, `U` = Update, `RW` = Read/Write, `Cxl` = Cancel, `Sub` = Subscribe, `Pub` = Publish, `HH` = Household, `—` = Denied. Service Role Key stays strictly server-side (FastAPI) and is never shipped to the browser.
>
> **PostgreSQL View & Column-Level Security Rule:**
> 1. PostgreSQL **RLS filters rows only, NOT columns**, and default views execute as the view owner (bypassing caller RLS).
> 2. Every read view MUST declare **`WITH (security_invoker = true)`** so PostgreSQL 17 enforces the caller's own RLS and privileges.
> 3. Pair this with **Column-Level Privileges**: execute `REVOKE SELECT ON store_offers, order_items FROM anon, authenticated` followed by explicit `GRANT SELECT (safe_columns_only)` **omitting `cost_price_egp` and `unit_cost_egp`**. Only `store_admin` and staff holding `can_view_costs = true` read cost columns via privileged server endpoints/views.
> 4. **Mandatory Verification:** Test with **real signed JWTs** for Customer A, Customer B, unprivileged `picker_packer`, privileged `catalog_pricing_manager`, and a second-store (`store_B`) staff member.

---

## 6. Inventory Reservation & Batch-Level FEFO Lifecycle

At checkout, we **do not lock a single fragile shelf `batch_id`**; instead we place a **provisional SKU-level capacity hold** on `store_offers.reserved_qty` and **re-verify derived batch expiry at `/picker` barcode verification** when binding exact `store_inventory_batches.id` in **FEFO** order (First-Expired, First-Out). **A reservation is a provisional capacity hold, NOT a final physical guarantee** — batches can expire overnight or spoil on the shelf before picking.

```mermaid
stateDiagram-v2
    [*] --> Reserved: Checkout ACID reserve (capacity <= SUM valid unexpired batches)
    Reserved --> Committed: Picker scans barcode + binds 1..N FEFO batches
    Reserved --> Released: Cancel / Payment Timeout / Checkout Failure
    Reserved --> Reallocated: Shelf pack damaged -> log waste_logs on Batch A + split/bind Batch B..N
    Reallocated --> Committed: Next valid batch(es) scanned
    Reallocated --> NeedsSubstitution: Valid batch sum < remaining_qty -> 5-Step Safe Substitution
    Committed --> [*]
    Released --> [*]
```

### ACID Transaction Invariants
1. **Checkout Reserve (Provisional Capacity Hold):** Lock `store_offers` row (`FOR UPDATE`). Compute `valid_batch_qty = SUM(b.on_hand_qty)` where `b.verification_status = 'verified' AND b.expires_at IS NOT NULL AND b.expires_at >= (CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date`. Reject checkout if `valid_batch_qty - offer.reserved_qty < requested_qty`. Else increment `offer.reserved_qty += qty` and insert `inventory_reservations(status='reserved')`.
2. **Picker Commit (Re-Verify Expiry + Single/Split-Batch FEFO):** Lock offer + FEFO-ordered **currently valid** batches (`verification_status = 'verified' AND expires_at >= CURRENT_DATE_CAIRO`, `ORDER BY expires_at ASC, received_at ASC FOR UPDATE`). Loop with `remaining_qty = item.qty` across eligible batches (`take_qty = LEAST(remaining_qty, batch.on_hand_qty)`): decrement `batch.on_hand_qty -= take_qty`, insert one row in `order_item_batch_allocations(order_item_id, reservation_id, store_inventory_batch_id, qty=take_qty, batch_unit_cost_egp=batch.unit_cost_egp)`, and decrement `remaining_qty`. If `remaining_qty = 0`, decrement `offer.on_hand_qty -= item.qty`, `offer.reserved_qty -= item.qty`, update `order_items.picked_qty = item.qty`, and mark `reservation.status = 'committed'`. **If a batch expired or spoiled since checkout and `remaining_qty > 0`**, route strictly to **5-Step Safe Substitution** or **partial cancel / refund via `refund_adjustment_ledger`**.
3. **Damaged Shelf Pack Swap:** In ONE transaction: decrement damaged `batch_A.on_hand_qty -= 1`, `offer.on_hand_qty -= 1`, insert `waste_logs(reason='damaged_shelf')`, then run the FEFO allocation loop across remaining valid batches (`batch_B..N`). If total remaining valid qty covers the order, commit; otherwise transition item to `NeedsSubstitution` or `Refund`.
4. **Release:** On cancel, checkout rollback, or `expires_at` timeout job: decrement `offer.reserved_qty -= qty` and mark `reservation.status = 'released'` (or `'expired'`).
5. **Hard Constraints:** `store_offers.on_hand_qty >= store_offers.reserved_qty >= 0`, `store_inventory_batches.on_hand_qty >= 0`, AND `SUM(order_item_batch_allocations.qty) = order_items.picked_qty <= order_items.qty`.
6. **Inventory Reconciliation Job:** Scheduled background check comparing `store_offers.on_hand_qty` vs `SUM(batches.on_hand_qty)`, `reserved_qty` vs `SUM(active reservations)`, and valid unexpired batch capacity vs active reservations — auto-releases expired reservations and raises Admin alerts on drift or overnight batch expiries.

---

## 7. Order, Safe Substitution & Delivery State Machines

### 7.1 Order & Delivery State Machines

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> confirmed: COD accepted or InstaPay ref logged
    pending --> cancelled: Timeout / customer cancel (release reservation)
    confirmed --> picking: Picker claims order
    confirmed --> cancelled: Cancel before dispatch (release reservation)
    picking --> packed: All items scanned / approved substitution
    packed --> out_for_delivery: Driver assigned + departed (OPEN Private GPS)
    out_for_delivery --> arrived_at_door: Driver arrives (STOP live GPS broadcast + GENERATE 5-min OTP)
    arrived_at_door --> delivered: Valid OTP / PoD Photo (REVOKE GPS channel + COD custody)
    arrived_at_door --> delivery_failed: Unreachable / refused (REVOKE GPS channel + Return Flow)
    delivered --> [*]
    cancelled --> [*]
    delivery_failed --> [*]
```

### 7.2 5-Step Deterministic Safe Substitution Workflow (Never LLM Auto-Approve)

When a store item is out of stock or all valid batches are damaged during picking:
1. **Dual-Level Fail-Closed Allergen Filter:** Exclude any candidate SKU failing `ingredient_allergens` OR `product_allergens` checks (`contains`, `may_contain`, or `is_verified = false`) against the household's allergens.
2. **Dietary Constraints Filter:** Enforce `user_dietary_constraints` (e.g., lactose-free milk CANNOT be replaced by regular milk).
3. **Product Equivalence Check:** Candidate must share the canonical `ingredient_id` / `equivalence_group` and compatible pack size.
4. **Exact Price Difference Calculation:** Compute `delta_egp = candidate_price - original_price` in Python `Decimal` (zero LLM math).
5. **Explicit Customer Approval Gate & Snapshot Preservation:** Set original `order_items.substitution_status = 'proposed'`. Require explicit customer confirmation (`approved` with timestamp and `substitution_approved_by`) whenever the product **or** price differs. On approval during `picking`: mark the original row `substitution_status = 'replaced'` (excluded from packed/billed items while keeping audit history) and **append a new `order_items` row** for the substitute with its own snapshotted `unit_price_egp` and `unit_cost_egp` (never overwrite snapshots in place). Once `orders.status >= 'packed'`, `order_items` is strictly frozen; rejected items release reservations and any post-pack adjustments append exclusively to `refund_adjustment_ledger`.

### 7.3 Hardened On-Arrival Proof of Delivery (OTP) & Fallback
- **Generation Timing:** Generate the 4-digit OTP **on-demand when driver marks `arrived_at_door`** (or customer taps *"تحديث الرمز"*) — NOT at checkout, preventing 5-minute TTL expiry during a 20–45 minute Cairo delivery.
- **Security Controls:** Bound to single `order_id`, **5-minute TTL** (`delivery_otp_expires_at`), **max 3 attempts** (`delivery_otp_attempts <= 3`) + endpoint rate limiting, stored strictly as **salted hash** (`delivery_otp_hash`, never plaintext), every verification attempt (success or failure) logged in `audit_logs`.
- **Fallback & Exceptions:** Doorstep/doorman photo upload to private Supabase Storage + mandatory `failure_reason` (`customer_no_answer`, `wrong_address`, `refused_order`, `damaged_in_transit`) + return inspection flow + `driver_cash_custody` update.

---

## 8. Financial Accounting Definitions & Append-Only Refund Ledger

All calculations run strictly in PostgreSQL `NUMERIC(12,2)` / Python `Decimal` with **zero double-counting**.

| Metric | Exact Formula | Double-Counting Guard |
| :--- | :--- | :--- |
| **`Gross Sales`** | `SUM(order_items.qty * order_items.unit_price_egp)` *(active non-`replaced` items on `status = 'delivered'` orders + captured prepaid cancels)* | Pre-discount snapshot price; pre-dispatch cancellations excluded |
| **`Discounts`** | `SUM(orders.order_discount_egp) + SUM(order_items.item_discount_egp)` *(same recognized order scope)* | Tracked explicitly, never hidden inside `unit_price_egp` |
| **`Refunds & Adjustments`** | `SUM(refund_adjustment_ledger.sales_adjustment_egp)` | Positive value representing money refunded/credited |
| **`Net Sales`** | `Gross Sales - Discounts - Refunds & Adjustments` | **Discounts & refunds deducted ONCE here** |
| **`COGS`** | `SUM(order_items.qty * order_items.unit_cost_egp) - SUM(refund_adjustment_ledger.cogs_reversal_egp)` *(same recognized order scope)* | Immutable checkout cost snapshot; reversed on **BOTH** `return_to_stock` AND `return_to_waste` so cost is NEVER counted twice |
| **`Gross Profit`** | `Net Sales - COGS` | True net product profit |
| **`Shrinkage`** | `SUM(waste_logs.qty * waste_logs.unit_cost_egp)` | Includes expired, shelf-damaged, delivery-damaged, and **returned perishables** |
| **`Net Delivery Subsidy`** | `SUM(orders.actual_delivery_cost_egp - orders.customer_delivery_fee_egp)` *(over **`delivered` AND `delivery_failed`** trips; fee = `0` if uncollected)* | Captures wasted courier cost on failed drops |
| **`Contribution Profit`** | `Gross Profit - Shrinkage - Net Delivery Subsidy` | Store operational profitability |
| **`Operating Profit`** | `Contribution Profit - Pro-rated store_settings.monthly_fixed_overhead_egp` | Bottom-line profit (optional fixed overhead input) |

> **Revenue Recognition & Snapshot Lock Timing:** Pre-dispatch cancellations (`pending`/`confirmed` → `cancelled`) release `inventory_reservations` and never enter `Gross Sales` or `COGS`. During `picking`, approved substitutions append a fresh `order_items` row and flag the original row `replaced`. Once `orders.status >= 'packed'`, `order_items` is strictly frozen and all post-pack changes append exclusively to `refund_adjustment_ledger`.

### Cost Recognition Policy (6 States — Zero Double-Counting Guarantee)

| Lifecycle Event | `Net Sales` Impact | `COGS` Impact | `Shrinkage` (`waste_logs`) Impact | `Delivery Subsidy` Impact | Net Cost Example (`50 EGP` SKU) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Sold (`delivered`)** | `+ price - discount` | `+ 50` | `0` | `+ (actual_cost - customer_fee)` | Cost recognized once in `COGS` (`-50`) |
| **2. Returned to Stock (sealed dry)** | `- sales_adjustment_egp` | **`- 50`** (`cogs_reversal_egp`) | `0` | Unchanged (trip occurred) | Net cost = **`0`** (back in inventory) |
| **3. Returned to Waste (perishable / damaged)** | `- sales_adjustment_egp` | **`- 50`** (`cogs_reversal_egp`) | **`+ 50`** (`waste_logs`) | Unchanged (trip occurred) | Net cost = **`-50` ONCE** (reclassified from COGS to Shrinkage — **never `-100`**) |
| **4. Damaged / Expired Before Sale** | `0` | `0` | `+ 50` (`waste_logs`) | `0` | Net cost = **`-50`** in `Shrinkage` |
| **5. Cancelled Pre-Dispatch** | `0` *(excluded from `Gross Sales`)* | `0` *(reservation released)* | `0` | `0` | Net cost = **`0`** |
| **6. Delivery Failed (`delivery_failed`)** | `0` *(no completed sale)* | `0` *(dry→stock; perishable→`waste_logs`)* | `+ 50` if perishable spoiled | `+ actual_delivery_cost_egp` (`fee = 0`) | Wasted trip hits `Net Delivery Subsidy`; spoiled perishable hit `Shrinkage` once |

### Append-Only Refund Ledger & Food-Safety Return Rule
- Completed `orders` and `order_items` snapshots are **never mutated in place**.
- Adjustments (`partial_refund`, `full_cancel`, `return_to_stock`, `return_to_waste`, `cod_shortage`, `price_adjustment`) append an immutable row to `refund_adjustment_ledger` with `actor_id`, `reason`, and matching `audit_logs` trace.
- **Perishable Return Safety Rule:** Returned fresh/chilled/frozen perishables default to **`return_to_waste`**, posting **`cogs_reversal_egp = qty * unit_cost_egp`** AND creating a matching `waste_logs` entry — cleanly reclassifying cost from `COGS` to `Shrinkage` with zero double-counting. Only unopened, sealed, non-perishable dry goods passing staff inspection may execute **`return_to_stock`** (`cogs_reversal_egp = qty * unit_cost_egp`, no `waste_logs` entry).
- **COD Shortage Rule:** Cash shortages post `sales_adjustment_egp = 0` and record the deficit on `driver_cash_custody` (`cash_custody_delta_egp`), keeping `Net Sales` undistorted.
- **SKU Margin Health Flags:** `loss` (`<= 0%`), `low_margin` (`< store_settings.min_margin_pct`, default `10%`), `healthy` (`>= min_margin_pct`).
- **MVP Forecasting:** Deterministic 7/30-day rolling run-rate (Low / Base / High) + What-If Price/Cost Simulator + Near-Expiry recovery value. Upgrades to Time-Series ML only after 60–90+ days of real sales.

---

## 9. Dual-Level Allergen & 3-State Expiry Safety Invariants

### 9.1 Dual-Level 5-State Fail-Closed Allergen Classification

When a household holds a constraint for allergen `A`, a product/ingredient is evaluated across **BOTH** `ingredient_allergens` AND `product_allergens` into one of **5 explicit states**:

| `ingredient_allergens` Result | `product_allergens` Result | Classification | Meaning & Eligibility (When User Has Constraint `A`) |
| :--- | :--- | :---: | :--- |
| `free_of` (`is_verified=true`) | `free_of` (`is_verified=true`) | **`SAFE_VERIFIED`** | Eligible — verified free at both ingredient & factory levels |
| `contains` | Any | **`BLOCKED_CONTAINS`** | Hard excluded — known to contain allergen `A` |
| Any | `contains` | **`BLOCKED_CONTAINS`** | Hard excluded — product contains allergen `A` |
| `may_contain` | Any | **`BLOCKED_TRACE`** | Excluded — possible cross-contact |
| Any | `may_contain` | **`BLOCKED_TRACE`** | Excluded — factory cross-contact trace |
| Missing row OR `is_verified=false` | Any (no `contains`/`may_contain`) | **`UNKNOWN`** | Excluded for constrained users — **never classified as safe**, and **never falsely claims the item contains `A`** |
| Any (no `contains`/`may_contain`) | Missing row OR `is_verified=false` | **`UNKNOWN`** | Excluded for constrained users — surfaced as *"غير مؤكد خلوه من [A]"* |
| Conflicting declarations across levels | Conflicting declarations | **`CONFLICT`** | Fail-Closed — excluded until human review resolves conflict |

> **Important Nuance (No False Claims, Still Fail-Closed):** Missing an explicit `free_of` declaration sets the status to **`UNKNOWN`**, NOT `BLOCKED_CONTAINS` — we never falsely tell users an item *contains* an allergen without evidence, and we never mark `UNKNOWN` as `SAFE_VERIFIED`. Households **without** a constraint for allergen `A` are not blocked by `UNKNOWN` declarations for `A`.
>
> **Recipe-Level Fail-Closed Aggregation Rule:** A recipe is classified as **`SAFE_VERIFIED`** for allergen `A` **if and only if** EVERY required `recipe_ingredient` (and, when mapped to store SKUs, EVERY selected `product_id`) evaluates to **`SAFE_VERIFIED`**. If even one required ingredient or mapped SKU evaluates to `BLOCKED_CONTAINS`, `BLOCKED_TRACE`, `UNKNOWN`, or `CONFLICT`, the entire recipe is **NOT `SAFE_VERIFIED`** and is excluded for households holding constraint `A`.

### 9.2 Derived Expiry Safety (No Stale Stored `expiry_state`)
Rather than persisting a mutable `expiry_state` column that becomes stale overnight, both `user_inventory` and `store_inventory_batches` **derive expiry status dynamically** via SQL function **`fn_derive_expiry_status(expires_at, verification_status, opened_at, storage_location)`** evaluated against **`(CURRENT_TIMESTAMP AT TIME ZONE 'Africa/Cairo')::date`**:
- **`valid`:** `verification_status` confirmed/verified AND `expires_at IS NOT NULL AND expires_at >= CURRENT_DATE_CAIRO` (plus acceptable opened/storage state) → eligible for meal planning, FEFO cooking deduction, and store fulfillment.
- **`expired`:** `expires_at < CURRENT_DATE_CAIRO` → **hard-excluded** from recipes, checkout, `sellable_qty`, and substitutions; surfaced for disposal / `waste_logs`.
- **`unknown`:** `expires_at IS NULL` OR `verification_status = 'unverified'` → **never auto-assumed safe**; excluded from auto-deduction and store `sellable_qty`, flagged for explicit user/staff confirmation.
- **FoodKeeper Rule:** `USDA FoodKeeper` opened/unopened durations are **storage guidance only** and never override printed `Use By` dates or manufacturer instructions.

---

## 10. Customer Intelligence, Home Inventory & Agentic RAG Architecture

### 10.1 Six Customer Experience Components
| Component | Role | Priority |
| :--- | :--- | :---: |
| Smart Home Inventory | Track household pantry batches (fridge/freezer/pantry, opened state, confidence) | **P0** |
| AI Meal Planner | Turn user intent + pantry + budget into grounded meals | **P0** |
| Smart Grocery Assistant | Compute missing ingredients → real store packs | **P0** |
| Budget Optimizer | Compare **Actual Pack Purchase Cost** against user budget | **P0** |
| Personalized Recommendations | Content-based in MVP → Colab ML Re-ranker in Phase 2 | **P1** |
| Food Waste Intelligence | `Use It Before You Lose It` near-expiry recipes + waste analytics | **P1** |

### 10.2 Product vs. Ingredient vs. Home Inventory Batch & Confidence Separation
- **Product:** Commercial SKU (`Juhayna Full Cream Milk 1L`, barcode `622...`).
- **Ingredient:** Canonical concept (`milk` / لبن).
- **Inventory Batch (`user_inventory`):** One physical pack in a household's fridge (two milk cartons with different `expires_at` = two rows).
- **Confidence Separation:** A barcode scan sets `identity_confidence = 'barcode_matched'` ONLY — it **never** proves `expires_at`, `opened_at`, or remaining quantity. Cooking deduction runs in FEFO order (opened `valid` batches first, then earliest `expires_at`) **only after explicit user confirmation**, writing `consumption_logs`.
- **Verified Ingredient-Specific Unit Conversion:** Household measures differ strictly by ingredient (`1 cup flour → g` ≠ `1 cup milk → ml`). Missing-ingredient calculations execute **ONLY** using rows where `unit_conversions.is_verified = true`. If a conversion factor is missing or unverified, **stop calculation and prompt user confirmation — never guess quantities via Gemini**.

### 10.3 Single Lean `LangGraph` Workflow (No Multi-Agent Sprawl)

Linear deterministic tasks use plain Python/SQL services. Stateful meal planning uses **ONE lean `LangGraph` workflow** mixing deterministic nodes (solid boxes) and Pydantic-validated LLM nodes (double-bordered/labeled):

```mermaid
flowchart LR
    N1["1. Intent Extraction\n(LLM Node -> Pydantic v2)"] --> Q{"Missing critical info?\n(e.g., ambiguous query)"}
    Q -->|Yes| CLAR["Ask 1 Short Clarification\n(Stop & Return)"]
    Q -->|No| N2["2. Inventory Retrieval\n(Deterministic SQL: user_inventory)"]
    N2 --> N3["3. Safety Filtering\n(Deterministic SQL: Dual Allergens,\nDietary, 3-State Expiry)"]
    N3 --> N4["4. Hybrid Recipe Retrieval\n(pgvector HNSW + FTS + Hard Filters)"]
    N4 --> N5["5. Missing-Ingredients & Pack Cost\n(Deterministic Python Decimal Math)"]
    N5 --> B{"Exceeds budget?\n(Retry with cheaper candidates)"}
    B -->|Retry <= 1| N4
    B -->|OK or Warn| N6["6. Grounded Explanation\n(LLM Node + source_url citations)"]
```

- **Household Safety Union Rule (`target_scope`):** When planning meals with **`target_scope = 'whole_household'`**, Safety Filtering applies the **UNION** of all household-wide constraints AND every active member's individual `user_dietary_constraints` (e.g., if 1 of 4 members is milk-allergic, the whole-family plan excludes milk). When `target_scope = 'selected_members'`, it applies household-wide constraints + constraints of `target_member_ids` only.

### 10.4 Hybrid RAG, Ranking Calibration & Evaluation Targets
- **Retrieval:** Combine `pgvector` HNSW cosine similarity (Gemini embeddings) + PostgreSQL `tsvector` GIN keyword search + mandatory SQL hard filters. **Vector similarity retrieves candidates ONLY — it never proves allergen safety, expiry validity, or budget compliance.**
- **Empirical Ranking:** Treat initial heuristic weights (`intent`, `budget`, `preferences`, `nutrition`, `availability`) as baseline hypotheses only; start with simple transparent rules and calibrate empirically using `evaluation_results` and `user_recipe_interactions`.

| RAG / Safety Metric | Initial Target | Status / Caveat |
| :--- | :---: | :--- |
| **`Recall@5`** | `>= 0.85` | Initial target — requires real labeled evaluation dataset (not yet measured) |
| **`MRR@10`** | `>= 0.80` | Initial target — requires real labeled evaluation dataset (not yet measured) |
| **`Citation Accuracy`** | `100%` | Every recommended recipe/storage rule carries valid `source_url` from `data_sources` |
| **`Allergen Leakage`** | `0` | Hard zero tolerance across `BLOCKED_CONTAINS`, `BLOCKED_TRACE`, `UNKNOWN`, `CONFLICT` |
| **`Expired Inventory Suggestions`** | `0` | Verified dynamically via `fn_derive_expiry_status` |
| **`Price Hallucination`** | `0` | Prices originate exclusively from PostgreSQL `NUMERIC(12,2)` |

### 10.5 Budget-Aware Shopping & Food Waste Intelligence
- **Recipe Consumption Cost vs. Actual Pack Purchase Cost:** If a recipe needs `200g` chicken, the household owns `0g`, and the store sells a `500g` pack for `90 EGP`, `Recipe Consumption Cost = 36 EGP` while **`Actual Pack Purchase Cost = 90 EGP`**. Budget validation strictly checks **`Actual Pack Purchase Cost`**.
- **Personalization Safety Guarantee:** `user_memory` and `user_recipe_interactions` (`view`/`save`/`cook`/`skip`/`dislike`) drive MVP content-based ranking and Phase 2 Colab ML (`Recall@K`, `NDCG@K`, `Coverage`, `Diversity`), but **NEVER override allergen, dietary, expiry, privacy, or budget guardrails**.
- **Food Waste Intelligence (`Use It Before You Lose It`):** Surfaces near-expiry `valid` household batches matched to safe recipes considering `storage_location`, `opened_at`, and `verification_status`. Household waste/savings dashboards explicitly label **`estimated`** vs. **`confirmed`** (`consumption_logs`) metrics.

---

## 11. Data Lineage & ETL Hygiene (7 Approved Sources)

Raw datasets remain strictly isolated under `data/raw/` (never merged into a single flat CSV). Every ETL ingestion run registers an immutable provenance row in **`data_sources`** (`source_name`, `source_url`, `license`, `retrieved_at`, `source_version`, `checksum`, `verification_status`) before Python ETL (`etl/`) normalizes canonical `ingredient_id` values into PostgreSQL and text/citations into `pgvector`.

| # | Source | Target Tables / Layer | Hygiene, Caveats & License Rules |
| :-: | :--- | :--- | :--- |
| 1 | **RecipeNLG** (`mbien/recipe_nlg`) + **100 Egyptian Recipes** | `recipes`, `recipe_ingredients`, `pgvector` | Start with ~5,000-recipe sample + 100 manually reviewed Egyptian recipes; verify commercial license before launch; keep `source_url` |
| 2 | **Open Food Facts** + **Open Prices** | `products`, `product_allergens`, `product_nutrition`, `product_prices` | Respect ODbL & image attribution; unknown barcodes flagged `is_estimated=true, is_verified=false` (never auto-priced) |
| 3 | **USDA FoodData Central** (CC0) | `product_nutrition` | 1,000 req/hr API cap; strictly separate `raw` vs. `cooked` weights |
| 4 | **USDA FoodKeeper** | `food_storage_rules` | Fridge/Freezer/Pantry opened vs. unopened guidance ONLY; never overrides printed `Use By` dates |
| 5 | **Food.com (Kaggle)** | Phase 2 Colab ML RecSys | Used strictly for offline model training (`Recall@K`, `NDCG@K`, `Coverage`, `Diversity`) with fixed seed + time split |
| 6 | **Egyptian Nutrition (HF)** & **FAO Egypt** | Reference audit staging → `product_nutrition` | HF dataset treated strictly as **experimental** requiring manual unit/value audit; never used as unverified medical truth |
| 7 | **WRAP Food Waste** & **Verified Local Store Prices** | Waste benchmarks + `product_prices`, `store_offers` | Never use stale Kaggle prices as live Egyptian market prices; always record `(store_id, price, currency, package_quantity, unit, observed_at, source)` |

**Initial MVP 1B Data Targets:** ~5,000 `RecipeNLG` + 100 reviewed Egyptian recipes, ~1,000 products, ~300 canonical ingredients, ~500 `USDA FDC` raw/cooked nutrition records, `FoodKeeper` rules, and ~200 verified local prices.

---

## 12. Open Risks, ADR Index & 20 Verification Scenarios

### 12.1 Planned Architecture Decision Records (`docs/adr/`)
| ADR | Title | Decision Summary |
| :--- | :--- | :--- |
| `ADR-001` | Versioned Milestone Migrations | `0001..0004` backward-compatible evolution vs. speculative Day-1 mega-schema |
| `ADR-002` | Dual-Level Fail-Closed Allergens | Enforce both `ingredient_allergens` & `product_allergens` in SQL |
| `ADR-003` | Reservation + Batch-Level FEFO | SKU capacity reservation at checkout; exact `batch_id` binding at picker |
| `ADR-004` | Append-Only Refund Ledger | Immutable order snapshots + perishable return-to-waste rule |
| `ADR-005` | RBAC Allowlist & No-Escalation | Constrained JSONB overrides + subset privilege guard |
| `ADR-006` | 4-Layer Private GPS & On-Arrival OTP | `realtime.messages` auth + TTL checkpoints + on-arrival hashed 5-min OTP |
| `ADR-007` | Single Lean LangGraph Workflow | Mixed deterministic + LLM nodes instead of multi-agent sprawl |
| `ADR-008` | Pack-Level Budget vs. Consumption Cost | Validate customer budgets strictly against actual packs purchased |

### 12.2 Open Operational Risks & Mitigations
| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| PWA background GPS throttling & battery drain on Android/iOS | Stale driver marker on live map | Test real devices in MVP 1D; show *"آخر تحديث قبل X ث"* badge; 1-click refresh + fallback call |
| Missing Egyptian SKUs in Open Food Facts | Unrecognized barcode scans | Fall back gracefully as *"تقديري - غير مسعّر"* + Admin Rapid Barcode Ingestion in `/admin` |
| Ambiguous Arabic recipe units (*"حزمة"*, *"رشة"*, *"كوب"*) | Skewed missing-ingredient math | Explicit `unit_conversions` table flagged `is_verified`; prompt user confirmation on unmapped units |
| COD disputes & cash shortages | Financial drift / driver loss | On-arrival hashed OTP / doorstep photo PoD + `driver_cash_custody` settlement |
| Dataset license limits (`RecipeNLG` / OFF images) | Legal risk before commercial launch | Track `license_status` column on `recipes` and attribution metadata on `products` |

### 12.3 Domain Verification Scenarios (20 Mandatory Acceptance Tests)

| # | Category | Scenario | Domain Rule / Invariant Tested | Expected Outcome |
| :-: | :--- | :--- | :--- | :--- |
| 1 | Security / RLS | Customer A queries Customer B's order/address | Store/household-scoped RLS | 0 rows returned / `403` |
| 2 | Concurrency | Two checkouts race for the final `1` unit | ACID `FOR UPDATE` + `CHECK (on_hand >= reserved >= 0)` | Exactly 1 succeeds (`reserved`); 2nd gets clean out-of-stock |
| 3 | Inventory | Customer cancels order after checkout reservation | Reservation Lifecycle (`Release`) | `reserved_qty` decremented atomically; `sellable_qty` restored |
| 4 | Safety / Sub | Picker substitutes out-of-stock lactose-free milk | 5-Step Safe Substitution + 5-State Dual Allergens | Regular milk or `UNKNOWN` SKU **blocked**; approved safe substitute appends new `order_items` row & marks original `replaced` |
| 5 | Finance | Admin changes `cost_price_egp` after order delivered | Immutable Checkout Snapshot (`order_items`) + Delivered Scope | Historical `Gross Profit` unchanged; pre-dispatch cancel excluded from sales |
| 6 | Privacy / GPS | Driver or Customer B subscribes to Order A GPS channel | Private Realtime `realtime.messages` auth + status scope | Denied; live broadcast stops at `arrived_at_door` and channel revokes at `delivered`/`delivery_failed` |
| 7 | Logistics / COD | Customer refuses COD order with chilled dairy at door (`50 EGP` cost) | Cost Recognition Policy + `cogs_reversal_egp` + Delivery Subsidy | `COGS` reversed (`-50`), `waste_logs` records (`+50`), **net cost = `-50` once** (never `-100`); failed trip cost hits `Net Delivery Subsidy`; COD shortage isolated in `driver_cash_custody` |
| 8 | Household RLS | Member of Household A accesses Household B's pantry, or `household_member` edits allergies | `household_memberships` Role & Isolation RLS | Both denied (`0 rows` / `403`) |
| 9 | Pantry FEFO | User confirms *"طبخت الوصفة"* with opened + sealed + unknown batches | Confirmed FEFO Deduction (`consumption_logs`) + Derived Expiry | Deducts canonical qty from opened `valid` batch first, then earliest valid; **never touches `unknown`/`expired`** |
| 10 | Grounding | User requests unavailable dish / ingredient | Recipe Grounding + Source-of-Truth Separation | Refuses to invent recipe/SKU; returns only KB-verified recipes with `source_url` |
| 11 | Budget | Recipe needs 200g chicken; store pack = 500g / 90 EGP; budget = 70 EGP | Pack-Level Budget Check (`Decimal`) | Evaluates **90 EGP** (not 36 EGP) and raises explicit over-budget warning |
| 12 | Personalization | Household likes Tahini recipes but has `sesame` allergy | Principle #9 (`Personalization Safety`) + Recipe Aggregation | `ingredient_allergens` hard filter blocks Tahini recipe despite `cook`/`save` history |
| 13 | Column / View Security | Real JWTs (Customer A, Picker, Store B) query `store_offers`, `order_items`, `v_public_store_offers`, `v_customer_order_items` | **`security_invoker = true`** + Column-Level `REVOKE/GRANT` | Direct reads of `cost_price_egp`/`unit_cost_egp` denied (`42501`); cross-store/cross-user rows return 0 |
| 14 | Split-Batch FEFO | Order requests `qty = 3`; valid Batch A has `2`, valid Batch B has `2`, expired Batch C has `5` | `order_item_batch_allocations` + `sellable_qty` | `sellable_qty` displays **`4`** (not `9`); picker allocates `2` from A + `1` from B with exact per-batch costs |
| 15 | Overnight Expiry | Last valid batch reserved at 23:55 expires at 00:01 Cairo time before picking | Provisional Hold + Picking Re-Verification + Reconciliation Job | Picker detects derived `expired` status, blocks pick, routes to Safe Substitution or Refund, and reconciliation flags drift |
| 16 | 5-State Allergens | Product has NO `free_of` declaration for `milk` | 5-State Classification (`UNKNOWN` vs `BLOCKED_CONTAINS`) | Excluded for milk-allergic household (never `SAFE_VERIFIED`), displayed as *"غير مؤكد خلوه من الحليب"* (never falsely claiming it contains milk) |
| 17 | Derived Expiry | Home batch bought yesterday with `expires_at = yesterday` | `fn_derive_expiry_status` (no stale stored column) | Dynamically evaluates as **`expired`** today and is excluded from meal planning |
| 18 | Unit Conversion | Recipe calls for `1 cup` of ingredient with missing/unverified conversion factor | Verified `unit_conversions` Guard | Blocks automated missing-qty math & asks user confirmation (**zero Gemini guessing**) |
| 19 | Household Scope | 1 of 4 family members has milk allergy; `whole_household` vs `selected_members` meal plan | Household Safety Union Rule (`target_scope`) | `whole_household` excludes milk; `selected_members` excludes milk iff the allergic member is included |
| 20 | RAG Evaluation | Run labeled evaluation dataset against Hybrid RAG (`backend/tests/evals.py`) | Retrieval & Safety Metrics | Tracks `Recall@5` (`>=0.85` target), `MRR@10` (`>=0.80` target), `100%` citation accuracy, `0` allergen/expired/price violations |
