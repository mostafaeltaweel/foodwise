# ADR-004: Immutable Order Snapshots and Append-Only Financial Adjustments

- **Status:** Accepted
- **Date:** 2026-12-23
- **Decision scope:** Sales recognition, order price/cost snapshots, refunds, returns, and shrinkage
- **Related:** [Domain model](../domain_model.md), [ADR-001: Versioned migrations](ADR-001-versioned-milestone-migrations.md), [Database migration runbook](../engineering/database-migration-runbook.md)

## Context

Store operations need a stable financial history even when a price changes, an item is substituted, a customer receives a refund, a perishable item is returned, or a delivery fails. Mutating an old order line after fulfillment can rewrite historical margin and make it impossible to reconcile sales, cost of goods sold (COGS), waste, delivery costs, and cash.

FoodWise AI also needs to distinguish a recognized sale from payment movement. A captured prepaid payment for an order cancelled before dispatch still requires a refund and audit trail, but the customer order was not fulfilled and must not create recognized sales or COGS.

## Decision

### Numeric and snapshot rules

- Calculate all monetary values in PostgreSQL `NUMERIC(12,2)` and Python `Decimal`. The LLM performs no pricing, discount, refund, cost, margin, or profit calculations.
- Freeze each active `order_items` price and unit-cost snapshot when the order reaches `packed`. Later changes to offer prices or costs must not rewrite the snapshot.
- Before `packed`, an approved substitution marks the original order line `replaced` and appends a new line with the substituted product and its applicable price/cost snapshot.
- At or after `packed`, do not mutate `order_items`. Record refunds, returns, price adjustments, and other post-pack financial changes as new append-only ledger entries with `actor_id`, `reason`, and a corresponding audit trace.

### Minimal payment reconciliation

Keep payment movement separate from sales recognition. Add one append-only `payment_reconciliation_events` table and one derived read view, `v_order_payment_reconciliation`, with the commerce milestone. Do not add a mutable `payment_status` field to `orders`; derive the current reconciliation state from the event history.

The event table needs only:

- `id`, `store_id`, and `order_id`.
- `event_type` and `payment_method` (`instapay`, `wallet`, or `cod`).
- Positive `amount_egp NUMERIC(12,2)`; event type defines inflow or outflow, so amounts are never signed.
- Optional `external_reference` for a manual transfer reference.
- `operation_id` to connect stages of one payment or refund operation.
- A non-null, store-scoped unique `idempotency_key` to prevent duplicate events on retries.
- `actor_id`, `reason`, `occurred_at`, and `created_at` for auditability.

The initial event types are `reference_submitted`, `collection_confirmed`, `collection_rejected`, `refund_requested`, `refund_completed`, `refund_failed`, and `cod_collected`. A submitted manual reference is not a confirmed collection until an authorized staff member verifies it. Only confirmed collection and COD events, and completed refund events, affect reconciled cash totals. Pending, rejected, or failed events remain visible but do not represent completed movement.

The view derives confirmed collections, completed refunds, outstanding refund requests, and order-level reconciliation status. It must be `security_invoker = true`; customers may see a safe summary for their own orders while staff-only references and evidence remain protected. Payment events never feed Gross Sales, Net Sales, or COGS formulas.

- For a pre-dispatch cancellation, record a captured collection and its requested/completed refund in payment events only. Do not create a non-zero sales adjustment or COGS reversal.
- For a post-pack refund on a recognized sale, append both the payment movement event and the required `refund_adjustment_ledger` entry, linked by the same `operation_id`. Each ledger affects only its own domain: cash reconciliation or sales/COGS reporting.
- For COD, append `cod_collected` only when cash is physically collected. The later `driver_cash_custody` record tracks driver liability and handoff against these collections; it is not a second customer payment. A shortage remains in custody reconciliation and does not change sales.
- Keep the first version to these event records and the derived view. Do not add a general ledger, payment-intent framework, settlement batches, or provider-specific webhook machinery before an automated payment gateway is introduced.

### Sales and COGS recognition

Use the same recognized-order scope for gross sales, discounts, sales-related refunds/adjustments, and COGS:

- **Gross Sales:** Sum `qty * unit_price_egp` for active, non-`replaced` order items on `delivered` orders.
- **Discounts:** Sum order-level and item-level discounts for that same recognized scope; do not hide discounts inside the item price snapshot.
- **Sales-related refunds and adjustments:** Sum applicable `sales_adjustment_egp` ledger entries for recognized sales only.
- **Net Sales:** `Gross Sales - Discounts - Sales-related refunds and adjustments`.
- **COGS:** Sum `qty * unit_cost_egp` for the recognized scope, minus applicable `cogs_reversal_egp` entries.
- **Gross Profit:** `Net Sales - COGS`.

**Pre-dispatch cancellation decision — Option B:** Orders cancelled before dispatch are excluded from `Gross Sales`, `Net Sales`, and sales-related adjustments, including orders with captured prepaid payments. Record payment collection and refund movements in `payment_reconciliation_events` for financial reconciliation and auditability. They do not create a non-zero `sales_adjustment_egp` or COGS entry in the sales metrics. COGS is zero. Release any remaining reservation; reconcile physical stock according to the fulfillment stage. Record actual inventory loss through shrinkage, once.

### Returns, waste, delivery failure, and COD

- For a recognized sale returned after `packed`, append a sales adjustment and reverse the corresponding COGS through `cogs_reversal_egp`.
- A fresh, chilled, or frozen return defaults to `return_to_waste`: reverse COGS and create a matching `waste_logs` entry. This reclassifies cost from COGS to shrinkage; it must never count the same item as both unreversed COGS and shrinkage.
- Only sealed, non-perishable dry goods that pass staff inspection may use `return_to_stock`: reverse COGS without a waste entry.
- Damage or expiry before a recognized sale creates shrinkage through `waste_logs`; it creates no sales or COGS.
- A `delivery_failed` order has no completed sale or COGS. Record actual delivery cost as delivery subsidy; record perishable loss as shrinkage when applicable.
- A COD shortage does not reduce or increase sales. Track it in driver cash custody and the required audit trail.

If an operational cancellation record is also stored in `refund_adjustment_ledger`, its sales adjustment and COGS reversal must be zero and excluded from recognized sales calculations.

## Alternatives considered

### Mutate or delete an order line when a refund or return occurs

Rejected because it destroys the original price and cost evidence and can rewrite historical financial reports.

### Count every captured payment as sales, then reverse it through a sales adjustment

Rejected for pre-dispatch cancellation because the order was not fulfilled. Payment reconciliation and recognized sales are separate concerns under Option B.

### Reverse COGS only for items returned to stock

Rejected because a returned perishable would remain in COGS and also be recorded as shrinkage, double-counting its cost.

### Let an LLM calculate refunds, margin, or profit

Rejected because financial results must be deterministic, auditable, and consistent with immutable order snapshots and ledger entries.

## Consequences

### Benefits

- Historical prices and costs remain stable after `packed`.
- Refunds, returns, COD shortages, and payment movement have traceable actors and reasons.
- Pre-dispatch captured-payment refunds do not create artificial sales or negative net sales.
- Returned perishables move cost from COGS to shrinkage once, with no double-counting.
- Profit reports can be recomputed from recognized order snapshots and append-only records.

### Costs and constraints

- Commerce requires a separate payment-reconciliation model for captured funds and refunds that do not belong in sales metrics.
- One append-only event table and a derived view provide payment reconciliation without a general ledger or provider-specific subsystem.
- Financial reports must apply the same recognized-order scope to every formula.
- Return classification and staff inspection need operational evidence and audit records.
- Historical reports depend on complete ledger and waste records; corrections require new entries rather than edits.
- Cost access must remain restricted to authorized store roles; this decision does not grant customers access to internal cost snapshots.

## Verification requirements

Before commerce financial reporting is enabled:

1. Prove a delivered order uses immutable quantity, unit-price, discount, and unit-cost snapshots even after the offer changes.
2. Prove a pre-dispatch cancellation is excluded from gross and net sales and COGS, whether payment was collected or not.
3. For a captured prepaid pre-dispatch cancellation, prove the payment and refund appear in payment-reconciliation records while sales-related adjustments remain excluded.
4. Prove pre-dispatch cancellation releases reservations and does not alter physical stock unless a physical loss occurred.
5. Prove a post-pack partial refund appends a ledger entry and leaves the order-item snapshot unchanged.
6. Prove `return_to_stock` reverses COGS without shrinkage, while `return_to_waste` reverses COGS and adds one matching waste entry.
7. Prove damage or expiry before sale affects shrinkage once and does not create sales or COGS.
8. Prove delivery failure records delivery subsidy and applicable perishable shrinkage without recognizing a sale or COGS.
9. Prove COD shortage affects driver cash custody and does not affect sales.
10. Prove duplicate retries cannot create duplicate payment events and that the reconciliation view sums only confirmed collections and completed refunds.
11. Prove post-pack refund payment events and sales-ledger entries share an operation reference without double-counting either domain.
12. Run financial aggregation tests with database `NUMERIC` and Python `Decimal`; verify no LLM output is used for monetary arithmetic.
13. Verify append-only permissions and audit evidence under real store roles, including customer denial of internal cost columns and payment references.

## Current implementation status

The repository does not currently contain the store order tables, `refund_adjustment_ledger`, `payment_reconciliation_events`, `v_order_payment_reconciliation`, commerce financial services, or an `0003_mvp1c` migration. This ADR now defines the minimal payment-reconciliation shape, but no store accounting or payment reconciliation has been implemented or verified in a hosted environment.

The domain model has been updated to match Option B, but its payment-reconciliation row still needs the table, event, and view details defined here before `0003_mvp1c` is designed. The runner and hosted migration state also remain unverified.

## References

- [Domain model: financial definitions and refund ledger](../domain_model.md)
- [ADR-001: Versioned, backward-compatible migrations](ADR-001-versioned-milestone-migrations.md)
- [Database migration runbook](../engineering/database-migration-runbook.md)
- [PostgreSQL 17 constraints](https://www.postgresql.org/docs/17/ddl-constraints.html)
- [PostgreSQL 17 transactions](https://www.postgresql.org/docs/17/tutorial-transactions.html)
