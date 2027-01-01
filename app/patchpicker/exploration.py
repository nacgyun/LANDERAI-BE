import hashlib

from app.patchpicker.router import RoutingDecision


POLICY_VERSION = "full-to-patch-shadow-v1"


def get_exploration_bucket(revision_id: str) -> int:
    digest = hashlib.sha256(
        revision_id.encode("utf-8")
    ).digest()

    return int.from_bytes(
        digest[:8],
        byteorder="big"
    ) % 100


def select_exploration(
    *,
    decision: RoutingDecision,
    revision_id: str,
    rate_percent: int
) -> dict:

    if not 0 <= rate_percent <= 100:
        raise ValueError(
            "Exploration rate must be between 0 and 100"
        )

    eligible = (
        decision.status == "success"
        and decision.prediction == "FULL"
        and decision.route == "FULL"
    )

    enabled = rate_percent > 0

    bucket = None
    selected = False

    if not eligible:
        reason = "not_eligible"

    elif not enabled:
        reason = "disabled"

    else:
        bucket = get_exploration_bucket(
            revision_id
        )

        selected = bucket < rate_percent

        reason = (
            "selected"
            if selected
            else "not_selected"
        )

    return {
        "policy_version": POLICY_VERSION,
        "enabled": enabled,
        "eligible": eligible,
        "selected": selected,
        "rate_percent": rate_percent,
        "bucket": bucket,
        "reason": reason
    }