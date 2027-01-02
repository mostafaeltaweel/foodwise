# FoodWise AI — Living Project Context & Codebase Index

- **Last Updated:** `2027-01-02`
- **Current Milestone:** **MVP 1D + Omnichannel Store POS & Admin System Recovery (`0005_pos_and_system_recovery.sql`)** — All 6 role-gated portals live (`/`, `/picker`, `/dispatch`, `/driver`, `/pos`, `/admin`): in-store Cashier POS (`/pos` with shifts/Z-Report, HID barcode scanner, decimal weighed qty, hold/resume carts, split tender, 80mm thermal receipts, Food-Safety returns), `cashier` RBAC + `can_operate_pos`, unified Online+POS P&L, and 3-tier Admin System Recovery & Restart Center (`65/65` RLS tables).
- **Update Discipline (For Agents):** Read this file **FIRST** at session start instead of re-reading source, migration, or ETL files. Open individual files only when editing them or checking deep logic. Update this file **in-place** after every migration, new service/route, ETL run, or milestone. **NEVER write secrets, passwords, API keys, or tokens here.**

---

## 1. Cloud, Infrastructure & Environment

- **GitHub:** `https://github.com/mostafaeltaweel/foodwise.git` (`main`).
- **Supabase:** Project `foodwise-ai` (`pyqzmnjedcpetkrkbfql`, `eu-central-1`, PostgreSQL `17` + `pgvector`), URL `https://pyqzmnjedcpetkrkbfql.supabase.co`.
  - **IPv4 Transaction Pooler:** `aws-1-eu-central-1.pooler.supabase.com:6543` (**NOT** `aws-0`; requires `prepare_threshold=None` in `psycopg`, recommend `?sslmode=require`).
  - **RLS Coverage:** **`65/65`** `public` tables have RLS enabled (`0` disabled) · **Storage:** `product-media` (`2 MB`) + `pod-evidence` (`3 MB`) buckets (`jpeg/png/webp`, staff RBAC policies).
  - **Auth Reminder:** Keep `Site URL = https://foodwise.mostafa-eltaweel000.workers.dev` and `Redirect URLs = https://foodwise.mostafa-eltaweel000.workers.dev/**` + `http://localhost:5173/**` in Supabase Auth URL Configuration.
- **Backend Hosting (Live):** **`https://foodwise-ai-eta.vercel.app`** (Vercel Python 3.12 FastAPI on Fluid Compute, `Root Directory: backend`, `regions: ["fra1"]` Frankfurt co-located with Supabase `eu-central-1`, `/health` = `200 OK`, CORS exact-matched to `https://foodwise.mostafa-eltaweel000.workers.dev`; migrated off unreachable Render `*.onrender.com`).
- **Frontend Hosting (Live):** **`https://foodwise.mostafa-eltaweel000.workers.dev`** (Cloudflare Workers Static Assets, `Root Directory: frontend`, `npm run build`, SPA asset handling + `public/_headers`). `frontend/src/lib/api.ts` accepts `VITE_API_URL` or `VITE_API_BASE_URL` and defaults to `https://foodwise-ai-eta.vercel.app` in production builds.

---

## 2. Database Migrations & Live Data Inventory

### Applied Migrations (`database/migrations/` — 23 Files / 25 Applied on Supabase)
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
| `0003f_store_ops_and_admin_bi.sql` | Applied as 3 cohesive migrations (`core`, `functions`, `rls_grants`): dedicated `foodwise_ops` non-login/non-`BYPASSRLS` role, substitution proposal columns + `v_customer_order_items` (`security_invoker`), customer-approved substitution append support in triggers, `fn_authorized_daily_profit` (6-state P&L) + `v_daily_profit_summary` (`security_invoker`), `fn_find_profile_id_by_email` (`can_manage_staff` gated), `fn_is_any_active_store_staff`, and scoped `foodwise_ops` RLS policies. |
| `0003g_perf_indexes_and_rls_merge.sql` | Merges duplicate permissive `SELECT` policies for `foodwise_backend` on `public.stores` & `public.store_offers` (`0` duplicate warnings) and adds 19 covering FK indexes across commerce/ops tables. |
| `0003h_fix_checkout_grants_and_view_hardening.sql` | Grants `foodwise_backend` `SELECT (name_ar, name_en)` on `public.stores` (required by `security_invoker` `v_public_stores` during checkout) and revokes unintended write grants on read-only views (`v_customer_order_items`, `v_public_store_offers`) from `authenticated`. |
| `0003i_ops_catalog_rls_policies.sql` | Adds `FOR SELECT TO foodwise_ops USING (true)` RLS policies on the 7 public read-only catalog tables (`allergens`, `ingredients`, `ingredient_aliases`, `ingredient_allergens`, `products`, `product_allergens`, `product_ingredient_matches`) so `/picker` queue, `find_safe_substitutes`, `/admin` SKU margins, near-expiry, and waste logs return rows instead of silently filtering to 0. |
| `0003j_admin_catalog_banners_flags_observability.sql` | Fixes `fn_authorized_sku_margin()` to true `Gross Margin %`; extends `store_settings` (`free_delivery_threshold_egp`, `min_order_egp`, `store_is_open`, `feature_flags`); updates `fn_public_sellable_qty` for Simple Stock Mode & expands `v_public_stores`; adds `foodwise_ops` catalog write policies; creates `product-media` Storage bucket (`2 MB`, `jpeg/png/webp`) + RBAC policies, `store_banners`, `transactions_log` signup trigger, `app_error_logs`, and `customer_feedback` (`53/53` RLS). |
| `0003k_feedback_backend_returning_select.sql` | Grants `foodwise_backend` `SELECT` + owner-scoped `p_backend_feedback_select` RLS policy on `public.customer_feedback` so `INSERT ... RETURNING` works cleanly on `POST /api/v1/feedback`. |
| `0003l_order_lifecycle_finance_bulk_ops.sql` | Expands `orders` to 6 stages (`pending → confirmed → picking → packed → out_for_delivery → delivered` + driver fields), adds `require_manual_order_confirm` flag, creates `store_expenses` (Payroll/OpEx) & `supplier_purchases` (Cash Flow & Stock, zero double-counting), and updates `fn_authorized_daily_profit` (`55/55` RLS). |
| `0003m_orders_delivery_column_grants.sql` | Adds column-level `GRANT SELECT (dispatched_at, delivered_at, driver_name, driver_phone)` on `public.orders` to `authenticated, foodwise_backend` so customer `طلباتي` renders the 6-step tracking stepper and driver info cleanly. |
| `0003n_crm_notifications_offers_cancel.sql` | Enables `notifications` grants/RLS; adds `title_ar`/`title_en`/`max_uses_per_user`/`automation_rule_id` to `offers`; creates `offer_redemptions` & `store_offer_automations` (both RLS + FK indexes); adds `admin_reply`/`replied_at` to `customer_feedback`; adds `fn_update_customer_segment`, `enable_automated_offers` flag, and pre-pick cancellation support (`57/57` RLS). |
| `0003o_fix_cancel_and_offers_grants.sql` | Allows `foodwise_backend` to release `inventory_reservations` on owner pre-pick cancellation (`pending`/`confirmed` → `cancelled`, merged `p_backend_reservations_lock`), widens `orders`/`store_offers` policies to include `confirmed`, and adds minimal column-level `SELECT` on `products`/`profiles` for checkout offer evaluation. |
| `0004_mvp1d.sql` | Adds `delivery_failed` status & PoD/cost columns on `orders`, `sla_delivery_minutes`/`default_driver_trip_cost_egp` on `store_settings`, creates `delivery_assignments` (salted OTP hash, never exposed to `authenticated`), `driver_location_pings` (24h TTL, `en_route` only), `driver_cash_custody` (generated `shortage_egp`), `realtime.messages` private topic RLS, and `pod-evidence` Storage bucket (`60/60` RLS). |
| `0005_pos_and_system_recovery.sql` | Adds `cashier` role template & `can_operate_pos` permission, `client_app_version`/`maintenance_mode`/`last_system_restart_*` on `store_settings` + expanded `v_public_stores` (`security_invoker`), scoped `fn_find_customer_for_pos`, 5 RLS POS tables (`pos_shifts`, `pos_cash_movements`, `pos_sales`, `pos_sale_items` with column-revoked cost, `pos_sale_returns`), widens `waste_logs` insert policy, and unifies Online+POS inside `fn_authorized_daily_profit` (`65/65` RLS). |
| `0005b_harden_otp_and_tracking_grants.sql` | Security & live-map fix caught by E2E: revokes `delivery_otp_hash` & write grants on `delivery_assignments`/`driver_location_pings` from `authenticated`, and grants `SELECT (address_snapshot_json)` on `orders` to `authenticated` so customer `OrderTrackingCard` renders live Leaflet map under RLS. |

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
| `backend/app/config.py` | `Settings` (`cors_origins`, `usda_fdc_api_key`, `SecretStr` credentials, `AliasChoices` accepting `VITE_SUPABASE_*` fallback), `get_settings` |
| `backend/app/db.py` | `init_pool` (`prepare_threshold=None`), `db_transaction`, `rls_transaction`, `backend_write_transaction` (`SET LOCAL ROLE foodwise_backend`), `ops_write_transaction` (`SET LOCAL ROLE foodwise_ops`), `ping_db` |
| `backend/app/auth.py` | `AuthenticatedUser`, `verify_supabase_token`, `get_current_user`, `get_optional_user` |
| `backend/app/schemas.py` | Strict Pydantic v2 `Decimal` contracts across Customer, Household, Meal Planner, Storefront, Store Ops (`/picker`), Staff RBAC, Waste, Refunds, Margin Health & Commercial BI (`/admin`) |
| `backend/app/main.py` | All Customer, Pantry, Recipes, Copilot (`401` gated), Voice, Meal Planner CRUD, Storefront & Checkout endpoints + 27 new `/staff`, `/picker`, `/substitution-decision`, `/waste`, `/reconcile`, and `/admin` endpoints |
| `backend/app/services/store_ops.py` | `plan_split_batch_fefo`, `compute_substitution_price_diff`, `resolve_effective_permissions`, picker queue (role-checked), prepaid confirmation, barcode verify & split-batch FEFO allocation, pack freeze, 5-step allergen-safe substitution finder/proposer/customer responder, waste logging, inventory reconciliation |
| `backend/app/services/admin_bi.py` | `validate_no_escalation`, `compute_commercial_pnl_totals` (6-state, zero double-counting), `compute_rolling_forecast` (7/30d Low/Base/High), `compute_what_if_projection`, founding admin 1-time bootstrap, Staff RBAC by email, SKU margin health, batch receiving, near-expiry action center, append-only refund ledger (Food-Safety Return Rule), store settings, immutable audit logs |
| `backend/app/services/meal_planner.py` | Single lean `langgraph.graph.StateGraph` (`extract_intent → select_schedule → compute_costs → generate_explanation`), exact `Decimal` pack-ceiling vs. consumption cost, valid-only pantry subtraction, near-expiry rescue priority, store offer matching (no `cost_price_egp`), zero DB hold during LLM/embedding calls, and deterministic fallback |
| `backend/app/services/commerce.py` | Public stores (`v_public_stores`), Egyptian addresses, persistent carts, atomic `checkout_open_cart` (`foodwise_backend`, `Decimal` math, zero leaked cost), `list_household_orders` (includes substitution proposal details), idempotent `sync_order_to_inventory` (`rls_transaction` + `order_inventory_syncs`) |
| `backend/app/services/barcode.py` | Catalog-first lookup + `barcode_lookup_variants` (UPC-A/EAN-13/GTIN-14 leading-zero equivalence) + Open Food Facts v3→v2 global fallback (`product_name_ar/en/fr` chain, always `is_estimated=True, is_verified=False, latest_price=None`) |
| `backend/app/services/bulk_catalog.py` | Pure-stdlib Excel (`.xlsx` ZIP/XML) & `.csv` (UTF-8 BOM / cp1256) bulk product catalog parser with bilingual headers, image URL guard, and 2-step dry-run preview → apply. |
| `backend/app/services/crm.py` | Deterministic CRM segmentation (`classify_customer_segment`), pure `Decimal` best-offer selector (`compute_best_offer_discount`), SAVEPOINT-protected `send_notification`, notifications read/mark-read, targeted product/cart offers & `store_offer_automations` CRUD + post-delivery triggers. |
| `backend/app/services/logistics.py` & `backend/app/routers/logistics.py` | MVP 1D modular `APIRouter` + pure OTP (`secrets` + salted SHA-256 + `hmac.compare_digest`), `APT`/`ADT` SLA evaluation, `Decimal` COD custody settlement, Google Maps deep link, Dispatch board/assignment, Driver GPS/arrived/OTP/photo/fail, and Customer tracking/OTP refresh (14 routes). |
| `backend/app/services/pos.py` & `backend/app/routers/pos.py` | Omnichannel Store POS (`/pos`) & Admin System Recovery modular `APIRouter` (12 routes): pure `Decimal` totals/split tender/change due/Z-Report/proportional returns, FEFO/simple stock deduction, Food-Safety returns, **cash separation of duties** (discount/`paid_out`/refund locks + **Blind Cash Drop** on open shifts), zero cost leak, and 3-tier system recovery (`soft_recovery`, `force_client_reload`, optional `hard_redeploy` via `VERCEL_DEPLOY_HOOK_URL`). |
| `backend/app/services/observability.py` | Secret-redacting `sanitize_log_text`, `transactions_log` writer/lister, best-effort `app_error_logs` capture/resolve/purge (30d), and `customer_feedback` submit/list/update (+ customer reply notification). |
| `backend/app/services/{allergens,copilot,expiry,households,inventory,rag,rate_limit,store_inventory,storefront,units,voice}.py` | Core deterministic domain & grounded RAG services |

---

## 4. Frontend Codebase (`frontend/`)

- **Design System (`index.html`, `src/index.css`):** Warm orange gradient brand banner (`#F96302`), `Cairo` + `IBM Plex Sans Arabic`, 8pt spacing rhythm, `AR | EN` toggle (`src/lib/i18n.ts`, `RTL ↔ LTR`, synced with `profiles.preferred_lang`), inline voice mic button inside unified search bars (TTS removed).
- **Modules:**
  - `src/App.tsx`: Native SPA path routing (`/` | `/picker` | `/admin`), Staff Portal Switcher bar & Account Store Ops jump card; Header Cart button + `EN/AR` + Account; 6 customer views (`Assistant`, `Recipes`, `Store`, `Shopping`, `Pantry`, `Barcode`) + `Account & Family` hub; `Shopping → Pantry` auto-sync; `Universal Barcode Scanner` (safe 1-key `html5-qrcode` config + lens switch + photo scan).
  - `src/PickerPortal.tsx` (`/picker`): Bilingual fulfillment queue (`pending`/`confirmed`/`picking`/`packed`/`out_for_delivery`/`delivered`), manual confirm, pre-pick cancel (`can_cancel_orders`), start picking, barcode camera/manual verification + split-batch FEFO allocate, 5-step `SAFE_VERIFIED` substitution modal, pack freeze, dispatch/deliver, waste logger, and inventory reconciliation.
  - `src/AdminPortal.tsx` (`/admin`): One-time Founding Store Admin bootstrap card + **8 tabs** (`P&L & Forecast`, `Products & Stock`, `Finance & PO`, `CRM & Offers`, `Banners`, `Staff RBAC`, `Logs & Feedback`, `Settings & 12 Feature Flags`).
  - `src/components/admin/AdminCrmSection.tsx` & `src/components/NotificationsDrawer.tsx`: Customer segments + direct notification sender, targeted product/cart promo offers, automated post-delivery offer rules, and customer slide-over notifications panel.
  - `src/DispatchPortal.tsx` (`/dispatch`), `src/DriverPortal.tsx` (`/driver`) & `src/PosPortal.tsx` (`/pos`): Dispatch Kanban + SLA breach alerts + free **Leaflet/OpenStreetMap** fleet map + `COD Custody` settlement CSV; installable Mobile Driver PWA (`manifest.webmanifest`) + Google Maps link + Private Realtime GPS + `arrived_at_door` OTP/photo PoD + failure modal; Cashier POS with shifts/Z-Report, global HID barcode scanner, decimal qty cart, hold/resume carts, split tender, 80mm thermal print receipt, and Food-Safety returns.
  - `src/components/{LiveTrackingMap,OrderTrackingCard}.tsx`: Reusable Leaflet/OSM map + customer live tracking card inside `طلباتي` (hides map & displays on-demand 4-digit OTP at `arrived_at_door`).
  - `src/components/{ErrorBoundary,FeedbackModal}.tsx` & `src/lib/mediaUpload.ts`: Global sanitized error reporting, customer feedback modal, and direct Supabase Storage `product-media` / `pod-evidence` uploads.
  - `src/MealPlannerPanel.tsx`: Full AR/EN Lean `LangGraph` Meal & Pack-Cost Planner (`days`, `meals/day`, `budget`, presets, editable market prices, meal CRUD, saved plans).
  - `src/StorefrontPanel.tsx`: Top segmented switcher **`Products | My Orders`**, full-width responsive product grid, floating sticky Cart bar, slide-over **Cart & Checkout Drawer**, **`Approve / Reject Substitute`** alert cards in My Orders, and `"Order received — Add to Pantry"` idempotent sync button.
  - `src/FamilyHubPanel.tsx`: Full AR/EN household size stepper, member ages/birth years, newborns welcome, memorial archiving, per-member & deletable allergens.
  - `src/ShoppingListPanel.tsx`: Full AR/EN conversational voice/text dock, auto-sync toggle, progress bar, WhatsApp/clipboard export, `"Shop in store"` bridge.
  - `src/lib/{api,i18n,rbac,supabase,voiceAndShoppingNlp}.ts`: Typed API, bilingual helpers, role-scoped portal switcher & RBAC helpers (`getAllowedPortals`, `computeEffectivePermissions`), Supabase Auth, and Arabic voice/shopping NLP.
  - Crisp Portal Headers: **`Dispatch`**, **`Picker`**, **`BI&Admin`**, **`Driver & OTP`**, and **`POS`** — header switcher buttons are filtered strictly to each employee's authorized portals, and `/admin → Staff` renders a full inline 6-permission RBAC matrix with No-Escalation visual locks & portal previews.

---

## 5. Verification Baseline

- **Backend Unit & API Suite:** `uv run --directory backend pytest -q` → **`362 passed`** (`0` failed).
- **Live RAG & Safety Evals (`160` recipes):** `uv run --directory backend python tests/evals.py` → **`10/10 PASS`** (`Recall@5 = 1.0000`, `MRR@10 = 0.9333`, `Citation Accuracy = 1.0000`, `0` allergen/expiry/price violations).
- **Frontend Production Build:** `npm run build --prefix frontend` → **`0 errors, 0 warnings`**.

---

## 6. Next Roadmap Slices

1. **Expand Egyptian Store Catalog & Prices:** Grow Cairo flagship store beyond `30` offers toward `100–200` real SKUs (`product_ingredient_matches` + verified costs/prices) so meal-plan pack costing covers more recipes natively.
2. **Logistics & Live Tracking (`/dispatch` & `/driver` — `0004_mvp1d.sql`):** SLA timers (`APT`/`ADT`), Leaflet/OSM fleet map, Private Realtime GPS, hardened on-arrival PoD OTP, and driver COD cash custody settlement.
3. **Phase 2 ML Scale:** Colab personalized recipe re-ranker (`Food.com` + `user_recipe_interactions`), Time-Series forecasting (after 60–90 days real orders), Paymob/Fawry gateway, Web Push retention.
