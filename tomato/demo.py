"""Repeatable local deliveries that can resume after a server restart."""
import logging
import threading
import time
import uuid

from .dispatch import accept_offer
from .orders import Problem, create_order, demo_payment, transition, update_location

PICKUP = {"lat": 12.9700, "lng": 77.5900}
DROPOFF = {"lat": 12.9810, "lng": 77.6050}
TERMINAL = {"DELIVERED", "CANCELLED"}


def drive_demo(store, order_id, stopping, pace):
    """Continue from persisted state. Only used for explicitly created demo orders."""
    try:
        deadline = time.monotonic() + 45
        while not stopping.is_set():
            state = store.snapshot(order_id)
            if state["status"] in TERMINAL:
                return
            if state["rider_id"]:
                break
            offers = store.read("""SELECT id,rider_id FROM offers WHERE order_id=?
                AND status='PENDING' AND expires_at>?""", (order_id, time.time()))
            if offers:
                try:
                    accept_offer(store, offers[0]["rider_id"], offers[0]["id"])
                except Problem:
                    stopping.wait(0.2)
                continue
            if time.monotonic() >= deadline:
                transition(store, order_id, "CANCELLED")
                return
            stopping.wait(0.2)
        else:
            return

        rider_id = state["rider_id"]
        if state["status"] == "READY":
            if stopping.wait(6 * pace):
                return
            update_location(store, rider_id, PICKUP)
            transition(store, order_id, "PICKED_UP")
        location = store.snapshot(order_id)["location"]
        for step in range(1, 4):
            if stopping.wait(5 * pace):
                return
            fraction = step / 3
            update_location(store, rider_id, {
                "lat": location["lat"] + (DROPOFF["lat"] - location["lat"]) * fraction,
                "lng": location["lng"] + (DROPOFF["lng"] - location["lng"]) * fraction})
        transition(store, order_id, "DELIVERED")
    except Problem:
        if store.snapshot(order_id)["status"] != "CANCELLED":
            logging.exception("Local delivery demo could not advance")
    except Exception:
        logging.exception("Local delivery demo stopped")


def launch_demo(store, order_id, stopping, pace=1.0):
    thread = threading.Thread(target=drive_demo, args=(store, order_id, stopping, pace),
                              name="local-delivery-demo", daemon=True)
    thread.start()
    return thread


def resume_pending_demos(store, stopping):
    """Resume only orders recorded as local demonstrations."""
    rows = store.read("""SELECT d.order_id,o.rider_id FROM demo_runs d JOIN orders o ON o.id=d.order_id
        WHERE o.status IN ('READY','PICKED_UP')""")
    if any(not row["rider_id"] for row in rows):
        seed_riders(store)
    return [launch_demo(store, row["order_id"], stopping) for row in rows]


def seed_riders(store):
    with store.transaction() as db:
        for offset in (0.001, 0.003, 0.005):
            db.execute("INSERT INTO riders VALUES(?,?,?,?,?)",
                       (str(uuid.uuid4()), 1, PICKUP["lat"] + offset, PICKUP["lng"], time.time()))


def start_demo(store, stopping, *, pace=1.0):
    """Create a local delivery. Tests may shorten movement intervals."""
    seed_riders(store)
    body = {"customer_id": "demo-customer", "restaurant_id": "demo-restaurant", "total": 250,
            "pickup": PICKUP, "dropoff": DROPOFF}
    order_id, _ = create_order(store, str(uuid.uuid4()), body)
    demo_payment(store, order_id)
    transition(store, order_id, "ACCEPTED")
    transition(store, order_id, "READY")
    with store.transaction() as db:
        db.execute("INSERT INTO demo_runs VALUES(?,?)", (order_id, time.time()))
    return order_id, launch_demo(store, order_id, stopping, pace)
