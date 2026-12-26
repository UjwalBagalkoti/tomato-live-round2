# Walkthrough guide

## Three-minute local demonstration

1. Run `python -m tomato.server --demo` and open `http://127.0.0.1:8000/demo`.
2. Select **Start demo delivery**. The order enters the dispatch queue and the worker offers it to a nearby rider.
3. Watch the progress list, route marker and event log update as the simulated rider picks up and delivers the order.
4. Select either support question to see an answer derived from the current records.
5. Open `/openapi.json` to review the API description. Run `python -m unittest discover -s tests -v` to verify the workflows.

The monitor also supports cancellation before pickup. Start another delivery and select **Cancel order** during the ready stage to see the confirmation and terminal event. The address bar retains the active order ID, so refreshing the page follows that order again.

The route is schematic. Movement and payment are simulated locally. The dashboard closes its tracking stream when an order reaches a terminal state. The benchmark measures local domain operations and is documented in `BENCHMARK.md`.

## How does dispatch avoid assigning an order twice?

The worker records a pending offer inside a SQLite immediate transaction. Acceptance also runs in an immediate transaction and checks that the order is still ready and unassigned. The transaction updates the offer and order together. Concurrent writers wait for the current transaction to finish.

## What happens after 30 seconds?

Acceptance checks the expiry timestamp before assigning the rider. The worker marks expired offers and considers another nearby rider. A rider recently offered the same order is skipped for 60 seconds. An order without a candidate remains queued for another attempt.

## How are rider capacity and location updates handled?

Capacity includes active assignments and pending offers. The worker reserves capacity when it creates an offer, and acceptance checks the count again. Each location ping updates one rider row and creates events for that rider's active orders. Riders whose last ping is at least 60 seconds old are excluded from dispatch.

## How does tracking work?

The SSE endpoint sends a snapshot and an event sequence from one database view. Later events contain the latest status, location and estimated travel time. A reconnect can supply `Last-Event-ID` to resume. The ETA is a distance estimate at an assumed speed and does not account for traffic.

## What would change for a larger deployment?

The local prototype uses a single SQLite database and scans online riders. The worker builds a geographic grid for each batch and checks exact distances for nearby candidates. A larger service would need a distributed queue, spatial queries, bounded event retention and operational monitoring. The prototype lacks the identity, role and signed payment integrations required by the brief. Its support responses are deterministic and grounded in the available order data.
