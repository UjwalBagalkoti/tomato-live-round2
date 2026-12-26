"""Simulate moving riders and orders in a temporary local database."""
import argparse
import random
import tempfile
import time
from pathlib import Path

from .dispatch import accept_offer, dispatch_once
from .orders import create_order, demo_payment, transition, update_location
from .store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--interval", type=float, default=5)
    args = parser.parse_args()
    if args.orders < 1 or args.riders < 1 or args.interval < 0:
        parser.error("Counts must be positive and interval must be nonnegative")
    rng = random.Random(42)
    with tempfile.TemporaryDirectory() as directory:
        store = Store(str(Path(directory) / "simulation.sqlite3"))
        positions = {}
        for i in range(args.riders):
            rid = f"rider-{i}"
            positions[rid] = [12.97 + rng.uniform(-0.01, 0.01), 77.59 + rng.uniform(-0.01, 0.01)]
        with store.transaction() as db:
            db.executemany("INSERT INTO riders VALUES(?,?,?,?,?)",
                           [(rid, 2, *pos, time.time()) for rid, pos in positions.items()])
        for i in range(args.orders):
            body = {"customer_id": f"customer-{i}", "restaurant_id": "restaurant",
                    "pickup": {"lat": 12.97, "lng": 77.59},
                    "dropoff": {"lat": 12.97 + rng.uniform(-0.02, 0.02),
                                "lng": 77.59 + rng.uniform(-0.02, 0.02)}, "total": 250}
            oid, _ = create_order(store, f"sim-{i}", body)
            demo_payment(store, oid)
            transition(store, oid, "ACCEPTED")
            transition(store, oid, "READY")
        remaining = args.orders
        while remaining:
            dispatch_once(store)
            offers = store.read("SELECT id,rider_id FROM offers WHERE status='PENDING'")
            if not offers:
                raise RuntimeError("No riders available for remaining orders")
            assigned = [accept_offer(store, offer["rider_id"], offer["id"]) for offer in offers]
            time.sleep(args.interval)
            for rid, pos in positions.items():
                pos[0] += rng.uniform(-0.0005, 0.0005)
                pos[1] += rng.uniform(-0.0005, 0.0005)
                update_location(store, rid, {"lat": pos[0], "lng": pos[1]})
            for oid in assigned:
                transition(store, oid, "PICKED_UP")
                transition(store, oid, "DELIVERED")
                remaining -= 1
        print(f"Delivered {args.orders} orders with {args.riders} riders.")


if __name__ == "__main__":
    main()
