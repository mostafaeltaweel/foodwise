# FoodWise AI — Living Project Context & Codebase Index

- **Last Updated:** `2026-12-22`
- **Current Milestone:** Phase 1 (Real Data ETL & Core Customer Backend) complete — pending Git Commit & Push → **Phase 2 (Hybrid RAG & Gemini Agent)**.
- **Update Discipline (For Agents):** Read this file **FIRST** at session start instead of re-reading source, migration, or ETL files. Open individual files only when editing them or checking deep logic. Update this file **in-place** (replace counts/tables — never append verbose logs) after every migration, new service/route, ETL run, or milestone. **NEVER write secrets, passwords, API keys, or tokens here.**

---

## 1. Cloud, Infrastructure & Environment

- **GitHub:** `https://github.com/mostafaeltaweel/foodwise.git` (`main`, last pushed commit `6b248ea`; untracked Phase 1 files pending push: `backend/tests/test_allergens.py`, `backend/tests/test_rate_limit.py`, `database/migrations/0002c_recipes_media_and_source.sql`, `etl/`, `docs/PROJECT_CONTEXT.md`).
- **Supabase:** Project `foodwise-ai` (`pyqzmnjedcpetkrkbfql`, `eu-central-1`, PostgreSQL `17.12` + `pgvector`), URL `https://pyqzmnjedcpetkrkbfql.supabase.co`.
  - **IPv4 Transaction Pooler:** `aws-1-eu-central-1.pooler.supabase.com:6543` (**NOT** `aws-0`; requires `prepare_threshold=None` in `psycopg`).
  - **Security Linter (`get_issues`):** `0 warnings / 0 critical / 0 unindexed FKs` (only intentional `info` on `public.evaluation_results` RLS enabled with no policies).
- **Backend Hosting Target:** Render Free Docker Web Service (`Frankfurt EU Central`, `Root Directory: backend`, `Health Check: /health`) — live URL pending user setup.
- **Frontend Hosting Target:** Cloudflare Pages (Unified React + TypeScript + Tailwind RTL PWA for `/`, `/picker`, `/dispatch`, `/driver`, `/admin`).
- **Local Docker:** Not running locally; verification uses mocked `pytest` + live Supabase pooler checks.
- **`.env` Keys Configured (names only):** `APP_ENV`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `DEFAULT_TIMEZONE=Africa/Cairo`, `DB_POOL_MIN_SIZE=1`, `DB_POOL_MAX_SIZE=10`, `CORS_ORIGINS=http://localhost:5173`, `DATABASE_URL` (URL-encoded password on `aws-1:6543`), `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-4-hydrogen`, `GEMINI_EMBEDDING_MODEL=gemini-embedding-001`, `EMBEDDING_DIMENSIONS=768`, `OPEN_FOOD_FACTS_BASE_URL`, `HTTP_TIMEOUT_SECONDS`. Optional future key: `USDA_FDC_API_KEY`.

---

## 2. Database Migrations & Live Data Inventory

### Applied Migrations (`database/migrations/`)
| Migration | Scope |
| :--- | :--- |
| `0001_mvp1a.sql` | Core customer, household, inventory, catalog, prices, EU-14 allergens, storage tables + derived expiry `fn_derive_expiry_status` & `v_user_inventory_status`. |
| `0001b_mvp1a_hardening.sql` | RLS, view (`security_invoker`), and security hardening. |
| `0002_mvp1b.sql` | `recipes` (`pgvector` `vector(768)` HNSW + `fts_vector`), `recipe_ingredients`, dual-level allergen tables & `fn_evaluate_recipe_allergen`, `product_nutrition`, `product_ingredient_matches`, `user_recipe_interactions`, `evaluation_results`. |
| `0002b_profile_trigger.sql` | `app_private.fn_handle_new_auth_user()` trigger on `auth.users` (`SECURITY DEFINER`, `search_path=''`, forces `customer_segment='new'`, sanitizes `preferred_lang`). |
| `0002c_recipes_media_and_source.sql` | Adds `public.recipes.image_url text NULL` and widens `recipes_source_check` to include `'themealdb'`. |

### Live Verified Row Counts (Supabase `foodwise-ai`, 100% Real Data)
| Table | Rows | Notes |
| :--- | ---: | :--- |
| `data_sources` | `4` | `open_food_facts_egypt`, `usda_fdc`, `usda_foodkeeper`, `themealdb` |
| `allergens` | `14` | EU-14 reference table |
| `unit_conversions` | `5` | Universal SI conversions (`is_verified=true`) |
| `products` | `50` | Authentic Egyptian GS1 `622...` SKUs (`50/50` HTTPS photos & `source_url`) |
| `product_allergens` | `9` | Explicit `contains`/`may_contain` only (zero fabricated `free_of`) |
| `product_nutrition` | `45` | `37` OFF `as_sold` (`is_estimated=true`) + `8` USDA FDC verified (`raw`/`cooked`/`as_sold`) |
| `ingredients` | `112` | `20` Egyptian staples + `92` recipe ingredients |
| `ingredient_aliases` | `58` | AR / EN / Egyptian `arz` aliases |
| `ingredient_allergens` | `88` | Includes `9` verified `contains` on staples |
| `food_storage_rules` | `1,208` | Official USDA FSIS FoodKeeper v128 (`183` linked to staples) |
| `recipes` | `30` | `8` Egyptian with Arabic titles, `30/30` HTTPS photos, `30/30` 768-dim `gemini-embedding-001` vectors |
| `recipe_ingredients` | `287` | `87` verified SI units, `200` flagged `[UNVERIFIED_UNIT]` |

---

## 3. Backend Codebase & Symbol Index (`backend/app/`)

Build files: `backend/Dockerfile` (`python:3.12-slim`, `uv:0.13.1`, non-root `appuser`, `HEALTHCHECK` on `/health`), `backend/pyproject.toml` (`asyncio_default_fixture_loop_scope = "function"`).

| File | Exported Classes & Functions |
| :--- | :--- |
| `backend/app/config.py` | `Settings` (validated `cors_origins: Annotated[list[str], NoDecode]`), `get_settings` |
| `backend/app/db.py` | `init_pool` (`dict_row`, `prepare_threshold=None`), `get_pool`, `close_pool`, `db_transaction`, `rls_transaction`, `ping_db` |
| `backend/app/auth.py` | `AuthenticatedUser`, `AuthInvalidTokenError`, `AuthServiceUnavailableError`, `extract_bearer_token`, `verify_supabase_token`, `get_current_user` |
| `backend/app/schemas.py` | `HealthResponse`, `IngredientOut`, `UnitConversionOut`, `ProductOut`, `ProductPriceCreate`, `ProductPriceOut`, `BarcodeLookupResponse`, `ProfileUpdate`, `ProfileOut`, `HouseholdCreate`, `HouseholdOut`, `HouseholdMemberOut`, `DietaryConstraintCreate`, `DietaryConstraintOut`, `InventoryBatchCreate`, `InventoryBatchUpdate`, `InventoryBatchOut`, `ConsumptionDeductionCreate`, `ConsumptionLogOut` |
| `backend/app/main.py` | `InventoryDeductionOut`, `get_db_pool`, `create_app` (CORS + rate-limit + error handlers + 15 routes) |
| `backend/app/services/allergens.py` | `AllergenDeclaration`, `RecipeIngredientRef`, `AllergenEvaluation`, `format_allergen_notice_ar`, `classify_ingredient_allergen`, `classify_allergen_pair`, `aggregate_safety_states`, `extract_active_allergen_codes`, `evaluate_recipe_allergen`, `evaluate_recipe_for_allergens` |
| `backend/app/services/barcode.py` | `normalize_barcode`, `parse_off_pack_size`, `lookup_barcode_in_db`, `fetch_open_food_facts`, `resolve_barcode` |
| `backend/app/services/expiry.py` | `cairo_today`, `derive_expiry_status`, `days_until_expiry`, `sort_fefo_valid_batches`, `filter_near_expiry_valid_batches` |
| `backend/app/services/households.py` | `ProfileNotFoundError`, `get_profile`, `update_profile`, `create_household`, `list_households`, `list_household_members`, `list_dietary_constraints`, `add_dietary_constraint`, `resolve_effective_constraints`, `submit_user_price_observation` |
| `backend/app/services/inventory.py` | `InventoryNotFoundError`, `UnsafeBatchDeductionError`, `InsufficientInventoryError`, `search_ingredients`, `list_household_inventory`, `add_inventory_batch`, `update_inventory_batch`, `propose_fefo_deduction`, `deduct_inventory_batch` |
| `backend/app/services/rate_limit.py` | `RateLimitExceededError`, `SlidingWindowRateLimiter`, `extract_client_ip`, `enforce_ip_rate_limit`, `enforce_user_rate_limit` |
| `backend/app/services/units.py` | `UnverifiedUnitConversionError`, `convert_to_canonical`, `fetch_conversions_for_unit` |

---

## 4. Active FastAPI Endpoints (`backend/app/main.py` — 15 Routes)

| Method | Path | Handler | Guard / Notes |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | `health_check` | Public |
| `GET` | `/api/v1/ingredients` | `get_ingredients` | Public, IP rate-limited (`60/min`) |
| `GET` | `/api/v1/products/barcode/{ean}` | `get_product_by_barcode` | Public, IP rate-limited (`30/min`), closes DB conn before OFF HTTP call |
| `GET` | `/api/v1/profile` | `get_my_profile` | Auth + RLS |
| `PATCH` | `/api/v1/profile` | `patch_my_profile` | Auth + RLS (`full_name`, `phone`, `preferred_lang` only) |
| `POST` | `/api/v1/households` | `post_household` | Auth + RLS |
| `GET` | `/api/v1/households` | `get_households` | Auth + RLS |
| `GET` | `/api/v1/households/{household_id}/members` | `get_household_members` | Auth + RLS |
| `GET` | `/api/v1/households/{household_id}/dietary-constraints` | `get_dietary_constraints` | Auth + RLS |
| `POST` | `/api/v1/households/{household_id}/dietary-constraints` | `post_dietary_constraint` | Auth + RLS (owner only) |
| `GET` | `/api/v1/households/{household_id}/inventory` | `get_inventory` | Auth + RLS |
| `POST` | `/api/v1/households/{household_id}/inventory` | `post_inventory_batch` | Auth + RLS |
| `PATCH` | `/api/v1/households/{household_id}/inventory/{batch_id}` | `patch_inventory_batch` | Auth + RLS |
| `POST` | `/api/v1/households/{household_id}/inventory/deduct` | `post_inventory_deduction` | Auth + RLS |
| `POST` | `/api/v1/prices` | `post_price_observation` | Auth + RLS |

---

## 5. ETL Pipelines (`etl/`) & Raw Snapshots (`data/raw/`, gitignored)

| Script | Source & Notes | Snapshot SHA-256 |
| :--- | :--- | :--- |
| `etl/ingest_open_food_facts.py` | `eg.openfoodfacts.org/api/v2/search`, `--egypt-prefix-only` (`622`), rejects digit-only/barcode names | `4df18e216d69...` |
| `etl/ingest_usda_and_foodkeeper.py` | `fsis.usda.gov/shared/data/EN/foodkeeper.json` + USDA FDC (`Foundation,SR Legacy`, strict meat/state guard) | `037df0d30112...` |
| `etl/ingest_recipes.py` | TheMealDB API v1 + `gemini-embedding-001` (`768`-dim), `--limit 30 --use-cache` | `a661c37c00fb...` |

---

## 6. Verification Baseline (`backend/tests/`)

- **Command:** `uv run --directory backend pytest -q` → **`203 passed, 0 warnings`**
- **Test Modules (12):** `test_allergens`, `test_api`, `test_auth`, `test_barcode`, `test_config`, `test_db`, `test_expiry`, `test_households`, `test_inventory`, `test_rate_limit`, `test_schemas`, `test_units`.
- **Live SQL Verified (2026-12-22):** Arabic FTS (`fts_vector` matches `'كشري'`), dual-level allergen SQL (`BLOCKED_CONTAINS` on `sesame`/`gluten`/`eggs`; fail-closed `UNKNOWN` on unreviewed `peanuts`), `pgvector` HNSW cosine search (top 6 neighbors of `كشري مصري` all Egyptian).

---

## 7. Known Quirks, Pitfalls & Open Gaps

- **Supabase Pooler:** Always use `aws-1-eu-central-1.pooler.supabase.com:6543` with `prepare_threshold=None` and URL-encoded password (`@` → `%40`).
- **Recipes FTS Column:** Column name on `public.recipes` is **`fts_vector`** (NOT `search_vector`).
- **Gemini Models:** `gemini-embedding-001` (`768`-dim) works reliably; `GEMINI_MODEL=gemini-4-hydrogen` showed transient `503 UNAVAILABLE` (add fallback model in Phase 2); `gemini-2.5-flash-lite` returned `404`.
- **Data Hygiene Gaps:** `92` new TheMealDB ingredients lack allergen reviews (safely return `UNKNOWN` fail-closed); `200/287` recipe measures are `[UNVERIFIED_UNIT]`; `21` USDA FDC nutrition rows pending optional free `USDA_FDC_API_KEY`.
- **Pending Ops & Tests:** Live Render `/health` URL not yet shared/verified; `test_api.py` permanent tests not yet expanded for `profile`, `ingredients`, `PATCH inventory`, and `429 Rate Limit`.

---

## 8. Roadmap Status

- **Phase 0** — Domain model + MVP 1A/1B migrations + core customer backend: **Done**
- **Phase 1** — `test_rate_limit.py`, `test_allergens.py`, `0002c`, Real Data ETL (OFF + USDA + TheMealDB + Embeddings): **Done (pending Git Commit & Push)**
- **Phase 2** — Hybrid RAG (`backend/app/services/rag.py`), `per_100g`, Gemini Structured Outputs + fallback, lean `LangGraph`, `backend/tests/evals.py`: **Next**
- **Phase 3** — `0003_mvp1c.sql` Store Commerce, Split-Batch FEFO, Safe Substitution, Admin BI & RBAC
- **Phase 4** — `0004_mvp1d.sql` Dispatch Tower, Driver PWA, 4-Layer Private GPS, PoD OTP & COD Custody
- **Phase 5** — Unified React + TypeScript + Tailwind RTL PWA on Cloudflare Pages + E2E launch
