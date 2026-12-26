"""Asynchronous dispatch with atomic offers and capacity reservations."""
import threading
import time
import uuid

from .domain import RIDER_OFFLINE_SECONDS
from .geo import RiderGrid
from .orders import Problem
from .store import distance_km

OFFER_SECONDS = 30
OFFLINE_SECONDS = RIDER_OFFLINE_SECONDS
RADIUS_KM = 5
RETRY_SECONDS = 2


def load_count(db, rider_id, now, omit_offer=""):
    assigned = db.execute("""SELECT count(*) FROM orders WHERE rider_id=?
        AND status IN ('READY','PICKED_UP')""", (rider_id,)).fetchone()[0]
    pending = db.execute("""SELECT count(*) FROM offers WHERE rider_id=? AND status='PENDING'
        AND expires_at>? AND id<>?""", (rider_id, now, omit_offer)).fetchone()[0]
    return assigned + pending


def publish_offline_events(store, db, now):
    """Publish one offline update per stale location for active orders."""
    riders = db.execute("""SELECT DISTINCT r.id,r.seen_at FROM riders r
        JOIN orders o ON o.rider_id=r.id AND o.status IN ('READY','PICKED_UP')
        LEFT JOIN offline_notifications n ON n.rider_id=r.id
        WHERE r.seen_at<=? AND (n.seen_at IS NULL OR n.seen_at<>r.seen_at)""",
                        (now - OFFLINE_SECONDS,)).fetchall()
    for rider in riders:
        orders = db.execute("SELECT id FROM orders WHERE rider_id=? AND status IN ('READY','PICKED_UP')",
                            (rider["id"],)).fetchall()
        for order in orders:
            store.event(db, order["id"], "location")
        db.execute("INSERT OR REPLACE INTO offline_notifications VALUES(?,?)", (rider["id"], rider["seen_at"]))


def release_unavailable_offers(db, now):
    """Requeue offers immediately when the rider can no longer reach pickup."""
    offers = db.execute("""SELECT f.id,f.order_id,r.lat,r.lng,r.seen_at,o.pickup_lat,o.pickup_lng
        FROM offers f JOIN riders r ON r.id=f.rider_id JOIN orders o ON o.id=f.order_id
        WHERE f.status='PENDING' AND f.expires_at>?""", (now,)).fetchall()
    for offer in offers:
        stale = offer["seen_at"] is None or now - offer["seen_at"] >= OFFLINE_SECONDS
        far = (offer["lat"] is None or offer["lng"] is None or
               distance_km(offer["lat"], offer["lng"], offer["pickup_lat"], offer["pickup_lng"]) > RADIUS_KM)
        if stale or far:
            db.execute("UPDATE offers SET status='UNAVAILABLE' WHERE id=?", (offer["id"],))
            db.execute("UPDATE jobs SET due_at=? WHERE order_id=?", (now, offer["order_id"]))


def dispatch_once(store, now=None):
    """Process due jobs. Each decision is serialized with accept and location writes."""
    with store.transaction() as db:
        now = time.time() if now is None else now
        publish_offline_events(store, db, now)
        db.execute("UPDATE offers SET status='EXPIRED' WHERE status='PENDING' AND expires_at<=?", (now,))
        release_unavailable_offers(db, now)
        jobs = db.execute("SELECT order_id FROM jobs WHERE due_at<=? ORDER BY due_at,order_id LIMIT 200", (now,)).fetchall()
        if not jobs:
            return
        riders = db.execute("SELECT * FROM riders WHERE seen_at>? AND lat IS NOT NULL", (now - OFFLINE_SECONDS,)).fetchall()
        grid = RiderGrid(riders)
        loads = {rider["id"]: 0 for rider in riders}
        for row in db.execute("""SELECT rider_id,count(*) AS n FROM orders
            WHERE rider_id IS NOT NULL AND status IN ('READY','PICKED_UP') GROUP BY rider_id"""):
            if row["rider_id"] in loads:
                loads[row["rider_id"]] += row["n"]
        for row in db.execute("""SELECT rider_id,count(*) AS n FROM offers
            WHERE status='PENDING' AND expires_at>? GROUP BY rider_id""", (now,)):
            if row["rider_id"] in loads:
                loads[row["rider_id"]] += row["n"]
        for job in jobs:
            oid = job["order_id"]
            order = db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            if not order or order["status"] != "READY" or order["rider_id"]:
                db.execute("DELETE FROM jobs WHERE order_id=?", (oid,))
                continue
            active = db.execute("SELECT expires_at FROM offers WHERE order_id=? AND status='PENDING'", (oid,)).fetchone()
            if active:
                db.execute("UPDATE jobs SET due_at=? WHERE order_id=?", (active[0], oid))
                continue
            recent = {row[0] for row in db.execute("""SELECT rider_id FROM offers
                WHERE order_id=? AND created_at>?""", (oid, now - 60))}
            candidates = []
            for rider in grid.nearby(order["pickup_lat"], order["pickup_lng"], RADIUS_KM):
                if rider["id"] in recent or loads[rider["id"]] >= rider["capacity"]:
                    continue
                distance = distance_km(order["pickup_lat"], order["pickup_lng"], rider["lat"], rider["lng"])
                if distance <= RADIUS_KM:
                    candidates.append((distance, rider["id"]))
            if not candidates:
                db.execute("UPDATE jobs SET due_at=? WHERE order_id=?", (now + RETRY_SECONDS, oid))
                continue
            _, rid = min(candidates)
            offer_id = str(uuid.uuid4())
            db.execute("INSERT INTO offers VALUES(?,?,?,'PENDING',?,?)", (offer_id, oid, rid, now, now + OFFER_SECONDS))
            loads[rid] += 1
            db.execute("UPDATE jobs SET due_at=? WHERE order_id=?", (now + OFFER_SECONDS, oid))


def accept_offer(store, rider_id, offer_id):
    with store.transaction() as db:
        # Check the clock after acquiring the write transaction.
        now = time.time()
        offer = db.execute("SELECT * FROM offers WHERE id=? AND rider_id=?", (offer_id, rider_id)).fetchone()
        if not offer:
            raise Problem(404, "NOT_FOUND", "Offer not found for this rider")
        if offer["status"] == "ACCEPTED":
            return offer["order_id"]
        if offer["status"] != "PENDING" or offer["expires_at"] <= now:
            raise Problem(409, "OFFER_EXPIRED", "Offer is no longer available")
        rider = db.execute("SELECT * FROM riders WHERE id=?", (rider_id,)).fetchone()
        order = db.execute("SELECT status,rider_id,pickup_lat,pickup_lng FROM orders WHERE id=?",
                           (offer["order_id"],)).fetchone()
        if not rider or rider["seen_at"] is None or now - rider["seen_at"] >= OFFLINE_SECONDS:
            raise Problem(409, "RIDER_OFFLINE", "Rider is offline")
        if not order or order["status"] != "READY" or order["rider_id"]:
            raise Problem(409, "ORDER_ASSIGNED", "Order is no longer available")
        if (rider["lat"] is None or rider["lng"] is None or
                distance_km(rider["lat"], rider["lng"], order["pickup_lat"], order["pickup_lng"]) > RADIUS_KM):
            raise Problem(409, "RIDER_TOO_FAR", "Rider is outside the pickup radius")
        if load_count(db, rider_id, now, offer_id) >= rider["capacity"]:
            raise Problem(409, "RIDER_FULL", "Rider has no remaining capacity")
        oid = offer["order_id"]
        db.execute("UPDATE offers SET status='ACCEPTED' WHERE id=?", (offer_id,))
        db.execute("UPDATE orders SET rider_id=?,updated_at=? WHERE id=?", (rider_id, now, oid))
        db.execute("DELETE FROM jobs WHERE order_id=?", (oid,))
        store.event(db, oid, "assigned")
        return oid


class Worker(threading.Thread):
    def __init__(self, store):
        super().__init__(daemon=True, name="dispatch-worker")
        self.store = store
        self.stop_event = threading.Event()

    def run(self):
        import logging
        while not self.stop_event.is_set():
            try:
                dispatch_once(self.store)
            except Exception:
                logging.exception("Dispatch cycle failed")
            self.stop_event.wait(0.5)

    def stop(self):
        self.stop_event.set()
