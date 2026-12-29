import time
import uuid

from app.config.settings import settings
from app.repositories import circuit_breaker_repository as repository


def _transition(previous, state, *, retry_at=0, error=None, probe_id=None, until=0):
    item = dict(
        state=state, version=previous.get("version", 0) + 1,
        updated_at=int(time.time()), next_retry_at=retry_at,
        last_error=error, probe_id=probe_id, probe_until=until,
    )
    repository.replace(previous, item)
    print(f"[PatchPicker] {previous.get('state', 'CLOSED')} -> {state} error={error}", flush=True)
    return item


def acquire():
    item = repository.read() or {}
    state = item.get("state", "CLOSED")
    if state == "CLOSED":
        return item, True
    now = int(time.time())
    if state == "OPEN" and now < item["next_retry_at"]:
        return item, False
    if state == "HALF_OPEN" and now < item["probe_until"]:
        return item, False
    if state not in ("OPEN", "HALF_OPEN"):
        raise ValueError("invalid state")
    probe = _transition(
        item, "HALF_OPEN", probe_id=uuid.uuid4().hex,
        until=now + max(15, settings.PATCHPICKER_PROBE_LEASE_SECONDS),
        error=item.get("last_error"),
    )
    return probe, True


def finish(item, error=None):
    probing = item.get("state") == "HALF_OPEN"
    if error in ("http_400", "http_422"):
        if probing:
            return _transition(item, "OPEN", error=error)["state"]
    elif error:
        retry = int(time.time()) + settings.PATCHPICKER_COOLDOWN_SECONDS
        return _transition(item, "OPEN", retry_at=retry, error=error)["state"]
    elif probing:
        return _transition(item, "CLOSED")["state"]
    return "CLOSED"
