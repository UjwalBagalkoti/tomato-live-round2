# Architecture

```mermaid
flowchart LR
  C[Local client] --> A[HTTP API]
  A --> D[(SQLite WAL)]
  D --> Q[Dispatch jobs]
  Q --> W[Worker]
  W --> D
  R[Rider location updates] --> A
  D --> S[SSE tracking]
  S --> C
  A --> T[Support tools]
  T --> D
```

## Data model

- `orders` holds the request, state, payment flag, rider assignment and timestamps. A unique idempotency key identifies repeated creation requests.
- `riders` holds capacity and the latest location and observation time.
- `jobs` records when each ready order should be reconsidered.
- `offers` records the rider, order, expiry and outcome. Pending offers reserve capacity.
- `events` stores ordered tracking snapshots with a monotonically increasing sequence.

## Dispatch and concurrency

The HTTP status handler enqueues a job when an order becomes ready. The worker indexes online rider positions in a geographic grid for each dispatch batch. It narrows candidates to nearby cells, then selects riders seen within 60 seconds and within 5 km of the pickup, ordered by great-circle distance. The grid handles the date line and polar regions. An offer expires after 30 seconds. A recent offer to the same rider is skipped for 60 seconds so the next candidate can be considered.

The worker releases pending offers when a rider becomes stale or moves outside the pickup radius and immediately requeues the order. Acceptance also checks the current pickup distance.

Dispatch and acceptance use SQLite immediate transactions. Each transaction observes current assignments and pending reservations before updating them. Acceptance checks the offer deadline after acquiring the write transaction and checks rider capacity again. A partial unique index permits only one pending offer per order. Cancellation releases pending offers. A ready order remains queued until it receives an accepted assignment.

## Tracking and support

Location updates replace the latest rider position and append events for active orders. A new SSE connection receives a snapshot and sequence from the same database view. A reconnect can resume with `Last-Event-ID`. ETA uses great-circle distance at an assumed 20 km/h. Before pickup it includes the trip to the restaurant and then the customer. An offline rider has no ETA. The worker emits one offline location event for each active order when a rider goes silent, and the next ping restores the online state.

After a local write commits, the store wakes tracking readers. Readers also check every 0.5 seconds to observe changes made by another process. A version counter prevents missed local notifications between reading events and waiting. Streams end after a terminal status.

Completed and cancelled orders retain their final recorded rider location. Subsequent rider trips do not change that order's location. The dashboard labels this as a final recorded position.

Support invokes read-only order and tracking tools and derives responses from recorded state. Its delay classification describes the current stage. It cannot establish a cause absent from the data.

Refund questions receive an explicit unavailable response because the local records do not contain refund information.

## Trade-offs and unfinished work

SQLite serializes writes and each dispatch batch builds an in-memory grid from online riders. This fits the local demonstration, while a larger deployment would need a distributed queue and a spatial index. Event retention and multiple worker processes need further operational work. The server binds to loopback for local use.

The brief's identity and signed payment requirements, full evaluation actor contract, hosted deployment and live link remain incomplete. Local payment simulation is provided solely to exercise the order lifecycle.
EOF
