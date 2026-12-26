"""Verify persistence and local demonstration recovery across a restart."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tomato.demo import launch_demo, resume_pending_demos, start_demo
from tomato.dispatch import accept_offer, dispatch_once
from tomato.orders import create_order, transition, update_location
from tomato.store import Store


class RecoveryTests(unittest.TestCase):
    def test_picked_up_demo_resumes_from_persisted_location(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "restart.sqlite3")
            store = Store(path)
            stopped = threading.Event()
            stopped.set()
            oid, thread = start_demo(store, stopped)
            thread.join(timeout=2)
            dispatch_once(store)
            offer = store.read("SELECT * FROM offers WHERE order_id=?", (oid,))[0]
            accept_offer(store, offer["rider_id"], offer["id"])
            transition(store, oid, "PICKED_UP")
            update_location(store, offer["rider_id"], {"lat": 12.975, "lng": 77.597})
            ordinary, _ = create_order(store, "ordinary", {
                "customer_id": "c", "restaurant_id": "r", "total": 10,
                "pickup": {"lat": 12.97, "lng": 77.59},
                "dropoff": {"lat": 12.98, "lng": 77.60}})

            reopened = Store(path)
            stopping = threading.Event()
            with patch("tomato.demo.launch_demo", side_effect=lambda s, o, e: launch_demo(s, o, e, pace=0.01)):
                threads = resume_pending_demos(reopened, stopping)
            try:
                self.assertEqual(len(threads), 1)
                threads[0].join(timeout=5)
                self.assertFalse(threads[0].is_alive())
                self.assertEqual(reopened.snapshot(oid)["status"], "DELIVERED")
                self.assertEqual(reopened.snapshot(ordinary)["status"], "PLACED")
            finally:
                stopping.set()
                for thread in threads:
                    thread.join(timeout=5)
