"""Local HTTP API and SSE tracking for Tomato Live."""
import argparse
import contextlib
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .demo import resume_pending_demos, start_demo
from .dispatch import Worker, accept_offer
from .orders import Problem, create_order, identifier, number, order_details, point, transition, update_location
from .spec import build_openapi
from .store import Store
from .support import ask
from .timeline import delivery_timeline, event_history

ROUTES = {
    "/api/orders": "POST", "/api/orders/{id}": "GET", "/api/orders/{id}/status": "POST",
    "/api/orders/{id}/track": "GET", "/api/riders/{id}/location": "POST",
    "/api/orders/{id}/timeline": "GET",
    "/api/orders/{id}/history": "GET",
    "/api/riders/{id}/offers": "GET", "/api/riders/{id}/offers/{offerId}/accept": "POST",
    "/api/support/ask": "POST", "/api/eval/actors": "POST",
}


def openapi():
    return build_openapi(ROUTES)


def create_actors(store, body):
    if os.environ.get("ENABLE_EVAL_ACTORS") != "1":
        raise Problem(404, "NOT_FOUND", "Demo actors are disabled")
    counts = {}
    for name in ("riders", "restaurants", "customers"):
        value = body.get(name, 0)
        if type(value) is not int or not 0 <= value <= 1000:
            raise Problem(400, "INVALID_INPUT", f"{name} must be an integer between 0 and 1000")
        counts[name] = value
    near = point(body.get("near"), "near")
    capacity = body.get("rider_capacity", 2)
    if type(capacity) is not int or not 1 <= capacity <= 20:
        raise Problem(400, "INVALID_INPUT", "rider_capacity must be an integer between 1 and 20")
    result = {name: [] for name in counts}
    with store.transaction() as db:
        for name, count in counts.items():
            for _ in range(count):
                actor_id = str(uuid.uuid4())
                actor = {"id": actor_id}
                if name == "riders":
                    db.execute("INSERT INTO riders VALUES(?,?,?,?,?)", (actor_id, capacity, *near, time.time()))
                    actor["capacity"] = capacity
                result[name].append(actor)
    return result


class TomatoHTTPServer(ThreadingHTTPServer):
    """Stop tracking streams before closing the database-owning server."""
    daemon_threads = False
    block_on_close = True
    request_queue_size = 64

    def __init__(self, *args, **kwargs):
        self.stopping = threading.Event()
        self.demo_threads = []
        self.demo_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def server_close(self):
        self.stopping.set()
        super().server_close()
        for thread in self.demo_threads:
            thread.join(timeout=5)


class Handler(BaseHTTPRequestHandler):
    server_version = "TomatoLive/0.1"

    @property
    def store(self):
        return self.server.store

    def json_response(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 65536:
                raise ValueError
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
            return body
        except (ValueError, UnicodeDecodeError):
            raise Problem(400, "INVALID_JSON", "Expected a JSON object of at most 64 KiB")

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def handle_request(self, method):
        request = urlsplit(self.path)
        path = request.path
        try:
            if method == "GET" and path == "/demo" and getattr(self.server, "demo_enabled", False):
                data = Path(__file__).with_name("dashboard.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            if method == "GET" and path == "/openapi.json":
                return self.json_response(200, openapi())
            if method == "GET" and path in ("/", "/docs"):
                data = ("<h1>Tomato Live local API</h1><p>Development demonstration.</p>"
                        + ("<p><a href='/demo'>Delivery monitor</a></p>" if getattr(self.server, "demo_enabled", False) else "") +
                        "<p><a href='/openapi.json'>OpenAPI specification</a></p>" +
                        "<ul>" + "".join(f"<li>{m} {p}</li>" for p, m in ROUTES.items()) + "</ul>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            body = self.read_body() if method == "POST" else {}
            if method == "POST" and path == "/api/demo/start" and getattr(self.server, "demo_enabled", False):
                order_id, thread = start_demo(self.store, self.server.stopping)
                with self.server.demo_lock:
                    self.server.demo_threads = [t for t in self.server.demo_threads if t.is_alive()]
                    self.server.demo_threads.append(thread)
                return self.json_response(201, {"order_id": order_id})
            if method == "POST" and path == "/api/orders":
                oid, created = create_order(self.store, self.headers.get("Idempotency-Key"), body)
                return self.json_response(201 if created else 200, order_details(self.store, oid))
            if method == "POST" and path == "/api/eval/actors":
                return self.json_response(201, create_actors(self.store, body))
            if method == "POST" and path == "/api/support/ask":
                oid = identifier(body.get("order_id"), "order_id")
                return self.json_response(200, ask(self.store, oid, body.get("question")))
            match = re.fullmatch(r"/api/orders/([^/]+)(/status|/track|/timeline|/history)?", path)
            if match:
                oid, action = match.groups()
                if method == "GET" and not action:
                    return self.json_response(200, order_details(self.store, oid))
                if method == "POST" and action == "/status":
                    transition(self.store, oid, body.get("status"))
                    return self.json_response(200, order_details(self.store, oid))
                if method == "GET" and action == "/track":
                    return self.stream(oid)
                if method == "GET" and action == "/timeline":
                    return self.json_response(200, delivery_timeline(self.store, oid))
                if method == "GET" and action == "/history":
                    query = parse_qs(request.query, keep_blank_values=True)
                    values = []
                    for name, default in (("after", "0"), ("limit", "100")):
                        raw = query.get(name, [default])
                        if len(raw) != 1 or not re.fullmatch(r"[0-9]{1,19}", raw[0]):
                            raise Problem(400, "INVALID_INPUT", f"{name} must be a nonnegative integer")
                        values.append(int(raw[0]))
                    if "through" in query:
                        raw = query["through"]
                        if len(raw) != 1 or not re.fullmatch(r"[0-9]{1,19}", raw[0]):
                            raise Problem(400, "INVALID_INPUT", "through must be a nonnegative integer")
                        values.append(int(raw[0]))
                    return self.json_response(200, event_history(self.store, oid, *values))
            match = re.fullmatch(r"/api/riders/([^/]+)/(location|offers)(?:/([^/]+)/accept)?", path)
            if match:
                rid, action, offer = match.groups()
                if method == "POST" and action == "location" and not offer:
                    update_location(self.store, rid, body)
                    return self.json_response(200, {"ok": True})
                if method == "GET" and action == "offers" and not offer:
                    offers = self.store.read("""SELECT id AS offer_id,order_id FROM offers
                        WHERE rider_id=? AND status='PENDING' AND expires_at>? ORDER BY created_at""", (rid, time.time()))
                    return self.json_response(200, {"offers": offers})
                if method == "POST" and action == "offers" and offer:
                    oid = accept_offer(self.store, rid, offer)
                    return self.json_response(200, {"order_id": oid})
            raise Problem(404, "NOT_FOUND", "Route not found")
        except Problem as exc:
            self.json_response(exc.status, {"error": {"code": exc.code, "message": str(exc)}})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            logging.exception("Request failed")
            self.json_response(500, {"error": {"code": "INTERNAL_ERROR", "message": "Request failed"}})

    def stream(self, oid):
        try:
            snapshot = self.store.snapshot(oid)
        except KeyError:
            raise Problem(404, "NOT_FOUND", "Order not found")
        try:
            cursor = max(0, int(self.headers.get("Last-Event-ID", "0")))
        except ValueError:
            raise Problem(400, "INVALID_INPUT", "Last-Event-ID must be an integer")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            if not cursor:
                # Read the snapshot and event cursor from the same database view.
                with contextlib.closing(self.store.connect()) as db:
                    db.execute("BEGIN")
                    snapshot = self.store.tracking(db, oid)
                    cursor = db.execute("SELECT coalesce(max(seq),0) FROM events WHERE order_id=?", (oid,)).fetchone()[0]
                    db.commit()
                self.wfile.write(f"id: {cursor}\nevent: snapshot\ndata: {json.dumps(snapshot)}\n\n".encode())
                self.wfile.flush()
                if snapshot["status"] in ("DELIVERED", "CANCELLED"):
                    return
            heartbeat = time.monotonic()
            while not self.server.stopping.is_set():
                version = self.store.change_version()
                events = self.store.read("SELECT seq,kind,payload FROM events WHERE order_id=? AND seq>? ORDER BY seq LIMIT 100", (oid, cursor))
                for event in events:
                    cursor = event["seq"]
                    self.wfile.write(f"id: {cursor}\nevent: {event['kind']}\ndata: {event['payload']}\n\n".encode())
                    if event["kind"] == "status" and json.loads(event["payload"])["status"] in ("DELIVERED", "CANCELLED"):
                        self.wfile.flush()
                        return
                if not events and snapshot["status"] in ("DELIVERED", "CANCELLED"):
                    return
                if events or time.monotonic() - heartbeat >= 10:
                    if not events:
                        self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    heartbeat = time.monotonic()
                if not events:
                    self.store.wait_for_change(version, 0.5)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception:
            logging.exception("Tracking stream stopped unexpectedly")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Enable the local demonstration dashboard")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    store = Store(os.environ.get("TOMATO_DB", "tomato-demo.sqlite3" if args.demo else "tomato.sqlite3"))
    server = TomatoHTTPServer(("127.0.0.1", int(os.environ.get("PORT", "8000"))), Handler)
    server.store = store
    server.demo_enabled = args.demo
    worker = Worker(store)
    worker.start()
    if args.demo:
        server.demo_threads.extend(resume_pending_demos(store, server.stopping))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop()
        worker.join(timeout=5)
        server.server_close()


if __name__ == "__main__":
    main()
