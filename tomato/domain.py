"""Shared rules for the local delivery lifecycle."""

ORDER_TRANSITIONS = {
    "PLACED": frozenset({"ACCEPTED", "CANCELLED"}),
    "ACCEPTED": frozenset({"READY", "CANCELLED"}),
    "READY": frozenset({"PICKED_UP", "CANCELLED"}),
    "PICKED_UP": frozenset({"DELIVERED"}),
}
TERMINAL_STATUSES = frozenset({"DELIVERED", "CANCELLED"})
CANCELLABLE_STATUSES = frozenset({"PLACED", "ACCEPTED", "READY"})
RIDER_OFFLINE_SECONDS = 60
ASSUMED_SPEED_KMH = 20
