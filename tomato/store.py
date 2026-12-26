"""SQLite persistence for orders, rider locations, dispatch jobs and events."""
import contextlib
import json
import math
import sqlite3
import threading
import time

from .domain import ASSUMED_SPEED_KMH, RIDER_OFFLINE_SECONDS, TERMINAL_STATUSES

SCHEMA = """
CREATE TABLE IF NOT EXISTS riders (
 id TEXT PRIMARY KEY, capacity INTEGER NOT NULL CHECK(capacity > 0),
 lat REAL, lng REAL, seen_at REAL
);
CREATE TABLE IF NOT EXISTS orders (
 id TEXT PRIMARY KEY, idem_key TEXT NOT NULL UNIQUE, request_json TEXT NOT NULL,
 customer_id TEXT NOT NULL, restaurant_id TEXT NOT NULL,
 pickup_lat REAL NOT NULL, pickup_lng REAL NOT NULL,
 dropoff_lat REAL NOT NULL, dropoff_lng REAL NOT NULL, total REAL NOT NULL,
 status TEXT NOT NULL, paid INTEGER NOT NULL DEFAULT 0, rider_id TEXT,
 created_at REAL NOT NULL, updated_at REAL NOT NULL, ready_at REAL
);
CREATE TABLE IF NOT EXISTS offline_notifications (rider_id TEXT PRIMARY KEY, seen_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (order_id TEXT PRIMARY KEY, due_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS demo_runs (order_id TEXT PRIMARY KEY, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(due_at,order_id);
CREATE INDEX IF NOT EXISTS riders_seen ON riders(seen_at);
CREATE TABLE IF NOT EXISTS offers (
 id TEXT PRIMARY KEY, order_id TEXT NOT NULL, rider_id TEXT NOT NULL,
 status TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_offer_per_order ON offers(order_id) WHERE status='PENDING';
CREATE INDEX IF NOT EXISTS offers_rider_status ON offers(rider_id,status,expires_at);
CREATE INDEX IF NOT EXISTS offers_order_status ON offers(order_id,status);
CREATE INDEX IF NOT EXISTS orders_rider_status ON orders(rider_id,status);
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
 kind TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_order_seq ON events(order_id,seq);
"""


def distance_km(lat1, lng1, lat2, lng2):
    """Great-circle distance in kilometres."""
    a, b = math.radians(lat1), math.radians(lat2)
    dlat, dlng = b - a, math.radians(lng2 - lng1)
    h = math.sin(dlat / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(dlng / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(h)))


class Store:
    def __init__(self, path):
        self.path = path
        self._changes = threading.Condition()
        self._version = 0
        with contextlib.closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    @contextlib.contextmanager
    def transaction(self):
        """Serialize writes so capacity and assignment decisions are atomic."""
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            changed = db.total_changes > 0
            db.commit()
            if changed:
                # Notify local tracking readers only after the transaction is visible.
                with self._changes:
                    self._version += 1
                    self._changes.notify_all()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def change_version(self):
        with self._changes:
            return self._version

    def wait_for_change(self, version, timeout):
        """Wait for local commits, with a timeout for writes from other processes."""
        with self._changes:
            self._changes.wait_for(lambda: self._version != version, timeout=timeout)

    def read(self, sql, args=()):
        with contextlib.closing(self.connect()) as db:
            return [dict(row) for row in db.execute(sql, args)]

    def tracking(self, db, order_id):
        row = db.execute("""SELECT o.*, r.lat AS rider_lat, r.lng AS rider_lng,
            r.seen_at AS rider_seen FROM orders o LEFT JOIN riders r ON r.id=o.rider_id
            WHERE o.id=?""", (order_id,)).fetchone()
        if row is None:
            raise KeyError("Order not found")
        if row["status"] in TERMINAL_STATUSES:
            # A rider may serve another order later. Preserve this order's final
            # recorded position instead of showing the rider's subsequent trips.
            final = db.execute("""SELECT payload FROM events WHERE order_id=? AND kind='status'
                ORDER BY seq DESC LIMIT 1""", (order_id,)).fetchone()
            if final:
                payload = json.loads(final["payload"])
                if payload["status"] == row["status"]:
                    if payload["location"]:
                        payload["location"]["online"] = False
                        payload["location"]["final"] = True
                    return payload
        location = None
        eta = None
        if row["rider_lat"] is not None:
            location = {"lat": row["rider_lat"], "lng": row["rider_lng"], "seen_at": row["rider_seen"]}
            online = row["rider_seen"] is not None and time.time() - row["rider_seen"] < RIDER_OFFLINE_SECONDS
            location["online"] = online
            if row["status"] in TERMINAL_STATUSES:
                location["online"] = False
                location["final"] = True
            distance = distance_km(row["rider_lat"], row["rider_lng"], row["dropoff_lat"], row["dropoff_lng"])
            if row["status"] == "READY":
                distance = (distance_km(row["rider_lat"], row["rider_lng"], row["pickup_lat"], row["pickup_lng"])
                            + distance_km(row["pickup_lat"], row["pickup_lng"], row["dropoff_lat"], row["dropoff_lng"]))
            if online and row["status"] in ("READY", "PICKED_UP"):
                eta = math.ceil(distance / ASSUMED_SPEED_KMH * 60)
        return {"id": order_id, "status": row["status"], "rider_id": row["rider_id"],
                "location": location, "eta_minutes": eta}

    def event(self, db, order_id, kind):
        payload = self.tracking(db, order_id)
        db.execute("INSERT INTO events(order_id,kind,payload,created_at) VALUES(?,?,?,?)",
                   (order_id, kind, json.dumps(payload), time.time()))

    def snapshot(self, order_id):
        with contextlib.closing(self.connect()) as db:
            return self.tracking(db, order_id)
