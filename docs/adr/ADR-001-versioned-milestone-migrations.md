# ADR-001: Versioned, Backward-Compatible Database Migrations

- **Status:** Accepted
- **Date:** 2026-12-23
- **Decision scope:** PostgreSQL schema evolution for FoodWise AI
- **Related:** [Domain model](../domain_model.md), [MVP 1A migration](../../database/migrations/0001_mvp1a.sql), [MVP 1B migration](../../database/migrations/0002_mvp1b.sql)

## Context

FoodWise AI is a modular monolith with three bounded contexts: canonical food knowledge, household intelligence, and store commerce and fulfillment. Those contexts share identifiers and safety rules, while their product capabilities are delivered in customer-first milestones.

The schema must evolve without coupling the first customer release to tables needed only by later store and delivery milestones. It must also preserve existing household, catalog, recipe, and inventory data as new capabilities are added. Schema changes affect API contracts, Row-Level Security (RLS), database views, column grants, and operational data, so an unreviewed or breaking change can expose data or interrupt a live service.

The domain model maps the planned milestones to migrations `0001` through `0004`. The repository currently contains migration files through `0002c`; this records repository contents only and does not establish which migrations are applied in a hosted database.

## Decision

FoodWise AI will evolve its PostgreSQL schema through ordered, versioned migrations aligned with product milestones. Each migration must be backward-compatible with the application version that can run during its rollout.

The migration sequence is:

1. `0001_mvp1a` — customer identity, households, home inventory, canonical catalog, and price history.
2. `0002_mvp1b` — food knowledge, dual-level allergen data, recipes, nutrition, and retrieval support.
3. `0003_mvp1c` — meal planning, shopping, store operations, fulfillment, and commercial reporting.
4. `0004_mvp1d` — dispatch, driver operations, delivery proof, location checkpoints, and cash custody.

Follow-up migrations such as hardening or media changes may use a clear suffix, as the current `0001b`, `0002b`, and `0002c` files do. Migration identifiers must remain unique and ordered; an identifier must never be reused for a different change.

The following rules apply:

- Add tables and capabilities when their milestone begins. Do not create speculative, unused future tables.
- Treat a migration as immutable after it has been applied to a shared environment. Make later changes in a new migration.
- Prefer an expand, migrate, switch, and contract sequence for changes that cannot be made safely in one backward-compatible step.
- Execute migrations only through an approved migration runner. The runner must record each migration identifier, checksum, environment, execution timestamp, and outcome. It must reject reuse of an identifier with a different checksum and must not silently rerun a migration recorded as successful.
- Do not remove a column or database object while a supported application version depends on it. Do not change a column type in a way that breaks a supported API or application version; use a staged compatible change instead.
- Do not enforce a new `NOT NULL` constraint until existing rows have been backfilled and validated. Review the access impact of every RLS policy change and test it under the affected database roles.
- Run large data backfills in bounded batches with progress tracking, retry-safe behavior, and validation before enforcing dependent constraints. Define environment-specific batch sizing in the operational runbook.
- Include relevant constraints, indexes, RLS policies, view security settings, and column grants with the capability that needs them. A table is not complete merely because its columns exist.
- Update the domain model before writing a migration for a new milestone.
- Treat a rollback as an operational recovery plan. Do not use a destructive reverse migration where it could discard customer or commerce data; verify backup restoration or a forward repair path instead.

### Application and schema compatibility

Compatibility is a release gate, not an assumption. Before deployment, test the application versions that may overlap during rollout against the schema versions they may encounter.

The following matrix illustrates the expected expand-and-contract pattern. It describes a generic rollout and is **not** a statement about FoodWise AI's currently deployed application or database versions.

| Application version | Database schema | Expected |
| :--- | :--- | :--- |
| `vN` | `schema N` | Supported |
| `vN` | `schema N+1 expanded` | Supported |
| `vN+1` | `schema N+1 expanded` | Supported |
| `vN+1` | `schema N+1 contracted` | Supported after old-version retirement |
| `vN` | `schema N+1 contracted` | Unsupported; contract only after `vN` is retired |

### Migration failure strategy

- Prefer transactional migrations so a failed migration can roll back as a unit.
- If a PostgreSQL operation cannot run in a transaction block, such as `CREATE INDEX CONCURRENTLY`, isolate and identify that operation explicitly. The runner and recovery procedure must account for partial completion.
- On failure, stop rollout, inspect the database state and runner record, and determine which statements completed before retrying. Never blindly rerun a partially applied non-transactional migration.
- Recovery must be retry-safe and use a reviewed forward fix when the schema has already changed. Verify that a usable backup exists and that restoration has been tested for the environment before a high-risk migration.
- Record success only after post-migration validation passes. A failed or partially completed migration must remain visible as failed until reconciled.

## Alternatives considered

### Create the entire future schema in one initial migration

Rejected because it couples customer delivery to unused store and logistics concepts, increases review complexity, and makes it harder to identify which milestone introduced a defect.

### Split each bounded context into an independent service and database now

Rejected because the product currently depends on shared canonical food, household, and commerce rules. Separate services would add deployment, authorization, and data synchronization work before independent scaling or ownership requires it.

### Apply unversioned SQL changes directly to the hosted database

Rejected because the repository would no longer provide a reliable, reviewable account of schema evolution. It would also make fresh environment setup and upgrade verification difficult to reproduce.

## Consequences

### Benefits

- Each release has a reviewable schema boundary aligned with customer value.
- New environments can reproduce the database from repository migrations.
- Security and integrity rules can be reviewed with the tables and views they protect.
- Later store and delivery work does not force unused tables into the customer foundation.

### Costs and constraints

- Backward compatibility can require temporary columns, views, or duplicate reads during a rollout.
- Data backfills and contract steps need explicit ownership and verification.
- A migration chain needs a dependable runner and a recorded applied-version history in each environment.
- Breaking changes take more than one deployment when old and new application versions may overlap.
- Runner selection, migration execution commands, environment-specific backup policy, and incident steps need an operational runbook; this ADR defines the required behavior without selecting a vendor or prescribing a command sequence.

## Verification requirements

Before a milestone migration is accepted:

1. Apply the full migration chain to a clean PostgreSQL 17 database with `pgvector` enabled.
2. Apply the new migration to a database at the prior supported version and verify existing data remains usable.
3. Run the milestone's unit and integration tests, including RLS, views, column grants, constraints, and transaction behavior affected by the migration.
4. Verify the application version used during rollout can operate with the expanded schema.
5. Review the migration against the current domain model and confirm it introduces no unused future capability.
6. Record the applied migration version and the verification result for each hosted environment. Repository presence alone is not proof of deployment.
7. Test the supported application/schema overlap described by the compatibility matrix, including that a contract migration runs only after the older application version is retired.
8. For a non-transactional operation or a large backfill, verify the partial-failure recovery and retry path in a representative environment.

## Current implementation status

The repository contains migrations `0001_mvp1a.sql`, `0001b_mvp1a_hardening.sql`, `0002_mvp1b.sql`, `0002b_profile_trigger.sql`, and `0002c_recipes_media_and_source.sql`. No `0003` or `0004` migration file is present in the repository at the time of this decision.

The hosted database's applied migration history has not been verified as part of this ADR. No migration runner is selected here, and the repository does not yet demonstrate the compatibility matrix as an automated deployment test. Those implementation and operational details belong in `docs/engineering/database-migration-runbook.md`; the runbook has not yet been created.

## References

- [Domain model: versioned milestone migration mapping](../domain_model.md#versioned-milestone-migration-mapping-no-speculative-unused-tables)
- [Engineering constitution: schema evolution](../../AGENTS.md)
- [Current migration directory](../../database/migrations/)
