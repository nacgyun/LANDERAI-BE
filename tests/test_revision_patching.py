import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.revision_patching.hybrid import revise_landing_page_hybrid
from app.revision_patching.engine import PatchError
from app.schemas.landing_page import LandingPageGenerationResponse

import pytest

from app.revision_patching.hybrid import (
    revise_landing_page_hybrid,
    execute_patch_only
)


def _response(payload: dict, *, prompt_tokens: int = 100, completion_tokens: int = 20):
    return SimpleNamespace(
        id="resp_test",
        model="test-model",
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        ),
        choices=[SimpleNamespace(
            finish_reason="stop",
            message=SimpleNamespace(content=json.dumps(payload), refusal=None),
        )],
    )


class _Completions:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return next(self.responses)


def _client(*responses):
    completions = _Completions(responses)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def _text_plan(selector="#title", expected_text="Old", value="New"):
    return {
        "version": "1",
        "patches": [{
            "op": "set_text",
            "selector": selector,
            "expected_count": 1,
            "expected_text": expected_text,
            "value": value,
        }],
    }


def test_patch_success_returns_patch_route_and_usage():
    client, completions = _client(_response(_text_plan()))

    result, input_tokens, output_tokens = revise_landing_page_hybrid(
        source_html="<html><head><title>Shop</title></head><body><h1 id='title'>Old</h1></body></html>",
        revision_prompt="Change Old to New",
        client=client,
        applier=lambda source, plan, chromium_path=None: {"html": source.replace("Old", "New")},
    )

    assert result.metadata["final_route"] == "PATCH"
    assert result.metadata["patch_attempts"] == 1
    assert result.title == "Shop"
    assert "New" in result.html
    assert (input_tokens, output_tokens) == (100, 20)
    assert len(completions.calls) == 1


def test_selector_failure_retries_once_with_feedback():
    client, completions = _client(_response(_text_plan("#missing")), _response(_text_plan()))
    calls = 0

    def applier(source, plan, chromium_path=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise PatchError("target_count_mismatch", "#missing found=0 expected=1")
        return {"html": source.replace("Old", "New")}

    result, input_tokens, output_tokens = revise_landing_page_hybrid(
        source_html="<html><title>Shop</title><h1 id='title'>Old</h1></html>",
        revision_prompt="Change Old to New",
        client=client,
        applier=applier,
    )

    assert result.metadata["final_route"] == "PATCH"
    assert result.metadata["patch_attempts"] == 2
    assert (input_tokens, output_tokens) == (200, 40)
    assert len(completions.calls[1]["messages"]) == 4
    assert "target_count_mismatch" in completions.calls[1]["messages"][-1]["content"]


def test_thirty_patches_go_directly_to_full_fallback():
    large_plan = {"version": "1", "patches": [_text_plan()["patches"][0]] * 30}
    client, completions = _client(_response(large_plan))
    full = LandingPageGenerationResponse(
        title="Full",
        html=("<html><head><style>body{color:black}</style></head><body>full"
              "<script>document.body.dataset.ready='1'</script></body></html>"),
    )

    result, input_tokens, output_tokens = revise_landing_page_hybrid(
        source_html="<html><title>Old</title><h1 id='title'>Old</h1></html>",
        revision_prompt="Redesign everything",
        client=client,
        applier=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not apply")),
        full_generator=lambda _source, _request: (full, 300, 400),
    )

    assert result.metadata["final_route"] == "FULL"
    assert result.metadata["fallback_reason"] == "patch_count_threshold"
    assert result.metadata["patch_attempts"] == 1
    assert result.metadata["full_attempts"] == 1
    assert (input_tokens, output_tokens) == (400, 420)
    assert len(completions.calls) == 1


def test_lambda_browser_crash_goes_directly_to_full_fallback(monkeypatch):
    from playwright.sync_api import Error

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "revision-worker-test")
    playwright = MagicMock()
    chromium = playwright.__enter__.return_value.chromium
    browser = chromium.launch.return_value
    browser.new_context.return_value.new_page.side_effect = Error("Target crashed")
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: playwright)

    client, completions = _client(_response(_text_plan()))
    source_html = "<html><head><title>Shop</title></head><body><h1 id='title'>Old</h1></body></html>"
    full = LandingPageGenerationResponse(
        title="Full",
        html=("<html><head><style>body{color:black}</style></head><body>New"
              "<script>document.body.dataset.ready='1'</script></body></html>"),
    )
    result, input_tokens, output_tokens = revise_landing_page_hybrid(
        source_html=source_html,
        revision_prompt="Change Old to New",
        client=client,
        full_generator=lambda _source, _request: (full, 300, 400),
    )

    assert result.metadata["final_route"] == "FULL"
    assert result.metadata["fallback_reason"] == "browser_execution_failed"
    assert result.metadata["patch_attempts"] == 1
    assert result.metadata["full_attempts"] == 1
    assert (input_tokens, output_tokens) == (400, 420)
    assert len(completions.calls) == 1
    assert "--single-process" in chromium.launch.call_args.kwargs["args"]
    browser.close.assert_called_once()
def test_selected_full_skips_planning():
    client = MagicMock()
    full = MagicMock(return_value=(SimpleNamespace(title="New", html="new"), 3, 4))
    result, tokens_in, tokens_out = revise_landing_page_hybrid(
        source_html="source", revision_prompt="change", client=client,
        initial_route="FULL", full_generator=full,
    )
    client.chat.completions.create.assert_not_called()
    full.assert_called_once_with("source", "change")
    assert (tokens_in, tokens_out) == (3, 4)
    assert result.metadata == {
        "initial_route": "FULL", "final_route": "FULL", "fallback_used": False,
        "fallback_reason": None, "patch_attempts": 0, "full_attempts": 1,
    }

def test_patch_only_success():

    client, completions = _client(
        _response(_text_plan())
    )

    result, input_tokens, output_tokens = (
        execute_patch_only(
            source_html="<html><title>Shop</title>Old</html>",
            revision_prompt="Change Old to New",
            client=client,
            applier=lambda source, plan, chromium_path=None: {
                "html": source.replace("Old", "New")
            }
        )
    )

    assert result.patch_success is True
    assert result.failure_reason is None
    assert result.metadata["patch_attempts"] == 1
    assert "New" in result.html

    assert (input_tokens, output_tokens) == (100, 20)
    assert len(completions.calls) == 1


def test_patch_only_does_not_execute_full(monkeypatch):

    client, completions = _client(
        _response(_text_plan())
    )

    full_mock = MagicMock(
        side_effect=AssertionError(
            "FULL must not be executed"
        )
    )

    monkeypatch.setattr(
        "app.revision_patching.hybrid._full_fallback",
        full_mock
    )

    monkeypatch.setattr(
        "app.revision_patching.hybrid.revise_landing_page",
        full_mock
    )

    def applier(source, plan, chromium_path=None):
        raise PatchError(
            "unsupported_attribute",
            "Unsupported attribute"
        )

    result, input_tokens, output_tokens = (
        execute_patch_only(
            source_html="<html>Old</html>",
            revision_prompt="Change attribute",
            client=client,
            applier=applier
        )
    )

    assert result.patch_success is False
    assert result.html is None
    assert result.failure_reason == "unsupported_attribute"
    assert result.metadata["patch_attempts"] == 1

    assert (input_tokens, output_tokens) == (100, 20)
    assert len(completions.calls) == 1

    full_mock.assert_not_called()

def test_patch_only_retry_exhausted():

    client, completions = _client(
        _response(_text_plan()),
        _response(_text_plan())
    )

    def applier(source, plan, chromium_path=None):
        raise PatchError(
            "target_count_mismatch",
            "Target not found"
        )

    result, input_tokens, output_tokens = (
        execute_patch_only(
            source_html="<html>Old</html>",
            revision_prompt="Change text",
            client=client,
            applier=applier
        )
    )

    assert result.patch_success is False
    assert result.html is None
    assert result.failure_reason == "target_count_mismatch"
    assert result.metadata["patch_attempts"] == 2

    assert (input_tokens, output_tokens) == (200, 40)
    assert len(completions.calls) == 2


def test_patch_only_api_error():

    client = MagicMock()

    client.chat.completions.create.side_effect = (
        RuntimeError("API unavailable")
    )

    with pytest.raises(
        RuntimeError,
        match="API unavailable"
    ):
        execute_patch_only(
            source_html="<html>Old</html>",
            revision_prompt="Change text",
            client=client
        )