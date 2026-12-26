"""Exercise order and dispatch behavior against a temporary database."""
import concurrent.futures
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tomato.dispatch import accept_offer, dispatch_once
from tomato.orders import Problem, create_order, demo_payment, transition, update_location
from tomato.store import Store
from tomato.support import ask


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self.temp.name) / "test.sqlite3"))
        self.body = {"customer_id": "customer", "restaurant_id": "restaurant", "total": 100,
                     "pickup": {"lat": 12.97, "lng": 77.59}, "dropoff": {"lat": 12.98, "lng": 77.60}}

    def tearDown(self):
        self.temp.cleanup()

    def rider(self, rid, capacity=2, lng=77.59):
        with self.store.transaction() as db:
            db.execute("INSERT INTO riders VALUES(?,?,?,?,?)", (rid, capacity, 12.97, lng, time.time()))

    def ready(self, key):
        oid, _ = create_order(self.store, key, self.body)
        demo_payment(self.store, oid)
        transition(self.store, oid, "ACCEPTED")
        transition(self.store, oid, "READY")
        return oid

    def test_idempotency_under_parallel_creation(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: create_order(self.store, "same-key", self.body), range(20)))
        self.assertEqual(len({oid for oid, _ in results}), 1)
        self.assertEqual(sum(created for _, created in results), 1)
        with self.assertRaises(Problem):
            create_order(self.store, "same-key", {**self.body, "total": 101})

    def test_parallel_dispatch_and_accept(self):
        for i in range(8):
            self.rider(f"r{i}", 2, 77.59 + i * 0.001)
        for i in range(40):
            self.ready(f"order-{i}")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: dispatch_once(self.store), range(4)))
        offers = self.store.read("SELECT * FROM offers WHERE status='PENDING'")
        self.assertEqual(len(offers), 16)
        self.assertEqual(len({o['order_id'] for o in offers}), 16)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda o: accept_offer(self.store, o['rider_id'], o['id']), offers))
        loads = self.store.read("SELECT rider_id,count(*) AS n FROM orders WHERE rider_id IS NOT NULL GROUP BY rider_id")
        self.assertTrue(all(row['n'] <= 2 for row in loads))

    def test_expired_offer_moves_to_next_rider(self):
        self.rider("near", 1)
        self.rider("next", 1, 77.591)
        oid = self.ready("timeout")
        now = time.time()
        dispatch_once(self.store, now)
        first = self.store.read("SELECT * FROM offers WHERE order_id=?", (oid,))[0]
        self.assertEqual(first['rider_id'], "near")
        with self.store.transaction() as db:
            db.execute("UPDATE offers SET expires_at=? WHERE id=?", (now - 1, first['id']))
            db.execute("UPDATE jobs SET due_at=? WHERE order_id=?", (now, oid))
        with self.assertRaises(Problem):
            accept_offer(self.store, "near", first['id'])
        dispatch_once(self.store, now)
        pending = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (oid,))
        self.assertEqual([o['rider_id'] for o in pending], ["next"])

    def test_accept_checks_expiry_after_waiting_for_writer(self):
        self.rider("rider", 1)
        oid = self.ready("wait-for-writer")
        dispatch_once(self.store)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=?", (oid,))[0]
        started = threading.Event()

        def accept():
            started.set()
            return accept_offer(self.store, "rider", offer["id"])

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.transaction() as db:
                db.execute("UPDATE offers SET expires_at=? WHERE id=?", (time.time() + 0.15, offer["id"]))
                future = pool.submit(accept)
                started.wait(timeout=2)
                time.sleep(0.25)
            with self.assertRaises(Problem):
                future.result(timeout=5)

    def test_delay_reason_uses_recorded_state(self):
        oid, _ = create_order(self.store, "support", self.body)
        self.assertEqual(ask(self.store, oid, "Why is it late?")["delay_reason"], "AWAITING_PAYMENT")
        demo_payment(self.store, oid)
        self.assertEqual(ask(self.store, oid, "Why is it delayed?")["delay_reason"], "AWAITING_RESTAURANT")

    def test_support_answers_only_from_available_records(self):
        oid, _ = create_order(self.store, "support-intents", self.body)
        payment = ask(self.store, oid, "Is my order paid?")
        self.assertEqual(payment["intent"], "payment")
        self.assertIn("not recorded as paid", payment["answer"])
        self.assertIn("not currently available", ask(self.store, oid, "What is the ETA?")["answer"])
        self.assertIn("eligible", ask(self.store, oid, "Can I cancel?")["answer"])
        unknown = ask(self.store, oid, "What ingredients are in the meal?")
        self.assertEqual(unknown["intent"], "unknown")
        self.assertIn("I can answer", unknown["answer"])
        refund = ask(self.store, oid, "When will I get my refund?")
        self.assertEqual(refund["intent"], "refund")
        self.assertIn("cannot confirm", refund["answer"])
        demo_payment(self.store, oid)
        self.assertIn("recorded as paid", ask(self.store, oid, "Was I charged?")["answer"])
        transition(self.store, oid, "ACCEPTED")
        transition(self.store, oid, "CANCELLED")
        self.assertIn("cannot be cancelled", ask(self.store, oid, "Can I cancel?")["answer"])

    def test_support_reports_stale_tracking_without_inventing_eta(self):
        self.rider("rider")
        oid = self.ready("support-stale")
        dispatch_once(self.store)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=?", (oid,))[0]
        accept_offer(self.store, "rider", offer["id"])
        with self.store.transaction() as db:
            db.execute("UPDATE riders SET seen_at=? WHERE id='rider'", (time.time() - 61,))
        self.assertIn("stale", ask(self.store, oid, "Where is my rider?")["answer"])
        self.assertIn("not currently available", ask(self.store, oid, "What is the ETA?")["answer"])
        self.assertEqual(ask(self.store, oid, "Why is it late?")["delay_reason"], "RIDER_LOCATION_STALE")

    def test_completed_order_keeps_its_final_location(self):
        self.rider("rider")
        oid = self.ready("final-location")
        dispatch_once(self.store)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=?", (oid,))[0]
        accept_offer(self.store, "rider", offer["id"])
        transition(self.store, oid, "PICKED_UP")
        update_location(self.store, "rider", {"lat": 12.98, "lng": 77.60})
        transition(self.store, oid, "DELIVERED")
        final = self.store.snapshot(oid)
        update_location(self.store, "rider", {"lat": 13.0, "lng": 77.7})
        self.assertEqual(self.store.snapshot(oid), final)
        self.assertTrue(final["location"]["final"])
        self.assertFalse(final["location"]["online"])
        self.assertIsNone(final["eta_minutes"])

    def test_compound_support_questions_use_one_snapshot(self):
        oid = self.ready("compound-support")
        result = ask(self.store, oid, "Where is my order and is it paid?")
        self.assertEqual(result["intent"], "multiple")
        self.assertEqual(result["intents"], ["location", "payment"])
        self.assertIn("waiting for a rider", result["answer"])
        self.assertIn("recorded as paid", result["answer"])
        result = ask(self.store, oid, "Why is it stuck and when will it arrive?")
        self.assertEqual(result["intents"], ["delay", "eta"])
        self.assertEqual(result["delay_reason"], "AWAITING_RIDER")

    def test_offline_rider_emits_one_update_until_next_ping(self):
        self.rider("rider")
        oid = self.ready("offline")
        dispatch_once(self.store)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=?", (oid,))[0]
        accept_offer(self.store, "rider", offer["id"])
        with self.store.transaction() as db:
            db.execute("UPDATE riders SET seen_at=? WHERE id=?", (time.time() - 61, "rider"))
        dispatch_once(self.store)
        dispatch_once(self.store)
        events = self.store.read("SELECT payload FROM events WHERE order_id=? AND kind='location'", (oid,))
        self.assertEqual(len(events), 1)
        import json
        self.assertFalse(json.loads(events[0]["payload"])["location"]["online"])
        self.assertIsNone(json.loads(events[0]["payload"])["eta_minutes"])
        update_location(self.store, "rider", {"lat": 12.97, "lng": 77.59})
        self.assertTrue(self.store.snapshot(oid)["location"]["online"])

    def test_tracking_and_grounded_support(self):
        self.rider("rider")
        oid = self.ready("tracking")
        dispatch_once(self.store)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=?", (oid,))[0]
        accept_offer(self.store, "rider", offer['id'])
        update_location(self.store, "rider", {"lat": 12.975, "lng": 77.595})
        self.assertEqual(self.store.snapshot(oid)['location']['lat'], 12.975)
        self.assertEqual(ask(self.store, oid, "Where is my order?")['status'], "READY")
        transition(self.store, oid, "PICKED_UP")
        transition(self.store, oid, "DELIVERED")
        with self.assertRaises(Problem):
            transition(self.store, oid, "READY")

    def test_cancel_releases_pending_offer_and_removes_job(self):
        self.rider("rider", 1)
        first = self.ready("cancel-first")
        second = self.ready("cancel-second")
        dispatch_once(self.store)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (first,))
        if not offer:
            first, second = second, first
            offer = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (first,))
        transition(self.store, first, "CANCELLED")
        self.assertFalse(self.store.read("SELECT * FROM jobs WHERE order_id=?", (first,)))
        with self.assertRaises(Problem):
            accept_offer(self.store, "rider", offer[0]["id"])
        with self.store.transaction() as db:
            db.execute("UPDATE jobs SET due_at=? WHERE order_id=?", (time.time(), second))
        dispatch_once(self.store)
        pending = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (second,))
        self.assertEqual(len(pending), 1)

    def test_dispatch_retries_when_rider_arrives_later(self):
        oid = self.ready("late-rider")
        now = time.time()
        dispatch_once(self.store, now)
        job = self.store.read("SELECT * FROM jobs WHERE order_id=?", (oid,))[0]
        self.assertGreater(job["due_at"], now)
        self.rider("new-rider")
        dispatch_once(self.store, job["due_at"] + 0.01)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (oid,))[0]
        self.assertEqual(accept_offer(self.store, "new-rider", offer["id"]), oid)
        self.assertEqual(accept_offer(self.store, "new-rider", offer["id"]), oid)

    def test_moved_rider_is_replaced_before_offer_expiry(self):
        self.rider("near")
        self.rider("backup", lng=77.591)
        oid = self.ready("rider-moved")
        dispatch_once(self.store)
        offer = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (oid,))[0]
        self.assertEqual(offer["rider_id"], "near")
        update_location(self.store, "near", {"lat": 13.1, "lng": 77.59})
        with self.assertRaises(Problem) as error:
            accept_offer(self.store, "near", offer["id"])
        self.assertEqual(error.exception.code, "RIDER_TOO_FAR")
        dispatch_once(self.store)
        pending = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (oid,))
        self.assertEqual([row["rider_id"] for row in pending], ["backup"])

    def test_stale_offer_is_requeued_without_waiting_for_expiry(self):
        self.rider("near")
        self.rider("backup", lng=77.591)
        oid = self.ready("rider-stale")
        dispatch_once(self.store)
        with self.store.transaction() as db:
            db.execute("UPDATE riders SET seen_at=? WHERE id='near'", (time.time() - 61,))
        dispatch_once(self.store)
        pending = self.store.read("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", (oid,))
        self.assertEqual([row["rider_id"] for row in pending], ["backup"])


if __name__ == "__main__":
    unittest.main()
