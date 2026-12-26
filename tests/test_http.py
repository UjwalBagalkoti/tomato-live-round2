"""Exercise the local HTTP API through its public routes."""
import json
import concurrent.futures
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tomato.orders import create_order, demo_payment, transition, update_location
from tomato.dispatch import Worker, accept_offer, dispatch_once
from tomato.demo import start_demo
from tomato.server import Handler, TomatoHTTPServer
from tomato.store import Store


class QuietHandler(Handler):
    def log_message(self, format, *args):
        pass


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = TomatoHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.server.store = Store(str(Path(self.temp.name) / "http.sqlite3"))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_order_and_support(self):
        body = {"customer_id": "c1", "restaurant_id": "s1", "total": 99,
                "pickup": {"lat": 12.97, "lng": 77.59}, "dropoff": {"lat": 12.98, "lng": 77.60}}
        req = Request(self.base + "/api/orders", json.dumps(body).encode(),
                      {"Content-Type": "application/json", "Idempotency-Key": "http-1"})
        with urlopen(req, timeout=5) as response:
            self.assertEqual(response.status, 201)
            order = json.load(response)
        with urlopen(self.base + "/api/orders/" + order["id"], timeout=5) as response:
            self.assertEqual(json.load(response)["status"], "PLACED")
        req = Request(self.base + "/api/support/ask", json.dumps({"order_id": order["id"],
                      "question": "Where is my order?"}).encode(), {"Content-Type": "application/json"})
        with urlopen(req, timeout=5) as response:
            self.assertEqual(json.load(response)["status"], "PLACED")

    def test_openapi_and_tracking_stream(self):
        with urlopen(self.base + "/openapi.json", timeout=5) as response:
            spec = json.load(response)
        self.assertIn("/api/orders/{id}/track", spec["paths"])
        self.assertIn("CreateOrder", spec["components"]["schemas"])
        body = {"customer_id": "c", "restaurant_id": "r", "total": 10,
                "pickup": {"lat": 1, "lng": 1}, "dropoff": {"lat": 1.01, "lng": 1.01}}
        req = Request(self.base + "/api/orders", json.dumps(body).encode(),
                      {"Content-Type": "application/json", "Idempotency-Key": "stream-1"})
        with urlopen(req, timeout=5) as response:
            oid = json.load(response)["id"]
        with urlopen(self.base + "/api/orders/" + oid + "/track", timeout=5) as response:
            self.assertTrue(response.readline().startswith(b"id: "))
            self.assertEqual(response.readline().strip(), b"event: snapshot")
            self.assertEqual(json.loads(response.readline()[6:])["status"], "PLACED")
            response.readline()
            demo_payment(self.server.store, oid)
            transition(self.server.store, oid, "ACCEPTED")
            self.assertTrue(response.readline().startswith(b"id: "))
            self.assertEqual(response.readline().strip(), b"event: status")
            self.assertEqual(json.loads(response.readline()[6:])["status"], "ACCEPTED")

    def test_local_dashboard_completes_a_delivery(self):
        self.server.demo_enabled = True
        worker = Worker(self.server.store)
        worker.start()
        try:
            with urlopen(self.base + "/demo", timeout=5) as response:
                self.assertIn(b"Delivery monitor", response.read())
            req = Request(self.base + "/api/demo/start", b"{}", {"Content-Type": "application/json"})
            with patch("tomato.server.start_demo", side_effect=lambda store, stop: start_demo(store, stop, pace=0.05)):
                with urlopen(req, timeout=5) as response:
                    self.assertEqual(response.status, 201)
                    oid = json.load(response)["order_id"]
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                snapshot = self.server.store.snapshot(oid)
                if snapshot["status"] == "DELIVERED":
                    break
                time.sleep(0.1)
            self.assertIsNotNone(snapshot["rider_id"])
            self.assertEqual(snapshot["status"], "DELIVERED")
            kinds = self.server.store.read("SELECT kind FROM events WHERE order_id=?", (oid,))
            self.assertIn("location", [event["kind"] for event in kinds])
            with urlopen(self.base + "/api/orders/" + oid + "/timeline", timeout=5) as response:
                summary = json.load(response)
            self.assertEqual(summary["status"], "DELIVERED")
            self.assertEqual([item["milestone"] for item in summary["milestones"]],
                             ["PLACED", "ACCEPTED", "READY", "RIDER_ASSIGNED", "PICKED_UP", "DELIVERED"])
            self.assertGreater(summary["location_updates"], 0)
            self.assertIsNotNone(summary["dispatch_seconds"])
            self.assertIsNotNone(summary["delivery_seconds"])
        finally:
            worker.stop()
            worker.join(timeout=5)

    def test_concurrent_tracking_closes_on_cancellation(self):
        body = {"customer_id": "c", "restaurant_id": "r", "total": 10,
                "pickup": {"lat": 1, "lng": 1}, "dropoff": {"lat": 1.01, "lng": 1.01}}
        req = Request(self.base + "/api/orders", json.dumps(body).encode(),
                      {"Content-Type": "application/json", "Idempotency-Key": "fanout"})
        with urlopen(req, timeout=5) as response:
            oid = json.load(response)["id"]
        ready = threading.Barrier(13, timeout=10)

        def watch():
            with urlopen(self.base + "/api/orders/" + oid + "/track", timeout=10) as response:
                first_id = int(response.readline().decode().split(":")[1])
                self.assertEqual(response.readline().strip(), b"event: snapshot")
                response.readline()
                response.readline()
                ready.wait()
                remainder = response.read()
                return first_id, remainder

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(watch) for _ in range(12)]
            ready.wait()
            transition(self.server.store, oid, "CANCELLED")
            results = [future.result(timeout=12) for future in futures]
        self.assertTrue(all(b'"CANCELLED"' in data for _, data in results))
        req = Request(self.base + "/api/orders/" + oid + "/track",
                      headers={"Last-Event-ID": str(results[0][0])})
        with urlopen(req, timeout=5) as response:
            self.assertIn(b'"CANCELLED"', response.read())

    def test_cancelled_order_can_be_reopened_in_monitor(self):
        body = {"customer_id": "c", "restaurant_id": "r", "total": 10,
                "pickup": {"lat": 1, "lng": 1}, "dropoff": {"lat": 1.01, "lng": 1.01}}
        req = Request(self.base + "/api/orders", json.dumps(body).encode(),
                      {"Content-Type": "application/json", "Idempotency-Key": "cancel-monitor"})
        with urlopen(req, timeout=5) as response:
            oid = json.load(response)["id"]
        req = Request(self.base + "/api/orders/" + oid + "/status", b'{"status":"CANCELLED"}',
                      {"Content-Type": "application/json"})
        with urlopen(req, timeout=5) as response:
            self.assertEqual(json.load(response)["status"], "CANCELLED")
        with urlopen(self.base + "/api/orders/" + oid + "/track", timeout=5) as response:
            data = response.read()
            self.assertIn(b"event: snapshot", data)
            self.assertIn(b'"CANCELLED"', data)
        with urlopen(self.base + "/api/orders/" + oid + "/timeline", timeout=5) as response:
            summary = json.load(response)
        self.assertIsNone(summary["dispatch_seconds"])
        self.assertIsNone(summary["delivery_seconds"])
        self.assertEqual(summary["milestones"][-1]["milestone"], "CANCELLED")

    def test_history_pages_are_ordered_and_validate_limits(self):
        body = {"customer_id": "c", "restaurant_id": "r", "total": 10,
                "pickup": {"lat": 1, "lng": 1}, "dropoff": {"lat": 1.01, "lng": 1.01}}
        req = Request(self.base + "/api/orders", json.dumps(body).encode(),
                      {"Content-Type": "application/json", "Idempotency-Key": "history"})
        with urlopen(req, timeout=5) as response:
            oid = json.load(response)["id"]
        demo_payment(self.server.store, oid)
        transition(self.server.store, oid, "ACCEPTED")
        base = self.base + "/api/orders/" + oid + "/history"
        with urlopen(base + "?limit=1", timeout=5) as response:
            first = json.load(response)
        self.assertTrue(first["has_more"])
        transition(self.server.store, oid, "CANCELLED")
        with urlopen(base + "?limit=2&after=" + str(first["next_after"]) + "&through=" + str(first["through"]), timeout=5) as response:
            second = json.load(response)
        self.assertFalse(second["has_more"])
        self.assertEqual(second["through"], first["through"])
        events = first["events"] + second["events"]
        self.assertEqual([event["data"]["status"] for event in events], ["PLACED", "ACCEPTED"])
        self.assertEqual(len({event["seq"] for event in events}), 2)
        with urlopen(base + "?after=" + str(second["next_after"]), timeout=5) as response:
            self.assertEqual(json.load(response)["events"][0]["data"]["status"], "CANCELLED")
        for query in ("?limit=0", "?limit=501", "?after=-1", "?after=1&after=2", "?after=9999999999999999999", "?through=-1"):
            with self.assertRaises(HTTPError) as error:
                urlopen(base + query, timeout=5)
            self.assertEqual(error.exception.code, 400)

    def test_tracking_heartbeat_and_repeated_resume(self):
        store = self.server.store
        oid, _ = create_order(store, "long-stream", {
            "customer_id": "c", "restaurant_id": "r", "total": 10,
            "pickup": {"lat": 1, "lng": 1}, "dropoff": {"lat": 1.01, "lng": 1.01}})
        demo_payment(store, oid)
        transition(store, oid, "ACCEPTED")
        transition(store, oid, "READY")
        with store.transaction() as db:
            db.execute("INSERT INTO riders VALUES(?,?,?,?,?)", ("rider", 1, 1, 1, time.time()))
        dispatch_once(store)
        offer = store.read("SELECT id FROM offers WHERE order_id=?", (oid,))[0]
        accept_offer(store, "rider", offer["id"])
        url = self.base + "/api/orders/" + oid + "/track"
        with urlopen(url, timeout=15) as response:
            cursor = int(response.readline().decode().split(":")[1])
            response.readline()
            response.readline()
            response.readline()
            self.assertEqual(response.readline().strip(), b": heartbeat")
        for i in range(12):
            update_location(store, "rider", {"lat": 1 + (i + 1) * 0.0001, "lng": 1})
            request = Request(url, headers={"Last-Event-ID": str(cursor)})
            with urlopen(request, timeout=5) as response:
                next_cursor = int(response.readline().decode().split(":")[1])
                self.assertGreater(next_cursor, cursor)
                self.assertEqual(response.readline().strip(), b"event: location")
                self.assertAlmostEqual(json.loads(response.readline()[6:])["location"]["lat"], 1 + (i + 1) * 0.0001)
                cursor = next_cursor


if __name__ == "__main__":
    unittest.main()
