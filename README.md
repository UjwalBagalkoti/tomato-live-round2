# Tomato Live local backend

A local demonstration of order processing, asynchronous rider dispatch and live tracking. Python 3.10 or newer is required. All dependencies are in the standard library.

## Current scope

The project implements order creation with idempotency, lifecycle transitions, rider location updates, queued dispatch, expiring offers, capacity reservations, SSE tracking and grounded support responses. The support dispatcher calls read-only order and tracking functions and uses deterministic wording.

This is an incomplete local prototype. User authentication, role enforcement, signed payment webhooks, payment replay handling, production deployment and a hosted live link are absent. The demo payment command marks local orders paid without processing money. Demo actor responses contain IDs and capacity only. Do not expose this server publicly.

## Run locally

For the interactive walkthrough, start the local demo from the project directory.

```powershell
python -m tomato.server --demo
```

Open `http://127.0.0.1:8000/demo` and select **Start demo delivery**. The monitor follows the order through dispatch, pickup and delivery using the SSE stream. The route is schematic and rider movement and payment are simulated. The support buttons read the current order and tracking records. Demo mode defaults to `tomato-demo.sqlite3`.

The delivery summary shows persisted milestones, dispatch wait, delivery duration and the number of location updates. The same data is available at `GET /api/orders/ORDER_ID/timeline`. Durations remain empty until both relevant milestones have occurred.

The event replay loads recorded tracking events without stopping the live monitor. Use the slider to inspect an event or select Play to advance through them. The dashboard displays up to the first 2,000 events. The paginated API at `GET /api/orders/ORDER_ID/history?after=0&limit=100` returns `next_after`, `has_more` and `through`. Pass the first page's `through` value with subsequent requests to keep the replay fixed while new events arrive. Limits range from 1 to 500.

For the API walkthrough without the dashboard, use the following commands.

```powershell
$env:ENABLE_EVAL_ACTORS = "1"
python -m tomato.server
```

Open `http://127.0.0.1:8000/docs` for the route list and OpenAPI specification. The database defaults to `tomato.sqlite3` in the working directory. Set `TOMATO_DB` to use another file and `PORT` to change the local port.

Create demo actors with `POST /api/eval/actors` and a JSON body containing `riders`, `restaurants`, `customers`, `near` with `lat` and `lng`, and `rider_capacity`. Use the returned IDs when creating an order. Send `Idempotency-Key` with `POST /api/orders` and a body like the following.

```json
{
  "customer_id": "customer-id",
  "restaurant_id": "restaurant-id",
  "pickup": {"lat": 12.97, "lng": 77.59},
  "dropoff": {"lat": 12.98, "lng": 77.60},
  "total": 250
}
```

For a local demo, run `python -m tomato.demo_pay ORDER_ID` from another terminal using the same database. Post `{"status":"ACCEPTED"}` and then `{"status":"READY"}` to `/api/orders/ORDER_ID/status`. Read pending offers at `/api/riders/RIDER_ID/offers` and accept one with `POST /api/riders/RIDER_ID/offers/OFFER_ID/accept`. Update the rider location at `/api/riders/RIDER_ID/location` with `lat` and `lng`. Subscribe to `/api/orders/ORDER_ID/track` for SSE events. Post `PICKED_UP` and `DELIVERED` status changes after acceptance.

`POST /api/support/ask` accepts `order_id` and `question` and returns the recorded status, detected intent, relevant delay stage and tools used. The local responder handles status, location, ETA, payment and cancellation questions. It explains its limits for other questions and does not infer unrecorded delay causes.

## Verification

```powershell
python -m unittest discover -s tests -v
node --test tests/dashboard.test.cjs
python -m tomato.simulate --orders 200 --riders 100
python -m tomato.benchmark --orders 300 --riders 100 --concurrency 16 --delivery-seconds 1 --timeout 240
python -m tomato.stream_benchmark --clients 24
```

The benchmark exercises concurrent local operations and audits assignment events. See `BENCHMARK.md` for the measured run and its limitations.

The optional Node test command exercises dashboard interactions using a DOM stub. It requires Node 18 or newer. It does not replace visual testing in a browser.

## Real-browser checks

Install Node dependencies with `npm ci`. With Google Chrome installed, run `npm run test:e2e`. The test starts an isolated Python server and temporary database, then exercises desktop and mobile Chrome layouts, delivery, replay, support and cancellation.

To use Playwright's bundled Chromium instead, run `npx playwright install chromium` and set `BROWSER_CHANNEL=chromium` before running the test. Set `PYTHON` if the Python executable has a different name. Set `BROWSER_ARTIFACT_DIR` to save screenshots. Example PowerShell commands follow.

```powershell
npm ci
$env:BROWSER_ARTIFACT_DIR = "artifacts/browser"
npm run test:e2e
```

The included desktop and mobile screenshots are in `artifacts/browser`. Mobile verification uses Chrome device emulation at 390 × 844.

The Python suite includes a 240-order stress test with 20 concurrent rider failures and an SSE test that waits for a heartbeat and reconnects 12 times. These checks take longer than the unit tests.

The stream benchmark opens concurrent local HTTP tracking connections and measures cancellation-event delivery latency. With `--demo`, restarting the server resumes recorded demo deliveries that were ready or picked up. Ordinary orders remain in their persisted state and require their normal external participants to continue.

The simulator uses a temporary database, moves riders every five seconds by default and completes orders in batches. Use `--interval 0` for a faster local run. Tests cover concurrent creation and assignment, capacity, offer expiry, tracking, geographic boundaries, support, OpenAPI and the HTTP/SSE API. The 300-order, 100-rider simulation was also run locally with the interval set to zero.

## AI usage log

An AI coding assistant generated the initial implementation, documentation and tests. Local workflow tests, a 300-order simulation and a concurrent 300-order benchmark were run. The candidate should review the implementation and be ready to explain its decisions in the walkthrough.
