from dataclasses import dataclass, asdict
from typing import Literal

from app.config.secrets import get_patchpicker_credentials
from app.config.settings import settings
from app.patchpicker import circuit_breaker, client


@dataclass
class RoutingDecision:
    route: Literal["PATCH", "FULL"] = "PATCH"
    status: str = "skipped"
    reason: str | None = None
    prediction: str | None = None
    model_name: str | None = None
    model_version: str | None = None
    latency_ms: int | None = None
    circuit_state: str | None = None

    def metadata(self):
        values = asdict(self)
        del values["route"]
        return values


def select_revision_route(revision_prompt: str, page_features: dict | None) -> RoutingDecision:
    if not settings.REVISION_PATCH_ENABLED:
        return RoutingDecision(route="FULL", reason="patch_disabled")
    if not settings.PATCHPICKER_ENABLED:
        return RoutingDecision(reason="disabled")
    if not page_features:
        return RoutingDecision(reason="missing_features")
    try:
        inputs = client.build_inputs(revision_prompt, page_features)
    except (ValueError, KeyError, TypeError):
        return RoutingDecision(reason="invalid_input")
    try:
        item, allowed = circuit_breaker.acquire()
    except Exception:
        return RoutingDecision(reason="circuit_unavailable")
    state = item.get("state", "CLOSED")
    if not allowed:
        return RoutingDecision(reason="circuit_blocked", circuit_state=state)

    decision = RoutingDecision(status="failed", circuit_state=state)
    try:
        credentials = get_patchpicker_credentials()
    except Exception:
        decision.reason = "credentials_error"
    else:
        try:
            result = client.predict(inputs, credentials)
            decision = RoutingDecision(result.route, "success", prediction=result.route,
                                       model_name=result.model_name, model_version=result.model_version,
                                       latency_ms=result.latency_ms, circuit_state=state)
        except client.InferenceError as exc:
            decision.reason = str(exc)
            decision.latency_ms = exc.latency_ms
        except Exception:
            decision.reason = "client_error"
    try:
        decision.circuit_state = circuit_breaker.finish(item, decision.reason)
    except Exception:
        print("[PatchPicker] circuit_write_failed", flush=True)
    return decision
