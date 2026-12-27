# ADR-003: Provisional Reservations and Batch-Level FEFO

- **Status:** Accepted
- **Date:** 2026-12-23
- **Decision scope:** Store inventory reservation, picker allocation, and reconciliation
- **Related:** [Domain model](../domain_model.md), [ADR-001: Versioned migrations](ADR-001-versioned-milestone-migrations.md), [Database migration runbook](../engineering/database-migration-runbook.md)

## Context

The store must accept checkout requests without promising that a specific shelf batch will still be safe to pick later. A batch can expire, be damaged, or become unavailable between checkout and picking. Concurrent checkouts can also oversell the last available units if each request checks stock without coordinating with other requests.

Customer home-pantry FEFO and store fulfillment FEFO are related concepts with different lifecycles. Home-pantry FEFO proposes confirmed cooking deductions. This decision covers store-side checkout holds and picker allocation only.

## Decision

### Checkout creates a provisional SKU-level hold

At checkout, lock the relevant `store_offers` row in an ACID transaction. Calculate capacity only from verified batches whose derived expiry is valid for the current `Africa/Cairo` date. Reject the request if valid batch capacity minus existing reservations is less than the requested quantity.

When capacity is sufficient:

1. Increase `store_offers.reserved_qty` by the requested amount.
2. Insert an `inventory_reservations` record with status `reserved`.
3. Do not bind the reservation to one specific `store_inventory_batches.id` at checkout.

This is a **provisional capacity hold**, not a final guarantee that a physical pack will be available at picking.

### Picking revalidates and allocates concrete batches

At picking, re-derive expiry and verification status. Lock the offer and currently valid batches, then allocate the order quantity across one or more batches in FEFO order: earliest valid expiry first, with receipt time as a tie-breaker.

For each allocation, decrement batch stock and write an `order_item_batch_allocations` row containing the order item, reservation, batch, allocated quantity, and batch unit-cost snapshot. Commit only when the required quantity has been allocated and all quantity invariants hold.

When picking is complete, decrement offer `on_hand_qty` and `reserved_qty` by the committed quantity, set `order_items.picked_qty`, and mark the reservation `committed`. If an approved substitution or refund reduces the quantity fulfilled, release the unused reserved amount in the same transaction that records the changed order outcome.

If an overnight expiry, damage, or other loss means valid stock is insufficient:

- Exclude expired, unverified, and unavailable batches from allocation.
- Log damaged or expired stock through the waste process with the required cost data.
- Allocate the remaining quantity from other valid batches when available.
- If the remaining amount cannot be filled, request explicit customer approval for a safe substitution or record a cancellation/refund through the approved order and refund flow. Never silently substitute.

### Release and reconciliation preserve capacity

On checkout failure, eligible cancellation, or reservation timeout, release the hold exactly once and move the reservation to its terminal `released` or `expired` state. A scheduled reconciliation process compares offer stock, valid batch stock, and active reservations; it releases expired holds and raises an operational alert for unexplained drift.

The following invariants must hold after each transaction:

- `store_offers.on_hand_qty >= store_offers.reserved_qty >= 0`.
- `store_inventory_batches.on_hand_qty >= 0`.
- `SUM(order_item_batch_allocations.qty) = order_items.picked_qty <= order_items.qty`.
- A batch allocation is permitted only when the batch is verified, unexpired at picking time, and has remaining quantity.
- Reservation release and reconciliation are idempotent; retrying them cannot double-release capacity.

## Alternatives considered

### Reserve an exact batch at checkout

Rejected because the chosen batch can expire or become damaged before picking. Pinning a batch too early either causes avoidable order failures or hides still-usable stock in other valid batches.

### Check availability at checkout without reserving capacity

Rejected because concurrent checkouts can both accept the final units. A read-only stock check does not prevent overselling.

### Allocate only one batch per order item

Rejected because a valid order quantity can span several smaller batches. Single-batch allocation would create unnecessary substitution or refund cases and weaken FEFO utilization.

### Automatically substitute when picking is short

Rejected because the alternate product or price may differ and may carry different allergen or dietary risk. Substitution requires deterministic safety checks and explicit customer approval.

## Consequences

### Benefits

- Checkout races are serialized around the offer capacity, reducing oversells.
- Picking uses current batch validity rather than trusting an earlier checkout-time snapshot.
- Split-batch allocation supports real shelf stock while preserving FEFO order and batch-level cost traceability.
- Expired, unverified, or damaged units do not silently become sellable stock.
- Reconciliation can identify drift between the offer, batch, and reservation ledgers.

### Costs and constraints

- Checkout and picking need transactional row locks and careful concurrency tests.
- Reservations temporarily reduce available capacity even though no exact physical batch is guaranteed.
- Reconciliation, expiry rechecks, waste logging, substitutions, and refunds add operational paths that must be monitored.
- Order and cost reporting must use immutable allocation and price/cost snapshots; later offer changes cannot rewrite a packed order's history.

## Verification requirements

Before store checkout or picking is enabled:

1. Race two checkouts for the final valid capacity and prove only one reservation succeeds.
2. Verify the capacity calculation excludes expired and unverified batches and uses the Cairo business date.
3. Reserve valid stock, let a batch become expired or unavailable before picking, and prove the picker blocks it and routes the shortage correctly.
4. Allocate an order across multiple valid batches in FEFO order and verify the allocation quantities sum to `picked_qty` and preserve each batch cost snapshot.
5. Verify a damaged-pack swap logs waste and allocates only from remaining valid batches.
6. Verify cancellation, timeout, and failed checkout release capacity exactly once, including retries.
7. Run reconciliation against intentional offer/batch/reservation drift and verify expired holds are released and unexplained drift is reported.
8. Exercise RLS with real customer, picker, and store-scoped roles; prove cross-household and cross-store records remain isolated.
9. Verify shortages use the explicit-approval substitution flow or the refund ledger and never silently alter a packed order.

## Current implementation status

The repository does not currently contain store reservation or batch-allocation tables, store fulfillment services, or an `0003_mvp1c` migration. Therefore, this ADR records an accepted design decision, not a shipped store-fulfillment capability.

The repository does contain home-pantry expiry and FEFO helpers in `backend/app/services/expiry.py` and `backend/app/services/inventory.py`, with unit tests in `backend/tests/test_expiry.py` and `backend/tests/test_inventory.py`. Those helpers do not implement store SKU reservations, picker-time batch binding, store waste logging, or reconciliation.

## References

- [Domain model: inventory reservation and batch FEFO lifecycle](../domain_model.md)
- [MVP 1C schema is planned for a future migration](../domain_model.md)
- [Home-pantry expiry and FEFO helpers](../../backend/app/services/expiry.py)
- [Home-pantry inventory service](../../backend/app/services/inventory.py)
- [Home-pantry expiry tests](../../backend/tests/test_expiry.py)
- [Home-pantry inventory tests](../../backend/tests/test_inventory.py)
