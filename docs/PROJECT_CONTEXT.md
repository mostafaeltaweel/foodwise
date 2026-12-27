# FoodWise AI — Living Project Context & Codebase Index

- **Last Updated:** `2026-12-27`
- **Current Milestone:** **Phase 2B Customer App + Phase 3A Commerce Schema (`0003_mvp1c`) Live** — Full RTL Customer App (`المساعد`, `الوصفات`, `مشترياتي`, `مخزوني`, `الباركود`, `حسابي وأسرتي`) with UI/UX Pro Max design system, universal Arabic Voice (`MediaRecorder` + Gemini Audio transcription + TTS + deterministic Egyptian shopping NLP), camera barcode scanner (`html5-qrcode`), `ADR-001..006`, and `0003_mvp1c.sql` applied on Supabase (`47/47` RLS tables).
- **Update Discipline (For Agents):** Read this file **FIRST** at session start instead of re-reading source, migration, or ETL files. Open individual files only when editing them or checking deep logic. Update this file **in-place** (replace counts/tables — never append verbose logs) after every migration, new service/route, ETL run, or milestone. **NEVER write secrets, passwords, API keys, or tokens here.**

---

## 1. Cloud, Infrastructure & Environment

- **GitHub:** `https://github.com/mostafaeltaweel/foodwise.git` (`main`, tag `v0.2.0` on `1bea33b`).
- **Supabase:** Project `foodwise-ai` (`pyqzmnjedcpetkrkbfql`, `eu-central-1`, PostgreSQL `17` + `pgvector`), URL `https://pyqzmnjedcpetkrkbfql.supabase.co`.
  - **IPv4 Transaction Pooler:** `aws-1-eu-central-1.pooler.supabase.com:6543` (**NOT** `aws-0`; requires `prepare_threshold=None` in `psycopg`, recommend `?sslmode=require`).
  - **Security Linter (`get_advisors`):** `47/47` `public` tables have RLS enabled (`0` disabled), `0` critical/error schema issues (`INFO` on `evaluation_results` no-policy by design; dashboard `WARN` for optional Auth HaveIBeenPwned toggle).
- **Backend Hosting (Live):** **`https://foodwise-djb1.onrender.com`** (Render Free Docker Web Service, `Root Directory: backend`, `/health` = `200 OK`, CORS exact-matched to `https://foodwise.mostafa-eltaweel000.workers.dev`).
- **Frontend Hosting (Live):** **`https://foodwise.mostafa-eltaweel000.workers.dev`** (Cloudflare Workers Static Assets, `Root Directory: frontend`, `npm run build`, SPA asset handling + `public/_headers`).
  - **CRITICAL Cloudflare Build Variables (`Settings → Build → Variables and secrets`):** Must configure `VITE_API_URL=https://foodwise-djb1.onrender.com` (**note:** variable name is `VITE_API_URL`, NOT `VITE_API_BASE_URL`), `VITE_SUPABASE_URL`, and `VITE_SUPABASE_ANON_KEY` (`sb_publishable_...`) at **Build time**.

---

## 2. Database Migrations & Live Data Inventory

### Applied Migrations (`database/migrations/` — 6 Applied on Supabase)
| Migration | Scope |
| :--- | :--- |
| `0001_mvp1a.sql` | Core customer, household, inventory, catalog, prices, EU-14 allergens, storage tables + derived expiry `fn_derive_expiry_status` & `v_user_inventory_status`. |
| `0001b_mvp1a_hardening.sql` | RLS, view (`security_invoker`), and security hardening. |
| `0002_mvp1b.sql` | `recipes` (`pgvector` `vector(768)` HNSW + `fts_vector`), `recipe_ingredients`, dual-level allergen tables & `fn_evaluate_recipe_allergen`, `product_nutrition`, `product_ingredient_matches`, `user_recipe_interactions`, `evaluation_results`. |
| `0002b_profile_trigger.sql` | `app_private.fn_handle_new_auth_user()` trigger on `auth.users` (`SECURITY DEFINER`, `search_path=''`). |
| `0002c_recipes_media_and_source.sql` | Adds `public.recipes.image_url text NULL` and widens `recipes_source_check` to include `'themealdb'`. |
| `0003_mvp1c.sql` | `foodwise_backend` least-privilege role + `app_private.fn_caller_uid()`, `meal_plans`/`meal_plan_items`, `shopping_lists`/`shopping_list_items`, `stores`, `store_settings`, `staff_memberships` (5 roles + 5-key allowlist + no-escalation), `store_offers`, `store_inventory_batches`, `offers`, `customer_addresses`, `carts`/`cart_items`, `orders`/`order_items`, `inventory_reservations`, `order_item_batch_allocations`, `waste_logs`, `payment_reconciliation_events`, `refund_adjustment_ledger`, `audit_logs`, `transactions_log`, `notifications`, `push_subscriptions`, `security_invoker` views (`v_public_store_offers`, `v_customer_order_items`, `v_order_payment_reconciliation`, `v_sku_margin_health`), and column-level `REVOKE` on cost/internal quantities. |

### Architecture Decision Records (`docs/adr/` & `docs/engineering/`)
- `ADR-001` Modular Monolith & Phased Migrations · `ADR-002` Tenant Isolation, `security_invoker` Views & Staff RBAC · `ADR-003` Dual-Level 5-State Fail-Closed Allergens · `ADR-004` Derived Expiry, Verified Units & Confirmed FEFO · `ADR-005` Grounded Hybrid RAG & Zero-Math AI · `ADR-006` Financial Snapshots & Append-Only Refund Ledger · `docs/engineering/database-migration-runbook.md`.

### Live Verified Row Counts (Supabase `foodwise-ai`, 100% Real Data)
- `data_sources`: `5` · `allergens`: `14` · `unit_conversions`: `15` · `products`: `50` (GS1 Egypt `622...` with photos & ODbL metadata) · `product_allergens`: `9` · `product_nutrition`: `66` (`29` verified USDA FDC `20/20` staples) · `ingredients`: `103` · `ingredient_aliases`: `58` · `ingredient_allergens`: `1,094` · `food_storage_rules`: `1,208` (USDA FoodKeeper) · `recipes`: `30` (768-dim `gemini-embedding-001`) · `recipe_ingredients`: `287`.

---

## 3. Backend Codebase (`backend/app/` — 20 Routes)

| File | Key Exports & Responsibilities |
| :--- | :--- |
| `backend/app/config.py` | `Settings` (`cors_origins`, `SecretStr` credentials), `get_settings` |
| `backend/app/db.py` | `init_pool` (`prepare_threshold=None`), `db_transaction`, `rls_transaction`, `BACKEND_WRITE_ROLE`, `backend_write_transaction` (`SET LOCAL ROLE foodwise_backend`), `ping_db` |
| `backend/app/auth.py` | `AuthenticatedUser`, `verify_supabase_token`, `get_current_user` |
| `backend/app/schemas.py` | Strict Pydantic v2 `Decimal` contracts including enriched `ProductOut` (3 OFF images + license/tags), `InventoryBatchOut` (`ingredient_name_ar`), `StorefrontOfferOut`, `StoreInventoryReservationOut`, Phase 2A RAG/Copilot contracts, and `VoiceTranscribeRequest`/`VoiceTranscribeResponse` |
| `backend/app/main.py` | `create_app` — **20 routes**: `/health`, `GET /api/v1/ingredients`, `GET /api/v1/stores/{store_id}/offers`, `GET /api/v1/products/barcode/{ean}`, `GET/PATCH /api/v1/profile`, `GET/POST /api/v1/households`, `GET /members`, `GET/POST /dietary-constraints`, `GET/POST/PATCH /inventory`, `POST /inventory/deduct`, `POST /api/v1/prices`, `POST /api/v1/orders/{order_id}/checkout`, `POST /api/v1/recipes/search`, `POST /api/v1/copilot/ask`, `POST /api/v1/voice/transcribe` |
| `backend/app/services/store_inventory.py` | `reserve_checkout_inventory` (verifies `foodwise_backend` + `app_private.fn_caller_uid()`, UUID-sorted offer row locks, Cairo derived batch expiry check, idempotent retry) |
| `backend/app/services/storefront.py` | `list_public_stores`, `list_storefront_categories`, `list_storefront_offers`, `count_storefront_offers` (strictly via `v_public_store_offers`) |
| `backend/app/services/voice.py` | `normalize_audio_mime_type`, `decode_and_validate_audio` (2 MB cap), `transcribe_arabic_audio` (zero DB hold, multi-model fallback) |
| `backend/app/services/{allergens,barcode,copilot,expiry,households,inventory,rag,rate_limit,units}.py` | Core deterministic domain & grounded RAG services |

---

## 4. Frontend Codebase (`frontend/`)

- **Design System (`index.html`, `src/index.css`):** `Cairo` (`500–800` display) + `IBM Plex Sans Arabic` (`400–700` body, `line-height: 1.7`), warm Egyptian palette (`#F96302` brand, `#FAF7F2` canvas, `#15803D` safe), 8pt spatial rhythm, shimmer skeletons, tactile `scale(0.98)`, vendor chunk splitting (`vite.config.ts` → `@supabase/supabase-js` chunk + lazy `html5-qrcode` chunk), and Cloudflare `public/_headers` (`camera=(self), geolocation=(self), microphone=(self)`).
- **Modules:**
  - `src/App.tsx`: 5 main customer views (`المساعد`, `الوصفات`, `مشترياتي`, `مخزوني`, `الباركود`) + dedicated `حسابي وأسرتي` hub & 1-line Household Allergen Shield bar; `RecipeDetailModal` (in-pantry/near-expiry/missing badges + `+ أضف النواقص لمشترياتي` + steps + YouTube); `CopilotPanel` (multi-turn voice & text chat + TTS + `per_100g` USDA comparator + instant shopping bridge); `InventoryPanel` (storage filter tabs, freshness gauge bar, `"أنقذ قبل الانتهاء"`, 1-tap full consume); `BarcodePanel` (`html5-qrcode` camera + catalog `622` samples + local EGP price submission).
  - `src/ShoppingListPanel.tsx`: Conversational voice/text dock, animated shopping progress bar, WhatsApp/clipboard export, and 1-click `"انقل لمخزوني"` on bought items.
  - `src/lib/voiceAndShoppingNlp.ts`: Universal `MediaRecorder` → `/api/v1/voice/transcribe` hook, `ar-EG` `speechSynthesis` reader, and deterministic Egyptian Arabic multi-item shopping parser (fractions, quantities, units, buy/remove/read commands).
  - `src/lib/api.ts` & `src/lib/supabase.ts`: Typed API & Supabase Auth clients.

---

## 5. Verification Baseline

- **Backend Unit & API Suite:** `uv run --directory backend pytest -q` → **`282 passed`** (`16` test modules including `test_store_inventory.py` and `test_voice.py`).
- **Live RAG & Safety Evals:** `uv run --directory backend python tests/evals.py` → **`10/10 PASS`** (`Recall@5 = 1.0000`, `MRR@10 = 0.9333`, `Citation = 100%`, `0` allergen/expiry/price violations).
- **Frontend Production Build:** `npm run build --prefix frontend` → **`0 errors, 0 warnings`**.

---

## 6. Next Roadmap Slices

1. **Cloudflare Build Env Verification:** Ensure `VITE_API_URL`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_ANON_KEY` are set in Cloudflare Workers Build variables so `workers.dev` points to `foodwise-djb1.onrender.com`.
2. **Phase 3B (Store Commerce + `/picker` & `/admin` Slice):** Seed flagship store & founding admin bootstrap, customer Storefront/Cart-to-Order flow, `/picker` barcode + split-batch FEFO + 5-step Safe Substitution UI, `/admin` Staff RBAC + Margin/Profit BI + Near-Expiry Action Center, and Lean `LangGraph` pack-level meal/budget planner.
3. **Phase 4 (Logistics + `/dispatch` & `/driver` Slice):** `0004_mvp1d.sql` + Private Realtime GPS + Hardened PoD OTP + COD Cash Custody.
