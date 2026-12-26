# Local concurrency benchmark

## Simultaneous failure exercise

The automated stress test created 240 orders and 100 riders with capacity three. It made 10 offered riders stale and moved 10 outside the pickup radius concurrently. All 240 orders were subsequently assigned with no duplicate accepted offers or capacity violations. This exercise uses a temporary local database.

The HTTP suite also waits for an SSE heartbeat and resumes the stream 12 times, checking the event sequence and location on each reconnect.

## HTTP tracking fan-out

```powershell
python -m tomato.stream_benchmark --clients 24
```

One local run connected 24 HTTP tracking clients. All 24 received the cancellation event. Event latency was 0.047 seconds at p50, 0.078 seconds at p95 and 0.094 seconds maximum. The measurement starts immediately before the cancellation transaction and ends when each client reads the event. Local commits wake tracking readers, with a 0.5-second polling fallback for changes from other processes. This is a single local run with one order and does not establish hosted capacity.

## Dispatch workload

The following command ran on the local Python 3.12 environment.

```powershell
python -m tomato.benchmark --orders 300 --riders 100 --concurrency 16 --delivery-seconds 1 --timeout 240
```

The latest run delivered 300 orders with 100 simulated riders. It recorded zero duplicate assignments, zero capacity violations and no reported errors. Peak assigned load was 2 orders per rider. Median time from READY to the first offer was 0.341 seconds and the 95th percentile was 0.958 seconds. Elapsed time was 30.05 seconds.

The benchmark runs concurrent domain operations against a temporary SQLite database. It simulates location updates and a one-second delivery interval. It reconstructs assigned rider loads from the ordered event log and checks accepted offers for duplicates. Results depend on the machine and workload. This run does not measure a hosted HTTP deployment or establish production capacity.
