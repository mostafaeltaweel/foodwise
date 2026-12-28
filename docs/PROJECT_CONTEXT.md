# FoodWise AI — Living Project Context & Codebase Index

- **Last Updated:** `2026-12-28`
- **Current Milestone:** **Phase 3C Customizable Meal Planner, Market Price Book, Custom Pantry, 388/388 Arabic Ingredients, Universal Voice & Barcode Camera Fix** — Bilingual (`AR / EN`, `RTL ↔ LTR`) Customer App with strict login gates, customizable Lean `LangGraph` Meal Planner (`خطتي / Meal Plan`) with editable real-market pack prices & household price book (`household_ingredient_prices`), full meal CRUD + allergy-safe swap picker, **388/388** Egyptian-Arabic localized ingredients (`114` `arz` aliases) + Arabic-normalized search, free-form fail-closed custom pantry items (`custom-pantry-*` sentinels), inline voice mic in every search bar, serialized Barcode camera transition lock, and **`50/50`** RLS tables on Supabase.
- **Update Discipline (For Agents):** Read this file **FIRST** at session start instead of re-reading source, migration, or ETL files. Open individual files only when editing them or checking deep logic. Update this file **in-place** after every migration, new service/route, ETL run, or milestone. **NEVER write secrets, passwords, API keys, or tokens here.**

---

## 1. Cloud, Infrastructure & Environment

- **GitHub:** `https://github.com/mostafaeltaweel/foodwise.git` (`main`).
- **Supabase:** Project `foodwise-ai` (`pyqzmnjedcpetkrkbfql`, `eu-central-1`, PostgreSQL `17` + `pgvector`), URL `https://pyqzmnjedcpetkrkbfql.supabase.co`.
  - **IPv4 Transaction Pooler:** `aws-1-eu-central-1.pooler.supabase.com:6543` (**NOT** `aws-0`; requires `prepare_threshold=None` in `psycopg`, recommend `?sslmode=require`).
  - **RLS Coverage:** **`50/50`** `public` tables have RLS enabled (`0` disabled).
  - **Auth Reminder:** Keep `Site URL = https://foodwise.mostafa-eltaweel000.workers.dev` and `Redirect URLs = https://foodwise.mostafa-eltaweel000.workers.dev/**` + `http://localhost:5173/**` in Supabase Auth URL Configuration.
- **Backend Hosting (Live):** **`https://foodwise-djb1.onrender.com`** (Render Free Docker Web Service, `Root Directory: backend`, `/health` = `200 OK`, CORS exact-matched to `https://foodwise.mostafa-eltaweel000.workers.dev`).
- **Frontend Hosting (Live):** **`https://foodwise.mostafa-eltaweel000.workers.dev`** (Cloudflare Workers Static Assets, `Root Directory: frontend`, `npm run build`, SPA asset handling + `public/_headers`). `frontend/src/lib/api.ts` accepts `VITE_API_URL` or `VITE_API_BASE_URL` and defaults to `https://foodwise-djb1.onrender.com` in production builds.

---

## 2. Database Migrations & Live Data Inventory

### Applied Migrations (`database/migrations/` — 10 Applied on Supabase)
| Migration | Scope |
| :--- | :--- |
| `0001_mvp1a.sql` | Core customer, household, inventory, catalog, prices, EU-14 allergens, storage tables + derived expiry `fn_derive_expiry_status` & `v_user_inventory_status`. |
| `0001b_mvp1a_hardening.sql` | RLS, view (`security_invoker`), and security hardening. |
| `0002_mvp1b.sql` | `recipes` (`pgvector` `vector(768)` HNSW + `fts_vector`), `recipe_ingredients`, dual-level allergen tables & `fn_evaluate_recipe_allergen`, `product_nutrition`, `product_ingredient_matches`, `user_recipe_interactions`, `evaluation_results`. |
| `0002b_profile_trigger.sql` | `app_private.fn_handle_new_auth_user()` trigger on `auth.users` (`SECURITY DEFINER`, `search_path=''`). |
| `0002c_recipes_media_and_source.sql` | Adds `public.recipes.image_url text NULL` and widens `recipes_source_check` to include `'themealdb'`. |
| `0003_mvp1c.sql` | `foodwise_backend` role + column-level grants, `meal_plans`, `shopping_lists`, `stores`, `store_settings`, `staff_memberships`, `store_offers`, `store_inventory_batches`, `offers`, `customer_addresses`, `carts`/`cart_items`, `orders`/`order_items`, `inventory_reservations`, `order_item_batch_allocations`, `waste_logs`, `payment_reconciliation_events`, `refund_adjustment_ledger`, `audit_logs`, `transactions_log`, `notifications`, `push_subscriptions`, `security_invoker` views, and column-level `REVOKE` on cost/internal quantities. |
| `0003b_household_profiles.sql` | `household_member_profiles` (ages, birth years, memorial archive statuses) + `member_profile_id` on `user_dietary_constraints` + scoped unique indexes. |
| `0003c_public_stores_view.sql` | `app_private.fn_public_delivery_fee(uuid)` + `public.v_public_stores` (`security_invoker = true`) exposing active store metadata & delivery fee without exposing internal `store_settings`. |
| `0003d_order_inventory_sync.sql` | Append-only `public.order_inventory_syncs` ledger (`SELECT`/`INSERT` RLS for household members) keeping `public.orders` strictly immutable. |
| `0003e_custom_pantry_and_market_prices.sql` | Adds `user_inventory.custom_item_name` + 3 inactive allergen-unclassified `custom-pantry-*` sentinels (`v_user_inventory_status` recreated `security_invoker`), RLS-protected `public.household_ingredient_prices` market price book, `shopping_list_items.pricing_source`/`pack_size_value`, and allows active household members to edit existing household meal plans. |

### Architecture Decision Records (`docs/adr/` & `docs/engineering/`)
- `ADR-001` Modular Monolith & Phased Migrations · `ADR-002` Tenant Isolation, `security_invoker` Views & Staff RBAC · `ADR-003` Dual-Level 5-State Fail-Closed Allergens · `ADR-004` Derived Expiry, Verified Units & Confirmed FEFO · `ADR-005` Grounded Hybrid RAG & Zero-Math AI · `ADR-006` Financial Snapshots & Append-Only Refund Ledger · `docs/engineering/database-migration-runbook.md`.

### Live Verified Row Counts (Supabase `foodwise-ai`, 100% Real Data)
- `recipes`: **`160`** (`0` NULL `768-dim` `gemini-embedding-001` embeddings; `160/160` HTTPS photos)
- `recipe_ingredients`: **`1,605`** (`668` verified units, `72` taste-only, `865` unverified)
- `ingredients`: **`388`** (**`0`** non-Arabic active `name_ar`; **`114`** Egyptian `arz` aliases) · `ingredient_allergens`: **`1,343`** · `data_sources`: **`8`**
- `product_nutrition`: **`92`** (**`55`** verified USDA FDC raw/cooked rows across `40` staples)
- `food_storage_rules`: **`1,208`** (USDA FoodKeeper; `276` linked to staples)
- `store_offers`: **`30`** (Flagship Cairo store `FoodWise Market — Cairo`, `delivery_fee_egp: 25.00`, **`30/30`** primary `product_ingredient_matches`)
- `products`: **`50`** (GS1 Egypt `622...`) · `allergens`: **`14`** · `unit_conversions`: **`15`**

---

## 3. Backend Codebase (`backend/app/`)

| File | Key Exports & Responsibilities |
| :--- | :--- |
| `backend/app/config.py` | `Settings` (`cors_origins`, `usda_fdc_api_key`, `SecretStr` credentials), `get_settings` |
| `backend/app/db.py` | `init_pool` (`prepare_threshold=None`), `db_transaction`, `rls_transaction`, `backend_write_transaction` (`SET LOCAL ROLE foodwise_backend`), `ping_db` |
| `backend/app/auth.py` | `AuthenticatedUser`, `verify_supabase_token`, `get_current_user`, `get_optional_user` |
| `backend/app/schemas.py` | Strict Pydantic v2 `Decimal` contracts including `InventoryBatchOut` (`ingredient_name_ar`/`en`), `OrderOut` (`inventory_synced`), `OrderInventorySyncOut`, `PublicStoreOut`, `CartOut`, `CustomerAddressOut`, `HouseholdMemberProfileOut` |
| `backend/app/main.py` | `/health`, `GET /api/v1/stores`, `GET /stores/{id}/categories`, `GET /stores/{id}/offers`, `GET/POST/DELETE /addresses`, `GET/PUT/DELETE /cart...`, `POST /checkout`, `GET /orders`, `POST /orders/{order_id}/sync-inventory`, **`POST /households/{id}/meal-plans/generate`**, **`GET /households/{id}/meal-plans`**, `GET /products/barcode/{ean}`, `GET/PATCH /profile`, `GET/POST/PATCH /households`, `/member-profiles`, `GET/POST/DELETE /dietary-constraints`, `/recipe-interactions`, `/inventory`, `/inventory/deduct`, `POST /prices`, `POST /recipes/search` (`top_k <= 200`), `POST /copilot/ask` (strictly requires JWT `401`), `POST /voice/transcribe` |
| `backend/app/services/meal_planner.py` | Single lean `langgraph.graph.StateGraph` (`extract_intent → select_schedule → compute_costs → generate_explanation`), exact `Decimal` pack-ceiling vs. consumption cost, valid-only pantry subtraction, near-expiry rescue priority, store offer matching (no `cost_price_egp`), zero DB hold during LLM/embedding calls, and deterministic fallback |
| `backend/app/services/commerce.py` | Public stores (`v_public_stores`), Egyptian addresses, persistent carts, atomic `checkout_open_cart` (`foodwise_backend`, `Decimal` math, zero leaked cost), `list_household_orders`, idempotent `sync_order_to_inventory` (`rls_transaction` + `order_inventory_syncs`) |
| `backend/app/services/barcode.py` | Catalog-first lookup + UPC-A/EAN-13/GTIN-14 leading-zero equivalence + Open Food Facts v3→v2 global fallback (`product_name_ar/en/fr` chain, always `is_estimated=True, is_verified=False, latest_price=None`) |
| `backend/app/services/{allergens,copilot,expiry,households,inventory,rag,rate_limit,store_inventory,storefront,units,voice}.py` | Core deterministic domain & grounded RAG services |

---

## 4. Frontend Codebase (`frontend/`)

- **Design System (`index.html`, `src/index.css`):** Warm orange gradient brand banner (`#F96302`), `Cairo` + `IBM Plex Sans Arabic`, 8pt spacing rhythm, `AR | EN` toggle (`src/lib/i18n.ts`, `RTL ↔ LTR`, synced with `profiles.preferred_lang`), inline voice mic button inside unified search bars (TTS removed).
- **Modules:**
  - `src/App.tsx`: Header Cart button + `EN/AR` + Account; 6 customer views (`Assistant` [strict login lock screen], `Recipes`, `Store`, `Shopping`, `Pantry`, `Barcode`) + `Account & Family` hub (with Auth recovery/reset/change password + `My Store Orders` shortcut); automatic `Shopping → Pantry` sync toggle (safe unit matching + toast); `onOrderPlaced` auto-checks matching shopping items; empty-pantry restock links; **Universal Barcode Scanner** (12 1D/2D formats, native `BarcodeDetector`, rear-main lens picker + switch lens, torch toggle, native autofocus photo scan, actionable `not_found` add card).
  - `src/MealPlannerPanel.tsx`: Full AR/EN Lean `LangGraph` Meal & Pack-Cost Planner (`days`, `meals/day`, `budget`, 10 live cuisines, `Use It Before You Lose It` rescues, Actual Pack Purchase Cost vs. Recipe Consumption Cost cards, day-by-day meal schedule, missing pack table, 1-click Shopping List & Store Cart bridges, and saved plan history).
  - `src/StorefrontPanel.tsx`: Top segmented switcher **`Products | My Orders`**, full-width responsive product grid, floating sticky Cart bar, slide-over **Cart & Checkout Drawer** (COD / InstaPay / Wallet + Egyptian addresses), and Orders `"Order received — Add to Pantry"` idempotent sync button.
  - `src/FamilyHubPanel.tsx`: Full AR/EN household size stepper, member ages/birth years, newborns welcome, memorial archiving, per-member & deletable allergens.
  - `src/ShoppingListPanel.tsx`: Full AR/EN conversational voice/text dock, auto-sync toggle, progress bar, WhatsApp/clipboard export, `"Shop in store"` bridge.
  - `src/lib/{api,i18n,supabase,voiceAndShoppingNlp}.ts`: Typed API, bilingual helpers, Supabase Auth, and Arabic voice/shopping NLP.

---

## 5. Verification Baseline

- **Backend Unit & API Suite:** `uv run --directory backend pytest -q` → **`315 passed`** (`0` failed).
- **Live RAG & Safety Evals (`160` recipes):** `uv run --directory backend python tests/evals.py` → **`10/10 PASS`** (`Recall@5 = 1.0000`, `MRR@10 = 0.9333`, `Citation Accuracy = 1.0000`, `0` allergen/expiry/price violations).
- **Frontend Production Build:** `npm run build --prefix frontend` → **`0 errors, 0 warnings`**.

---

## 6. Next Roadmap Slices

1. **Lean LangGraph Meal & Pack-Cost Planner (`Phase 3B`):** Deterministic missing-ingredient calculator & Actual Pack Purchase Cost vs. Recipe Consumption Cost grounded over the `160` recipes + `30` Cairo store offers.
2. **Store Ops & Admin BI Portals (`/picker` & `/admin`):** Picking barcode verify, `Split-Batch FEFO` allocation, 5-step safe substitution, Staff RBAC allowlist, and Margin/Profit/Shrinkage BI dashboard.
3. **Logistics & Live Tracking (`/dispatch` & `/driver` — `0004_mvp1d.sql`):** SLA timers, Private Realtime GPS, hardened PoD OTP, and driver COD cash custody.
