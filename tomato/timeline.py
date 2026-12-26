"""Build a delivery summary from persisted order events."""
import contextlib
import json

from .orders import Problem


def event_history(store, order_id, after=0, limit=100, through=None):
    """Read an ordered page up to a fixed snapshot cursor."""
    if not isinstance(after, int) or not 0 <= after <= 2**63 - 1 or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise Problem(400, "INVALID_INPUT", "after must be nonnegative and limit must be between 1 and 500")
    if through is not None and (not isinstance(through, int) or not 0 <= through <= 2**63 - 1):
        raise Problem(400, "INVALID_INPUT", "through must be a nonnegative event sequence")
    with contextlib.closing(store.connect()) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM orders WHERE id=?", (order_id,)).fetchone():
            raise Problem(404, "NOT_FOUND", "Order not found")
        latest = db.execute("SELECT coalesce(max(seq),0) FROM events WHERE order_id=?", (order_id,)).fetchone()[0]
        through = latest if through is None else min(through, latest)
        rows = db.execute("""SELECT seq,kind,payload,created_at FROM events
            WHERE order_id=? AND seq>? AND seq<=? ORDER BY seq LIMIT ?""",
                          (order_id, after, through, limit + 1)).fetchall()
        db.commit()
    has_more = len(rows) > limit
    events = [{"seq": row["seq"], "kind": row["kind"], "at": row["created_at"],
               "data": json.loads(row["payload"])} for row in rows[:limit]]
    return {"events": events, "next_after": events[-1]["seq"] if events else after,
            "has_more": has_more, "through": through}


def delivery_timeline(store, order_id):
    """Return milestones and measured durations from one consistent snapshot."""
    with contextlib.closing(store.connect()) as db:
        db.execute("BEGIN")
        order = db.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise Problem(404, "NOT_FOUND", "Order not found")
        rows = db.execute("""SELECT kind,payload,created_at FROM events
            WHERE order_id=? AND kind IN ('status','assigned') ORDER BY seq""", (order_id,)).fetchall()
        location_count = db.execute("SELECT count(*) FROM events WHERE order_id=? AND kind='location'",
                                    (order_id,)).fetchone()[0]
        db.commit()
    milestones, times = [], {}
    for row in rows:
        payload = json.loads(row["payload"])
        label = "RIDER_ASSIGNED" if row["kind"] == "assigned" else payload["status"]
        times.setdefault(label, row["created_at"])
        milestones.append({"milestone": label, "at": row["created_at"]})

    def elapsed(start, end):
        if start not in times or end not in times:
            return None
        return round(max(0, times[end] - times[start]), 2)

    return {"order_id": order_id, "status": order["status"], "milestones": milestones,
            "location_updates": location_count, "dispatch_seconds": elapsed("READY", "RIDER_ASSIGNED"),
            "delivery_seconds": elapsed("PICKED_UP", "DELIVERED"),
            "total_seconds": elapsed("PLACED", "DELIVERED") if order["status"] == "DELIVERED"
                             else elapsed("PLACED", "CANCELLED")}
