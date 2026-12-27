# ADR-005: Store Staff RBAC Allowlist and No-Escalation Guard

- **Status:** Accepted
- **Date:** 2026-12-23
- **Decision scope:** Store-scoped staff provisioning, permission evaluation, and sensitive operations
- **Related:** [Domain model](../domain_model.md), [ADR-001: Versioned migrations](ADR-001-versioned-milestone-migrations.md), [Database migration runbook](../engineering/database-migration-runbook.md)

## Context

FoodWise AI has store staff roles that need different access to orders, prices, internal costs, refunds, cash settlement, and customer data. Hiding a portal control in the frontend does not enforce authorization. A staff actor who can manage other staff must also be prevented from granting themselves or another employee permissions beyond their own effective authority.

Provisioning must remain store-scoped and auditable. The browser must never receive the Supabase service-role key or use it to manage staff directly.

## Decision

### Role templates and permission allowlist

Staff membership is represented by a store-scoped `staff_memberships` record with one role template and an allowlisted boolean override object.

The only permitted override keys are:

`can_view_costs`, `can_edit_prices`, `can_manage_staff`, `can_cancel_orders`, and `can_settle_cash`.

Reject unknown keys and non-boolean values at the API boundary and database constraint/trigger boundary.

| Role template | Default permissions | Main portal |
| :--- | :--- | :--- |
| `store_admin` | All five permissions | `/admin` and authorized store portals |
| `dispatch_manager` | `can_cancel_orders`, `can_settle_cash` | `/dispatch` |
| `catalog_pricing_manager` | `can_view_costs`, `can_edit_prices` | `/admin` catalog and pricing areas |
| `picker_packer` | None by default; queue and scan access is separately scoped | `/picker` |
| `delivery_driver` | None by default; assigned delivery access is separately scoped | `/driver` |

An omitted override key inherits the role template. `true` enables the allowlisted permission and `false` explicitly disables it. Compute the target's final effective set from the template and overrides on the server; never accept a client-supplied effective permission list as authoritative.

### No-escalation invariant

An actor may create, invite, modify, suspend, or reactivate a staff membership only when all of the following hold:

1. The actor has effective `can_manage_staff` for the same `store_id`.
2. The target role template's default permissions are a subset of the actor's effective permissions for that store.
3. Every `true` override is an allowed key and the resulting target effective permissions are a subset of the actor's effective permissions for that store.
4. The actor cannot expand their own role or effective permissions. Self-service grants are denied; another authorized actor must perform an elevation.
5. A membership or user from another store cannot be used to satisfy any of these checks.

Evaluate the complete requested change inside the server-side authorization operation. Do not apply a role first and validate its permissions afterward.

### Enforcement and audit

- Provision and manage staff through authenticated FastAPI endpoints using server-held Supabase Admin credentials. Never ship the service-role key to the frontend.
- Enforce staff actions in backend services and PostgreSQL RLS. The frontend may hide controls for usability but is not an authorization boundary.
- Protect internal cost columns with column-level privileges and expose only customer-safe or role-authorized views. Every read view uses `security_invoker = true`.
- Scope membership checks and data queries to the actor's active membership for the target store.
- Append an immutable `audit_logs` record for staff creation/invitation, role or override change, suspension, and reactivation. Include actor, target, store, action, reason, and before/after state; never write secrets or service credentials to audit data.
- Suspension must remove the membership from effective authorization checks immediately. Reactivation requires a new authorized action and audit entry.

## Alternatives considered

### Trust role labels or permission flags sent by the frontend

Rejected because browser state can be changed by the user and cannot establish server-side authority.

### Accept arbitrary JSON permission keys

Rejected because typos or newly introduced keys could silently grant access without corresponding review, UI design, or tests.

### Let any staff manager assign any role

Rejected because a manager could grant privileges they do not hold, including cost visibility or cash settlement.

### Use only broad roles with no permission overrides

Rejected because store operations need a small number of controlled exceptions, such as allowing a picker to view costs without granting staff-management or cancellation rights. Exceptions remain limited to the allowlist and no-escalation check.

## Consequences

### Benefits

- Store permissions are explicit, bounded, and reviewable.
- A staff manager cannot delegate authority they do not have.
- RLS and column privileges protect data even if frontend routing or controls are bypassed.
- Staff changes have an immutable audit trail.
- Suspension and reactivation affect the same effective-permission calculation used for requests.

### Costs and constraints

- Role and override evaluation must be implemented consistently in the API and database guard.
- Every new permission requires a reviewed allowlist change, role-template update, UI policy, and regression tests.
- Store-scoped JWT/RLS integration tests are required; mocked role objects alone are insufficient evidence.
- Cost visibility, order cancellation, staff management, and cash settlement need separate checks at each sensitive action.

## Verification requirements

Before staff provisioning or store portals are enabled:

1. Verify each role template yields the documented default permission set.
2. Verify unknown override keys and non-boolean values are rejected by both API validation and database enforcement.
3. Verify omitted, `true`, and `false` overrides produce the documented effective set.
4. Verify an actor without `can_manage_staff` cannot create or change a membership.
5. Verify the actor cannot grant any default or override permission that exceeds their own effective permissions.
6. Verify self-escalation and cross-store staff changes are denied, including when the client forges role or store data.
7. Verify suspension immediately blocks protected backend actions and RLS reads; verify reactivation requires an authorized audited change.
8. Verify customer and unauthorized staff roles cannot read `cost_price_egp`, `unit_cost_egp`, payment references, or staff-only audit details.
9. Verify each staff lifecycle change appends exactly one audit record with correct before/after data and no secrets.
10. Run tests with real signed JWTs for at least a customer, picker, privileged cost viewer, staff manager, driver, and staff member from another store.

## Current implementation status

The repository does not currently contain the store `staff_memberships` table, staff-provisioning endpoints, store RBAC service, or an `0003_mvp1c` migration. The domain model defines this policy, but no implementation or real-JWT verification is evidenced here. This ADR records the accepted decision; it does not claim that store staff administration is available.

## References

- [Domain model: RBAC allowlist and no-escalation rules](../domain_model.md)
- [ADR-001: Versioned, backward-compatible migrations](ADR-001-versioned-milestone-migrations.md)
- [Database migration runbook](../engineering/database-migration-runbook.md)
