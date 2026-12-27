# ADR-006: Private Live GPS and Hardened Proof of Delivery

- **Status:** Accepted
- **Date:** 2026-12-23
- **Decision scope:** Customer live tracking, driver location ingress, delivery checkpoints, and proof of delivery
- **Related:** [Domain model](../domain_model.md), [ADR-001: Versioned migrations](ADR-001-versioned-milestone-migrations.md), [Database migration runbook](../engineering/database-migration-runbook.md)

## Context

Customers need live order tracking while a driver is on the way. The platform also needs an official delivery state, a short operational location history, and auditable delivery security events. These purposes have different access and retention needs; storing every coordinate as an audit event would create an unnecessary location trail.

Proof of delivery must work at the doorstep without exposing a reusable plaintext code or allowing unlimited guesses. Photo evidence is a fallback and must remain private.

Supabase private Realtime channels use RLS policies on `realtime.messages`. Supabase documents that authorization is cached for a connected client; removing a row used by the policy does not itself immediately stop an existing connection. A terminal delivery state therefore cannot depend on an RLS row change alone to stop location data.

## Decision

### Four GPS and delivery-truth layers

1. **Ephemeral live coordinates:** Private Supabase Realtime Broadcast on a per-order topic such as `order:{id}:gps`. Customers with access to that order receive live updates during the authorized delivery window.
2. **Operational checkpoints:** PostgreSQL `driver_location_pings`, throttled to approximately one checkpoint every 30 seconds and purged after `store_settings.gps_retention_hours` (24 hours by default). These are operational checkpoints, not a complete GPS trail.
3. **Official delivery state:** PostgreSQL `orders` and `delivery_assignments` remain the source of truth for assignment and delivery lifecycle. Realtime payloads and map animations cannot change order state.
4. **Security and delivery audit:** Append-only `audit_logs` record assignment, arrival, OTP verification outcomes, proof type, failure reason, and relevant security events. They never store a full GPS trail, OTP plaintext, or service credentials.

### Server-mediated live tracking

- The driver PWA sends authenticated location updates to FastAPI. The backend verifies the authenticated driver, active assignment, store, and current order state before accepting each update.
- FastAPI is the only live Broadcast publisher. The browser cannot publish directly to the order topic. The server broadcasts only while the official order state is `out_for_delivery`.
- An assigned customer may subscribe to the private topic only for their own order during the active delivery window. Unassigned drivers, other customers, and unrelated stores are denied.
- Configure the project for private-only channel access and authorize subscribe access through RLS on `realtime.messages`. Do not create public GPS topics. Keep any Supabase service credentials on the server and perform the assignment/state checks in the publishing service.
- Stop accepting and publishing location updates when the order transitions to `arrived_at_door`. At `delivered`, `delivery_failed`, or `cancelled`, stop publishing, prevent new authorized joins, and instruct legitimate clients to unsubscribe.
- **Revocation nuance:** RLS policy changes alone do not immediately invalidate an already-authorized Realtime connection. The security guarantee is that the server stops sending coordinates as soon as the authoritative state changes; an existing socket may remain connected until it unsubscribes or its authorization token is refreshed or expires. Do not claim that changing an RLS row alone force-disconnects a live client. If the product requires socket teardown in addition to stopping data, implement and test a supported teardown/token-expiry mechanism separately.
- If the driver loses connectivity, the customer sees the last update time and a stale-location state. No client-side map animation is treated as a new location.

### On-arrival OTP and photo fallback

- Generate a 4-digit OTP only when the driver marks `arrived_at_door` or the customer explicitly requests a refresh. Bind it to one `order_id` and expire it after five minutes.
- Store only a salted hash in `delivery_otp_hash`; never store or log plaintext. Only the current unexpired hash is valid. Invalidate it after successful verification or when the order leaves the arrival state.
- Allow at most three verification attempts per active code and rate-limit verification and refresh requests. Record each success and failure in `audit_logs` without recording the OTP value.
- Verify the order state and attempt counter atomically so concurrent requests cannot bypass the attempt limit or deliver the same OTP twice.
- When OTP proof is unavailable but the handoff succeeds, require a permitted doorstep/doorman photo and an explicit fallback reason. For a failed handoff, record a structured `failure_reason` and any permitted failure photo. Store photos in a private Supabase Storage bucket protected by `storage.objects` RLS; expose evidence only to authorized order participants and staff. Use short-lived signed access where a temporary download link is required; never use a public bucket for proof photos.

## Alternatives considered

### Let the driver client publish directly to Realtime

Rejected for the live-location path because Realtime authorization is cached for a connected channel. A policy row change cannot by itself guarantee that an already-authorized driver stops publishing at the exact order-state transition. Server-mediated ingress and publishing check the authoritative order state on each update.

### Use a public Realtime topic

Rejected because a topic name or order ID is not an access credential. GPS updates are private order data.

### Store every live coordinate in PostgreSQL or `audit_logs`

Rejected because the customer map needs ephemeral updates, while operations need only throttled checkpoints. A full retained trail increases privacy exposure and does not improve the official order state.

### Generate OTP at checkout or store it in plaintext

Rejected because a checkout-time code can expire before arrival and plaintext is reusable if logs or storage are exposed. The code is generated on arrival and stored as a salted hash.

### Use photo proof as the default

Rejected because OTP provides a low-data confirmation path. Photo proof remains a controlled fallback for on-arrival exceptions.

## Consequences

### Benefits

- Customers receive live tracking during the active delivery leg.
- The backend can stop the GPS data stream at the official arrival transition even if a client remains connected.
- Location history is limited to short-lived operational checkpoints; audit data contains events, not trails.
- Delivery state, cash custody, proof, and live map data keep separate sources of truth.
- OTP verification is bounded, order-specific, time-limited, and auditable without storing the code.

### Costs and constraints

- Server-mediated location ingress and broadcasting add backend traffic and make live updates depend on backend availability.
- Realtime channel join authorization and terminal data-stop behavior require tests with real JWTs and an already-open connection.
- A live socket may remain established after RLS policy changes; the product must stop data at the server and must not describe RLS-only changes as immediate socket disconnection.
- GPS checkpoint retention and private photo access require scheduled cleanup and access-policy tests.
- Background GPS restrictions and battery use must be tested on real iOS and Android devices before dispatch launch.

## Verification requirements

Before live tracking or delivery proof is enabled:

1. Verify private-only channel configuration and `realtime.messages` policies for customer subscribe access to their own active order.
2. Verify another customer, an unassigned driver, and a staff member from another store cannot subscribe or receive coordinates.
3. Verify clients cannot publish directly to GPS topics and that the FastAPI publisher rejects a driver without the active assignment.
4. Verify live updates are sent while `out_for_delivery`, stop at `arrived_at_door`, and remain stopped at `delivered`, `delivery_failed`, and `cancelled`.
5. Keep a channel connected while changing order state; prove no further coordinate payload is emitted after the server sees the transition. Separately verify any claimed channel teardown or token-expiry behavior.
6. Verify no full coordinate trail enters `audit_logs`, and checkpoint writes respect the 30-second throttle and configured TTL cleanup.
7. Verify OTP generation only at arrival or explicit refresh, order binding, salted-hash storage, five-minute expiry, three-attempt lockout, refresh rate limits, and replay rejection.
8. Verify every OTP success and failure is audited without OTP plaintext or location data.
9. Verify proof and failure photos are stored in private Storage and cross-order/customer access is denied.
10. Test disconnects, reconnection, stale-location indicators, and battery use on supported mobile devices.

## Current implementation status

The repository does not currently contain `delivery_assignments`, `driver_location_pings`, delivery OTP fields/services, Realtime authorization policies, photo proof routes, or an `0004_mvp1d` migration. The domain model now specifies server-mediated location ingestion and FastAPI as the sole Realtime publisher; the driver PWA has no direct publish access. The migration, backend routes, publisher, checkpoint persistence, channel policies, and delivery-proof flow remain unimplemented. Implement and verify these components before enabling dispatch tracking.

## References

- [Domain model: four GPS layers and delivery state](../domain_model.md)
- [Supabase Realtime authorization](https://supabase.com/docs/guides/realtime/authorization)
- [Supabase Realtime private-channel settings](https://supabase.com/docs/guides/realtime/settings)
- [Supabase Storage access control](https://supabase.com/docs/guides/storage/security/access-control)
