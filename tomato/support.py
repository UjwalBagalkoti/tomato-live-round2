"""Grounded support responses using read-only order tools."""
import contextlib
import re
import time

from .orders import Problem
from .domain import CANCELLABLE_STATUSES


def stage_reason(order, tracking):
    """Describe the current recorded stage without assuming a cause of delay."""
    status = order["status"]
    location = tracking["location"]
    if status in ("READY", "PICKED_UP") and order["rider_id"] and location and not location["online"]:
        return "RIDER_LOCATION_STALE"
    if status == "PLACED":
        return "AWAITING_RESTAURANT" if order["paid"] else "AWAITING_PAYMENT"
    return {"ACCEPTED": "PREPARING", "READY": "AWAITING_PICKUP" if order["rider_id"] else "AWAITING_RIDER",
            "PICKED_UP": "IN_TRANSIT", "DELIVERED": "COMPLETED", "CANCELLED": "CANCELLED"}.get(status, "UNKNOWN")


def question_intent(question):
    """Recognize the limited set of questions supported by recorded data."""
    patterns = (
        ("refund", r"\b(refund\w*|reimburse\w*)\b"),
        ("delay", r"\b(late|delay\w*|behind schedule|stuck|taking too long)\b"),
        ("payment", r"\b(pay|paid|payment|charged)\b"),
        ("cancel", r"\b(cancel\w*|cancellation)\b"),
        ("eta", r"\b(eta|how long|when|arriv\w*|time)\b"),
        ("location", r"\b(where|location|track\w*|rider|on the way)\b"),
        ("status", r"\b(status|progress|stage|update|how is my order)\b"),
    )
    for intent, pattern in patterns:
        if re.search(pattern, question, re.I):
            return intent
    return "unknown"


def question_intents(question):
    """Handle explicit compound questions while preserving their order."""
    parts = re.split(r"\s+(?:and|also|plus)\s+|[;?]+", question, flags=re.I)
    intents = []
    for part in parts:
        if not part.strip():
            continue
        intent = question_intent(part)
        if intent not in intents:
            intents.append(intent)
    return intents or ["unknown"]


def status_description(order):
    """Translate the current state into a customer-facing explanation."""
    return {
        "PLACED": "The restaurant has not accepted it yet." if order["paid"] else "Payment is still pending.",
        "ACCEPTED": "The restaurant is preparing it.",
        "READY": ("A rider is assigned and pickup is pending." if order["rider_id"]
                  else "It is ready and waiting for a rider."),
        "PICKED_UP": "The rider has picked it up.",
        "DELIVERED": "Delivery is complete.",
        "CANCELLED": "The order was cancelled.",
    }.get(order["status"], "The current stage is unavailable.")


def ask(store, order_id, question):
    if not isinstance(question, str) or not question.strip() or len(question) > 1000:
        raise Problem(400, "INVALID_INPUT", "question must contain 1 to 1000 characters")
    # Both tools read the same database snapshot, even during a state change.
    with contextlib.closing(store.connect()) as db:
        db.execute("BEGIN")

        def get_order():
            row = db.execute("SELECT status,paid,rider_id,ready_at FROM orders WHERE id=?", (order_id,)).fetchone()
            if row is None:
                raise Problem(404, "NOT_FOUND", "Order not found")
            return dict(row)

        tools = {"get_order": get_order, "get_tracking": lambda: store.tracking(db, order_id)}
        order = tools["get_order"]()
        tracking = tools["get_tracking"]()
        db.commit()

    intents = question_intents(question)
    answers, reason, eta_added = [], None, False
    for intent in intents:
        include_eta = not eta_added and intent in ("delay", "eta", "location", "status")
        answer, stage = answer_for(intent, order, tracking, include_eta=include_eta)
        eta_added = eta_added or (include_eta and tracking["eta_minutes"] is not None)
        answers.append(answer)
        reason = stage or reason
    return {"answer": " ".join(answers), "status": order["status"],
            "intent": intents[0] if len(intents) == 1 else "multiple", "intents": intents,
            "delay_reason": reason, "tools_used": list(tools)}


def answer_for(intent, order, tracking, *, include_eta=True):
    """Answer one recognized intent from the shared snapshot."""
    status = order["status"]
    reason = stage_reason(order, tracking) if intent == "delay" else None
    if intent == "delay":
        answer = f"The order is {status}. The recorded stage is {reason.replace('_', ' ').lower()}."
        if order["ready_at"] and status == "READY":
            minutes = max(0, int((time.time() - order["ready_at"]) // 60))
            answer += f" It has been ready for {minutes} minutes."
        answer += " The available records do not establish any further cause."
    elif intent == "payment":
        answer = "The order is recorded as paid." if order["paid"] else "The order is not recorded as paid."
    elif intent == "refund":
        answer = "These order records do not include refund information, so I cannot confirm a refund."
    elif intent == "cancel":
        if status in CANCELLABLE_STATUSES:
            answer = f"The order is {status} and is eligible for cancellation."
        else:
            answer = f"The order is {status} and cannot be cancelled at this stage."
    elif intent == "location":
        if status in ("READY", "PICKED_UP") and tracking["location"]:
            answer = (status_description(order) + " The rider has a recent location update." if tracking["location"]["online"]
                      else "The rider's location update is stale.")
        else:
            answer = status_description(order) + " No active rider location is available."
    elif intent in ("eta", "status"):
        answer = status_description(order)
        if intent == "eta" and tracking["eta_minutes"] is None:
            answer += " A travel estimate is not currently available."
    else:
        answer = "I can answer questions about order status, tracking, estimated travel time, payment or cancellation."
    if include_eta and intent in ("delay", "eta", "location", "status") and tracking["eta_minutes"] is not None:
        answer += f" Estimated travel time to the customer is {tracking['eta_minutes']} minutes."
    return answer, reason
