# Database Migration Runbook

- **Status:** Draft — production execution is blocked until the runner and environment evidence are established
- **Date:** 2026-12-23
- **Scope:** PostgreSQL schema and data migrations for FoodWise AI
- **Decision:** [ADR-001: Versioned, Backward-Compatible Database Migrations](../adr/ADR-001-versioned-milestone-migrations.md)

## 1. Purpose

This runbook defines how to review, test, execute, verify, and recover a FoodWise AI database migration. It applies to local, staging, and production environments. The same migration identifier and file checksum must be traceable in every environment.

This document does not select or configure a migration runner. The repository does not currently identify an approved runner or provide a migration deployment command. Until a runner meets the requirements in [ADR-001](../adr/ADR-001-versioned-milestone-migrations.md#decision) and its use is recorded, **do not execute migrations against a shared or production database**. Tool-specific commands must be added after that decision; do not substitute ad hoc SQL editor or shell execution for the runner.

## 2. Current repository facts

- Migration files currently present: `0001_mvp1a.sql`, `0001b_mvp1a_hardening.sql`, `0002_mvp1b.sql`, `0002b_profile_trigger.sql`, and `0002c_recipes_media_and_source.sql`.
- The current migration files use explicit transaction boundaries. The current set does not use `CREATE INDEX CONCURRENTLY`.
- No migration runner configuration or deployment workflow was found in the repository during this review.
- The hosted database's applied migration history and the ability to restore its backups have not been verified here.
- The project context reports local Docker PostgreSQL is not running. A passing unit test suite alone is not evidence that the migration chain applies to PostgreSQL 17 with `pgvector` or that RLS works with real role claims.

Recheck these facts before each release. Repository state and hosted database state can differ.

## 3. Required responsibilities

Assign named people in the release record; these are responsibilities, not current staffing claims.

| Responsibility | Required action |
| :--- | :--- |
| Migration author | Updates the domain model first, writes the migration, identifies data/security impact, and supplies checks and recovery notes. |
| Reviewer | Independently reviews SQL, backward compatibility, RLS/grants, locks, backfills, and failure behavior. |
| Release operator | Confirms target environment, backup evidence, runner checksum, application compatibility, and go/no-go result; executes through the approved runner. |
| Application owner | Confirms supported application versions and coordinates expand, deploy, backfill, switch, and contract stages. |

The author must not be the only reviewer for a production migration that changes access control, financial records, or customer data.

## 4. Migration record and runner requirements

Before execution, the runner and release record must capture:

- Unique migration identifier and SHA-256 checksum of the exact file executed.
- Target environment and database/project identifier, without credentials.
- Runner name and version.
- Start time, finish time, execution outcome, and error summary when failed.
- Previous and resulting schema versions.
- Application versions supported during rollout.
- Backup or recovery reference and links to preflight and post-migration evidence.

The runner must reject a previously successful identifier with a different checksum, prevent silent re-execution of a successful migration, and preserve failed/partial outcomes for reconciliation. Secrets and connection strings must not be written to the migration record or logs.

## 5. Pre-deployment checklist

Do not start execution until all applicable checks pass:

1. **Scope and source:** Confirm the milestone, migration identifier, immutable file contents, checksum, domain-model update, and reviewed release change.
2. **Environment:** Confirm the intended environment and current migration history through the runner. Stop if the recorded history differs from the expected predecessor.
3. **Compatibility:** List the currently supported application versions. Verify the expand/deploy/contract order and tests for every application/schema combination that may overlap.
4. **SQL review:** Review constraints, indexes, foreign keys, triggers, transaction boundaries, lock duration, data volume, and failure recovery. Identify every statement that cannot run in a transaction block.
5. **Security review:** Review RLS policies, grants, revokes, `security_invoker` views, functions, and role access. Run affected checks under the roles and claims used by the application; do not use only a database owner role as proof of isolation.
6. **Data review:** Identify existing rows affected by new constraints or type changes. Confirm backfill logic is bounded, retry-safe, observable, and validated before constraint enforcement.
7. **Backup and recovery:** Record a usable backup/snapshot reference and confirm restoration was tested according to the environment's recovery policy. Define whether recovery is a forward fix, application rollback, or restore; do not treat a backup's existence as proof that it can be restored.
8. **Capacity and timing:** Check expected row counts, lock impact, disk headroom, index build cost, connection pool behavior, and an agreed maintenance window when needed.
9. **Tests:** Apply the full chain to a clean PostgreSQL 17 database with `pgvector`; upgrade a representative database from the previous supported migration; run affected backend tests and the compatibility checks below.
10. **Go/no-go:** Obtain reviewer and release-operator approval. If any check is unknown, record it as a blocker rather than assuming it passed.

The documented backend test command is `uv run --directory backend pytest -q`. It supplements migration and RLS integration checks; it does not replace them.

## 6. Compatibility and rollout procedure

Use an expand-and-contract rollout when old and new application versions may overlap:

1. **Expand:** Add compatible schema objects. Avoid dropping or renaming objects and avoid narrowing existing accepted values. Keep old application versions working.
2. **Deploy compatible application:** Release code that works with both the expanded schema and the previous supported schema where rollout order requires it.
3. **Backfill:** Run large backfills in bounded batches. Persist progress, make retries idempotent, measure errors and lag, and pause if database health or application latency crosses the release limits.
4. **Validate:** Compare expected and actual row counts and values; check nulls, duplicates, foreign keys, constraints, indexes, and security policies.
5. **Switch:** Enable the new read/write path only after validation passes. Keep the old path until the new path is observed healthy for the agreed release window.
6. **Retire old application versions:** Confirm no supported or active deployment still depends on the old schema contract.
7. **Contract:** In a later migration, remove deprecated objects or enforce narrower constraints. Test the contracted schema with the new supported application version before execution.

Minimum compatibility expectations for a staged `N` to `N+1` change:

| Application | Database schema | Expected |
| :--- | :--- | :--- |
| `vN` | `schema N` | Supported |
| `vN` | `schema N+1 expanded` | Supported |
| `vN+1` | `schema N+1 expanded` | Supported |
| `vN+1` | `schema N+1 contracted` | Supported |
| `vN` | `schema N+1 contracted` | Unsupported only after `vN` is retired |

This is a generic release pattern, not a statement of current FoodWise application or database versions. Record the actual versions and test results for each release.

## 7. Data backfills and breaking changes

- Batch large updates by a stable key or bounded range. Record the last completed range, rows attempted, rows changed, rejected rows, and timing.
- Make each batch safe to retry. Use explicit predicates so rerunning a completed batch does not duplicate or corrupt data.
- Validate counts and business invariants after the backfill. Do not add `NOT NULL`, uniqueness, or stricter checks until existing data passes the validation query.
- Do not drop a column while a supported application version reads or writes it.
- Do not change a column type in place when it changes the API contract or risks lossy conversion. Add a replacement representation, dual-write/read as required, verify, switch, then contract in a later migration.
- Review every RLS policy change for both unintended access grants and accidental access removal. Verify with affected roles and household/store scopes.
- Set batch size and pause thresholds from staging measurements and production limits; do not use an unmeasured fixed batch size for a large table.

## 8. Transactional and non-transactional migrations

### Transactional migration

Prefer one transaction for schema changes that PostgreSQL supports transactionally. If a statement fails before commit, confirm the database rolled back and that the runner records failure. If the client loses connection around commit, compare the runner record and actual schema before retrying; the result may be ambiguous.

### Non-transactional operation

Operations such as `CREATE INDEX CONCURRENTLY` cannot run inside a transaction block. If one is required:

1. Put it in a clearly identified migration step that the selected runner can execute outside a transaction.
2. Record its intended object name and expected postcondition before execution.
3. On failure, stop and inspect catalog state, including whether an index exists and whether PostgreSQL marks it valid and ready.
4. Do not blindly rerun the statement or mark the migration successful. Review partial state and use an approved, retry-safe recovery or forward-fix step.
5. Validate query plans and index validity before allowing dependent application rollout.

No current migration in the repository uses `CREATE INDEX CONCURRENTLY`; this procedure applies if a future migration introduces it.

## 9. Failure handling and recovery

| Situation | Immediate action | Recovery rule |
| :--- | :--- | :--- |
| Transactional migration fails before commit | Stop rollout and preserve runner output. | Confirm rollback and predecessor schema, fix the cause in a new reviewed migration when SQL has been shared, then retry through the runner. |
| Runner reports failure but the connection ended near commit | Do not retry immediately. | Reconcile the runner record against database state and migration checksum; record a definitive outcome before continuing. |
| Non-transactional statement partially completes | Stop dependent application deployment. | Inspect exact catalog/data state; repair or resume through a reviewed idempotent forward step. Do not assume the whole file rolled back. |
| Backfill fails partway | Pause the backfill and monitor the application/database. | Resume from recorded progress only after validating completed ranges and retry safety. |
| New application is unhealthy after an expand migration | Keep the expanded schema unless a safe recovery is proven. | Roll the application back only if it remains compatible with the expanded schema; otherwise use a tested forward fix. |
| Data corruption or unrecoverable schema state is suspected | Halt writes or affected features according to incident policy. | Assess data loss, notify the incident owner, and restore only using a verified recovery procedure with a documented recovery point. Reconcile runner history afterward. |

Never delete or edit a migration that may have run in a shared environment. A repair is a new migration. A database restore is a data-recovery action, not the default response to an application rollback.

## 10. Post-deployment verification

After the runner reports success:

1. Verify the recorded identifier and checksum match the reviewed file and the intended environment.
2. Verify migration outcome and schema version in the runner history.
3. Run targeted catalog checks for tables, constraints, indexes, triggers, functions, views, grants, and RLS policies changed by the migration.
4. Run affected backend integration and API smoke checks under customer and staff roles as applicable. Confirm expected denied access as well as allowed access.
5. Check application health, error rates, database connections, lock waits, query latency, and backfill progress through the agreed observation window.
6. Record actual application version, schema version, timestamps, backup reference, test results, operator, reviewer, and follow-up work in the release record.
7. Mark the rollout complete only after validation passes. If any check fails, follow Section 9 and leave the migration outcome visible as failed or under reconciliation.

## 11. Release evidence template

Copy this template into the release record. Do not include secrets, tokens, or connection strings.

```text
Environment / database identifier:
Release / application version(s):
Migration identifier:
Migration SHA-256:
Runner name and version:
Previous schema version:
Backup reference and restore-test evidence:
Compatibility test evidence:
RLS / grants test evidence:
Started at (UTC):
Finished at (UTC):
Outcome: pending | succeeded | failed | under reconciliation
Post-deployment validation evidence:
Operator:
Reviewer:
Known follow-up items:
```

## 12. Open operational decisions

Before the first shared-environment migration is run through this process:

1. Select and approve a migration runner that satisfies Section 4; define who operates and reviews it.
2. Define where migration history, checksums, and release evidence are stored for each environment.
3. Establish the PostgreSQL 17 + `pgvector` migration test environment and the real-role RLS test method.
4. Set backup retention, restore evidence, recovery point, and recovery time expectations with the environment owner.
5. Define environment-specific lock/latency limits, backfill batch thresholds, and the observation window.
6. Verify the actual applied migration history in each hosted environment and reconcile it with repository files before planning the next migration.

Until these decisions and the runner are in place, this document is a procedural draft and production migration execution remains blocked.
