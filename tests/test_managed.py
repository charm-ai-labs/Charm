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
    assert "managed_model" not in RuntimeConfig.model_validate({"adapter": adapter}).model_dump(exclude_none=True)
    assert RuntimeConfig.model_validate({"adapter": adapter, "managed_model": "small"}).managed_model == "small"
    for case in ({"lifecycle": "daemon"}, {"adapter": {"type": "hermes"}}, {"managed_model": "bad model"},
                 {"adapter": {**adapter, "environment_variables": {"models": ["OPENAI_API_KEY"]}}}):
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
    monkeypatch.setattr(managed.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(submit), **kw))
    with pytest.raises(httpx.HTTPStatusError):
        managed.complete([{"role": "user", "content": "Example"}], operation=operation, max_tokens=10)
    assert len(calls) == 1 and calls[0].headers["Idempotency-Key"] == str(operation)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://pilot.invalid/v1/meter")
    with pytest.raises(ValueError):
        managed.complete([], operation=operation, max_tokens=10)
    assert len(calls) == 1
