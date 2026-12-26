"""Exercise a large batch with simultaneous rider failures."""
import concurrent.futures
import tempfile
import time
import unittest
from pathlib import Path

from tomato.dispatch import accept_offer, dispatch_once
from tomato.orders import create_order, demo_payment, transition, update_location
from tomato.store import Store


class DispatchStressTests(unittest.TestCase):
    def test_batch_recovers_from_simultaneous_rider_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(str(Path(directory) / "stress.sqlite3"))
            with store.transaction() as db:
                db.executemany("INSERT INTO riders VALUES(?,?,?,?,?)", [
                    (f"r{i:03}", 3, 12.97, 77.59 + i * 0.00001, time.time()) for i in range(100)])
            body = {"customer_id": "c", "restaurant_id": "r", "total": 10,
                    "pickup": {"lat": 12.97, "lng": 77.59}, "dropoff": {"lat": 12.98, "lng": 77.60}}
            for i in range(240):
                oid, _ = create_order(store, f"order-{i}", body)
                demo_payment(store, oid)
                transition(store, oid, "ACCEPTED")
                transition(store, oid, "READY")
            dispatch_once(store)
            dispatch_once(store)
            riders = store.read("SELECT DISTINCT rider_id FROM offers WHERE status='PENDING' ORDER BY rider_id")
            self.assertGreaterEqual(len(riders), 20)

            def fail(item):
                i, rider = item
                if i < 10:
                    with store.transaction() as db:
                        db.execute("UPDATE riders SET seen_at=? WHERE id=?", (time.time() - 61, rider["rider_id"]))
                else:
                    update_location(store, rider["rider_id"], {"lat": 13.2, "lng": 77.59})

            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                list(pool.map(fail, enumerate(riders[:20])))
            for _ in range(4):
                dispatch_once(store)
            offers = store.read("SELECT * FROM offers WHERE status='PENDING'")
            self.assertEqual(len(offers), 240)
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                list(pool.map(lambda offer: accept_offer(store, offer["rider_id"], offer["id"]), offers))
            loads = store.read("SELECT rider_id,count(*) AS n FROM orders GROUP BY rider_id")
            self.assertTrue(all(row["rider_id"] and row["n"] <= 3 for row in loads))
            self.assertEqual(sum(row["n"] for row in loads), 240)
            self.assertEqual(len(store.read("""SELECT order_id FROM offers WHERE status='ACCEPTED'
                GROUP BY order_id HAVING count(*)>1""")), 0)
