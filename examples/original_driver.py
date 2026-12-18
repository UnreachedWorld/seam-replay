"""Check whether a made-up scheduler plans the follow-up with its original consumer."""


def effect(payload):
    """Return whether the consumer would schedule a follow-up offline."""
    delay = payload["window"].get("delay_seconds")
    planned = {}
    if type(delay) is int and delay >= 0:
        planned["send_follow_up"] = delay
    return "send_follow_up" in planned
