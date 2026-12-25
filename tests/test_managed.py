import json
import secrets
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from charm import managed
from charm.contracts.uac import CharmConfig, RuntimeConfig


def test_editor_and_manifest():
    schema = Path(__file__).parents[1] / "src/charm/contracts/uac.v0.4.2.schema.json"
    sdk = CharmConfig.model_json_schema()
    editor = json.loads(schema.read_text())
    for k in ("$defs", "RuntimeConfig", "properties", "managed_model"):
        sdk, editor = sdk[k], editor[k]
    assert sdk == editor
    adapter = {"type": "custom"}
    assert "managed_model" not in RuntimeConfig.model_validate({"adapter": adapter}).model_dump(
        exclude_none=True
    )
    assert (
        RuntimeConfig.model_validate({"adapter": adapter, "managed_model": "small"}).managed_model
        == "small"
    )
    for case in (
        {"lifecycle": "daemon", "custom_image": "custom"},
        {"adapter": {"type": "hermes"}},
        {"managed_model": "bad model"},
        {"adapter": {**adapter, "environment_variables": {"models": ["OPENAI_API_KEY"]}}},
    ):
        with pytest.raises(ValidationError):
            RuntimeConfig.model_validate({"adapter": adapter, "managed_model": "small", **case})


def test_no_automatic_retry_or_redirect(monkeypatch):
    import httpx

    calls = []
    operation = uuid4()

    def submit(request):
        calls.append(request)
        return httpx.Response(307, headers={"Location": "https://other.invalid"})

    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_urlsafe(40))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://pilot.invalid/v1/meter")
    monkeypatch.setenv("CHARM_LLM_MODEL", "small")
    real = httpx.Client
    monkeypatch.setattr(
        managed.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(submit), **kw)
    )
    with pytest.raises(httpx.HTTPStatusError):
        managed.complete(
            [{"role": "user", "content": "Example"}], operation=operation, max_tokens=10
        )
    assert len(calls) == 1 and calls[0].headers["Idempotency-Key"] == str(operation)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://pilot.invalid/v1/meter")
    with pytest.raises(ValueError):
        managed.complete([], operation=operation, max_tokens=10)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "tail", ["", "data: [DONE]\n\n", 'data: {"error":{"message":"failed"}}\n\n']
)
def test_stream_completion_and_options(monkeypatch, tail):
    import httpx

    calls = []

    def submit(request):
        calls.append(request)
        event = {"choices": [{"delta": {"content": "Test"}, "finish_reason": "stop"}]}
        usage = {
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
        }
        return httpx.Response(
            200, text="".join("data: " + json.dumps(x) + "\n\n" for x in [event, usage]) + tail
        )

    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_urlsafe(40))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://pilot.invalid/v1/meter")
    monkeypatch.setenv("CHARM_LLM_MODEL", "small")
    real = httpx.Client
    monkeypatch.setattr(
        managed.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(submit), **kw)
    )
    tools = [
        {"type": "function", "function": {"name": "local_time", "parameters": {"type": "object"}}}
    ]
    events = managed.stream(
        [{"role": "user", "content": "Time?"}],
        operation=uuid4(),
        max_tokens=120,
        tools=tools,
        reasoning_effort="low",
    )
    if "[DONE]" in tail:
        assert list(events)[-1]["usage"]["total_tokens"] == 15
    else:
        with pytest.raises(ValueError, match="Incomplete"):
            list(events)
    assert len(calls) == 1
    data = json.loads(calls[0].content)
    assert data["stream"] and data["max_completion_tokens"] == 120 and "max_tokens" not in data
    assert data["tools"] == tools and data["reasoning_effort"] == "low"


def test_managed_conversation_jobs():
    for engine in ("hermes", "openclaw", "custom"):
        spec = {
            "adapter": {"type": engine},
            "managed_model": "small",
            "lifecycle": "daemon",
            "config": {"model": "small"},
        }
        assert RuntimeConfig.model_validate(spec).managed_model == "small"
        for patch in [
            {"custom_image": "user"},
            {"adapter": {"type": engine, "environment_variables": {"tools": ["SERPER_API_KEY"]}}},
            {"adapter": {"type": "unknown"}},
        ]:
            with pytest.raises(ValidationError):
                RuntimeConfig.model_validate({**spec, **patch})
        if engine != "custom":
            for patch in [
                {"lifecycle": "serverless"}, {"managed_model": "vendor/small"},
                {"managed_model": "gpt-6.1-terra", "config": {"model": "gpt-6.1-terra"}},
            ]:
                with pytest.raises(ValidationError):
                    RuntimeConfig.model_validate({**spec, **patch})
        if engine == "openclaw":
            with pytest.raises(ValidationError):
                RuntimeConfig.model_validate({**spec, "config": {"model": "other"}})
