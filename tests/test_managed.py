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
                {"lifecycle": "serverless"},
                {"managed_model": "vendor/small"},
            ]:
                with pytest.raises(ValidationError):
                    RuntimeConfig.model_validate({**spec, **patch})
        terra = {**spec, "managed_model": "gpt-6.1-terra", "config": {"model": "gpt-6.1-terra"}}
        if engine == "hermes":
            with pytest.raises(ValidationError):
                RuntimeConfig.model_validate(terra)
        if engine == "openclaw":
            assert RuntimeConfig.model_validate(terra).managed_model == "gpt-6.1-terra"
            with pytest.raises(ValidationError):
                RuntimeConfig.model_validate({**spec, "config": {"model": "other"}})


def test_custom_daemon_session_is_forwarded_unchanged(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://pilot.invalid/v1/meter")
    monkeypatch.setenv("CHARM_LLM_MODEL", "small")
    operation = uuid4()
    suffix = secrets.token_urlsafe(40)
    for prefix in ("", "sdkjob."):
        monkeypatch.setenv("OPENAI_API_KEY", prefix + suffix)
        _, headers, _ = managed._request([], operation, 1, None, None)
        assert headers["Authorization"] == "Bearer " + prefix + suffix
        assert headers["Idempotency-Key"] == str(operation)
    for invalid in ("job." + suffix, "sdkjob." + suffix[:-1], "sdkjob.sdkjob." + suffix):
        monkeypatch.setenv("OPENAI_API_KEY", invalid)
        with pytest.raises(ValueError):
            managed._request([], operation, 1, None, None)


def test_trial_tools_share_the_session_but_never_retry(monkeypatch):
    import httpx

    real = httpx.Client
    calls = []
    operation = uuid4()

    def submit(request):
        calls.append(request)
        data = json.loads(request.content)
        assert str(request.url) == "https://pilot.invalid/v1/meter/tools"
        assert set(data) == {"input", "model", "tool"}
        assert request.headers["Idempotency-Key"] == str(operation)
        if len(calls) > 2:
            return httpx.Response(307, headers={"Location": "https://other.invalid"})
        return httpx.Response(200, json={"result": [] if data["tool"] == "search" else "page"})

    monkeypatch.setenv("OPENAI_API_KEY", "sdkjob." + secrets.token_urlsafe(40))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://pilot.invalid/v1/meter")
    monkeypatch.setenv("CHARM_LLM_MODEL", "small")
    monkeypatch.setattr(
        managed.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(submit), **kw)
    )
    assert managed.search("weather", operation=operation) == []
    operation = uuid4()
    assert managed.read_page("https://example.org/", operation=operation) == "page"
    operation = uuid4()
    with pytest.raises(httpx.HTTPStatusError):
        managed.search("weather", operation=operation)
    assert len(calls) == 3


@pytest.mark.parametrize("stream", [False, True])
def test_responses_and_supplier_trials(monkeypatch, stream):
    import httpx

    requests = []
    real = httpx.Client

    def submit(request):
        requests.append(request)
        body = json.loads(request.content)
        assert request.headers["Idempotency-Key"] and "sdkjob." in request.headers["Authorization"]
        if request.url.path.endswith("/tools"):
            results = {
                "brave_search": [],
                "serper_search": [],
                "render": "<p>public</p>",
                "sentiment": {"sentiment": "neutral", "emotion": "calm", "score": 0.1},
            }
            return httpx.Response(200, json={"result": results[body["tool"]]})
        assert body["store"] is False and body["input"] == "hey" and body["max_output_tokens"] == 20
        assert request.url.path == "/v1/meter/responses"
        item = {
            "model": "small",
            "id": "resp_1",
            "status": "completed",
            "usage": {"input_tokens": 5},
        }
        if not stream:
            return httpx.Response(200, json=item)
        events = ["response.created", "response.completed"]
        if len(requests) > 1:
            events.pop()
        return httpx.Response(
            200,
            text="".join(
                "event: "
                + kind
                + "\ndata: "
                + json.dumps({"sequence_number": i, "type": kind, "response": item})
                + "\n\n"
                for i, kind in enumerate(events)
            ),
        )

    monkeypatch.setenv("OPENAI_API_KEY", "sdkjob." + secrets.token_urlsafe(40))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://pilot.invalid/v1/meter")
    monkeypatch.setenv("CHARM_LLM_MODEL", "small")
    monkeypatch.setattr(
        managed.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(submit), **kw)
    )
    if stream:
        assert (
            list(managed.stream_response("hey", operation=uuid4(), max_tokens=20))[-1]["type"]
            == "response.completed"
        )
        with pytest.raises(ValueError, match="Incomplete"):
            list(managed.stream_response("hey", operation=uuid4(), max_tokens=20))
    else:
        assert managed.respond("hey", operation=uuid4(), max_tokens=20)["id"] == "resp_1"
    for vendor in ("brave", "serper"):
        assert managed.search("demo", provider=vendor, operation=uuid4()) == []
    with pytest.raises(ValueError):
        managed.search("demo", provider="unknown", operation=uuid4())
    assert managed.render_page("https://example.org/", operation=uuid4()) == "<p>public</p>"
    assert managed.sentiment("hello", operation=uuid4())["emotion"] == "calm"


@pytest.mark.parametrize("model", ["gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra"])
def test_managed_responses_protocol(model):
    from charm.contracts.openclaw_model import configure_openclaw_model

    config = {}
    spec = {"managed_model": model, "config": {"model": model}, "lifecycle": "daemon"}
    RuntimeConfig.model_validate(dict(spec, adapter={"type": "openclaw"}))
    with pytest.raises(ValidationError):
        RuntimeConfig.model_validate(dict(spec, adapter={"type": "hermes"}))
    for provider in ("openai", "litellm"):
        configure_openclaw_model(config, model, "https://example.invalid", "job." + secrets.token_urlsafe(40), provider)
        route = config["models"]["providers"][provider]
        assert route["api"] == "openai-responses" and route["models"][0]["id"] == model
        configure_openclaw_model(config, model, "https://example.invalid", secrets.token_urlsafe(40), provider)
        expected = "openai-responses" if model == "gpt-6.1-terra" else "openai-completions"
        assert config["models"]["providers"][provider]["api"] == expected
