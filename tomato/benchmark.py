"""Run a concurrent local dispatch exercise and report measured invariants."""
import argparse
import concurrent.futures
import json
import random
import tempfile
import threading
import time
from pathlib import Path

from .dispatch import Worker, accept_offer
from .orders import create_order, demo_payment, transition, update_location
from .store import Store


def percentile(values, fraction):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, max(0, int((len(values) - 1) * fraction + 0.5)))]


def audit(store, expected, capacity):
    """Reconstruct assigned loads from the ordered event log."""
    loads, peak, violations = {}, 0, []
    for event in store.read("SELECT kind,payload FROM events ORDER BY seq"):
        payload = json.loads(event["payload"])
        rider = payload["rider_id"]
        if event["kind"] == "assigned" and rider:
            loads[rider] = loads.get(rider, 0) + 1
            peak = max(peak, loads[rider])
            if loads[rider] > capacity:
                violations.append("rider capacity exceeded")
        elif event["kind"] == "status" and payload["status"] in ("DELIVERED", "CANCELLED") and rider:
            loads[rider] = loads.get(rider, 0) - 1
    duplicate = store.read("""SELECT order_id FROM offers WHERE status='ACCEPTED'
        GROUP BY order_id HAVING count(*)>1""")
    delivered = store.read("SELECT count(*) AS n FROM orders WHERE status='DELIVERED'")[0]["n"]
    latencies = [row["latency"] for row in store.read("""SELECT min(f.created_at)-o.ready_at AS latency
        FROM orders o JOIN offers f ON f.order_id=o.id GROUP BY o.id""")]
    return {"delivered": delivered, "expected": expected, "duplicate_assignments": len(duplicate),
            "capacity_violations": len(violations), "peak_rider_load": peak,
            "offer_latency_seconds_p50": percentile(latencies, 0.50),
            "offer_latency_seconds_p95": percentile(latencies, 0.95)}


def run(order_count, rider_count, concurrency, delivery_seconds, timeout):
    rng = random.Random(42)
    with tempfile.TemporaryDirectory() as directory:
        store = Store(str(Path(directory) / "benchmark.sqlite3"))
        positions = {f"rider-{i}": (12.97 + rng.uniform(-0.01, 0.01), 77.59 + rng.uniform(-0.01, 0.01))
                     for i in range(rider_count)}
        with store.transaction() as db:
            db.executemany("INSERT INTO riders VALUES(?,?,?,?,?)",
                           [(rid, 2, *pos, time.time()) for rid, pos in positions.items()])
        stop = threading.Event()
        errors = []
        worker = Worker(store)
        worker.start()

        def place(i):
            body = {"customer_id": f"customer-{i}", "restaurant_id": "restaurant", "total": 250,
                    "pickup": {"lat": 12.97, "lng": 77.59},
                    "dropoff": {"lat": 12.98 + (i % 10) * 0.0001, "lng": 77.60}}
            oid, _ = create_order(store, f"bench-{i}", body)
            demo_payment(store, oid)
            transition(store, oid, "ACCEPTED")
            transition(store, oid, "READY")

        def deliver(offer):
            oid = accept_offer(store, offer["rider_id"], offer["id"])
            transition(store, oid, "PICKED_UP")
            time.sleep(delivery_seconds)
            transition(store, oid, "DELIVERED")

        def ping():
            current = dict(positions)
            movement = random.Random(7)
            try:
                while not stop.wait(5):
                    for rid, (lat, lng) in current.items():
                        if stop.is_set():
                            return
                        point = (lat + movement.uniform(-0.0001, 0.0001),
                                 lng + movement.uniform(-0.0001, 0.0001))
                        current[rid] = point
                        update_location(store, rid, {"lat": point[0], "lng": point[1]})
            except Exception as exc:
                errors.append(f"Location updates failed: {exc}")
                stop.set()

        def consume():
            seen = set()
            pending = set()
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                    while not stop.is_set():
                        for future in list(pending):
                            if future.done():
                                future.result()
                                pending.remove(future)
                        offers = store.read("SELECT id,rider_id FROM offers WHERE status='PENDING' AND expires_at>?", (time.time(),))
                        for offer in offers:
                            if offer["id"] not in seen:
                                seen.add(offer["id"])
                                pending.add(pool.submit(deliver, offer))
                        stop.wait(0.2)
                    for future in pending:
                        future.result()
            except Exception as exc:
                errors.append(f"Rider processing failed: {exc}")
                stop.set()

        threads = [threading.Thread(target=ping), threading.Thread(target=consume)]
        for thread in threads:
            thread.start()
        started = time.monotonic()
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                list(pool.map(place, range(order_count)))
            while not stop.is_set() and time.monotonic() - started < timeout:
                count = store.read("SELECT count(*) AS n FROM orders WHERE status='DELIVERED'")[0]["n"]
                if count == order_count:
                    break
                stop.wait(0.5)
        finally:
            stop.set()
            for thread in threads:
                thread.join()
            worker.stop()
            worker.join()
        result = audit(store, order_count, 2)
        result.update(elapsed_seconds=round(time.monotonic() - started, 2), errors=errors)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders", type=int, default=300)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--delivery-seconds", type=float, default=1)
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args()
    if min(args.orders, args.riders, args.concurrency) < 1 or args.delivery_seconds < 0 or args.timeout <= 0:
        parser.error("Counts and timeout must be positive, and delivery time must be nonnegative")
    result = run(args.orders, args.riders, args.concurrency, args.delivery_seconds, args.timeout)
    print(json.dumps(result, indent=2))
    if result["delivered"] != args.orders or result["duplicate_assignments"] or result["capacity_violations"] or result["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
