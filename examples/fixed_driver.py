"""Check the same made-up scheduler after it learns the default delay."""


def effect(payload):
    """Return whether the consumer would schedule a follow-up with the default delay."""
    delay = payload["window"].get("delay_seconds", 30)
    planned = {}
    if type(delay) is int and delay >= 0:
        planned["send_follow_up"] = delay
    return "send_follow_up" in planned
