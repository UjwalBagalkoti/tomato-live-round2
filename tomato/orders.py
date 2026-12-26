"""Order lifecycle and rider location operations."""
import json
import math
import time
import uuid

from .domain import ORDER_TRANSITIONS


class Problem(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def identifier(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise Problem(400, "INVALID_INPUT", f"{name} must be a nonempty string of at most 120 characters")
    return value.strip()


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise Problem(400, "INVALID_INPUT", f"{name} must be between {low} and {high}")
    return value


def point(value, name):
    if not isinstance(value, dict):
        raise Problem(400, "INVALID_INPUT", f"{name} must contain lat and lng")
    return (number(value.get("lat"), f"{name}.lat", -90, 90),
            number(value.get("lng"), f"{name}.lng", -180, 180))


def create_order(store, key, body):
    key = identifier(key, "Idempotency-Key")
    customer = identifier(body.get("customer_id"), "customer_id")
    restaurant = identifier(body.get("restaurant_id"), "restaurant_id")
    pickup = point(body.get("pickup"), "pickup")
    dropoff = point(body.get("dropoff"), "dropoff")
    total = number(body.get("total"), "total", 0.01, 1000000)
    request = json.dumps([customer, restaurant, pickup, dropoff, total], separators=(",", ":"))
    now, order_id = time.time(), str(uuid.uuid4())
    with store.transaction() as db:
        previous = db.execute("SELECT id,request_json FROM orders WHERE idem_key=?", (key,)).fetchone()
        if previous:
            if previous["request_json"] != request:
                raise Problem(409, "KEY_REUSED", "The idempotency key was used for a different order")
            return previous["id"], False
        db.execute("""INSERT INTO orders(id,idem_key,request_json,customer_id,restaurant_id,
            pickup_lat,pickup_lng,dropoff_lat,dropoff_lng,total,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,'PLACED',?,?)""",
                   (order_id, key, request, customer, restaurant, *pickup, *dropoff, total, now, now))
        store.event(db, order_id, "status")
    return order_id, True


def order_details(store, order_id):
    rows = store.read("""SELECT id,customer_id,restaurant_id,status,total,paid,rider_id,created_at,updated_at,
        pickup_lat,pickup_lng,dropoff_lat,dropoff_lng FROM orders WHERE id=?""", (order_id,))
    if not rows:
        raise Problem(404, "NOT_FOUND", "Order not found")
    order = rows[0]
    order["pickup"] = {"lat": order.pop("pickup_lat"), "lng": order.pop("pickup_lng")}
    order["dropoff"] = {"lat": order.pop("dropoff_lat"), "lng": order.pop("dropoff_lng")}
    return order


def transition(store, order_id, target):
    if not isinstance(target, str):
        raise Problem(400, "INVALID_INPUT", "status must be a string")
    with store.transaction() as db:
        order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise Problem(404, "NOT_FOUND", "Order not found")
        if target not in ORDER_TRANSITIONS.get(order["status"], ()):
            raise Problem(409, "INVALID_TRANSITION", f"Cannot move from {order['status']} to {target}")
        if target == "ACCEPTED" and not order["paid"]:
            raise Problem(409, "PAYMENT_PENDING", "Payment has not succeeded")
        if target == "PICKED_UP" and not order["rider_id"]:
            raise Problem(409, "RIDER_PENDING", "A rider must accept the offer first")
        now = time.time()
        db.execute("UPDATE orders SET status=?,updated_at=? WHERE id=?", (target, now, order_id))
        if target == "READY":
            db.execute("UPDATE orders SET ready_at=? WHERE id=?", (now, order_id))
            db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?)", (order_id, now))
        if target == "CANCELLED":
            db.execute("UPDATE offers SET status='CANCELLED' WHERE order_id=? AND status='PENDING'", (order_id,))
            db.execute("DELETE FROM jobs WHERE order_id=?", (order_id,))
        store.event(db, order_id, "status")


def update_location(store, rider_id, body):
    lat, lng = point(body, "location")
    now = time.time()
    with store.transaction() as db:
        if not db.execute("SELECT 1 FROM riders WHERE id=?", (rider_id,)).fetchone():
            raise Problem(404, "NOT_FOUND", "Rider not found")
        db.execute("UPDATE riders SET lat=?,lng=?,seen_at=? WHERE id=?", (lat, lng, now, rider_id))
        db.execute("DELETE FROM offline_notifications WHERE rider_id=?", (rider_id,))
        orders = db.execute("SELECT id FROM orders WHERE rider_id=? AND status IN ('READY','PICKED_UP')", (rider_id,)).fetchall()
        for order in orders:
            store.event(db, order["id"], "location")


def demo_payment(store, order_id):
    """Local simulator helper. No external payment integration is provided."""
    with store.transaction() as db:
        cursor = db.execute("UPDATE orders SET paid=1 WHERE id=? AND status='PLACED'", (order_id,))
        if cursor.rowcount != 1:
            raise Problem(409, "INVALID_STATE", "Only placed demo orders can be marked paid")
