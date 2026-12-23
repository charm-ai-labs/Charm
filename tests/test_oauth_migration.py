import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import git
import pytest
import yaml

from charm.cli.git import get_repo_info
from charm.connectors import load_registry
from charm.contracts.uac import DEFAULT_OPENCLAW_MODEL, CharmConfig

EXAMPLE = Path(__file__).parents[1] / "examples/interactive-chat-agent"


@pytest.mark.parametrize("remote", [
    "https://fixture-token@github.com/example/project.git",
    "https://user:fixture-password@github.com/example/project.git",
    "git@github.com:example/project.git",
])
def test_cli_publishes_credential_free_repository_metadata(tmp_path, remote):
    repo = git.Repo.init(tmp_path)
    repo.index.commit("Initialize fixture")
    repo.create_remote("origin", remote)
    assert get_repo_info(tmp_path)["url"] == "https://github.com/example/project"


def test_migrated_chat_manifest_requires_only_basic_identity():
    config = CharmConfig.model_validate(yaml.safe_load((EXAMPLE / "charm.yaml").read_text()))
    assert config.auth is not None
    assert config.auth.providers[0].tools == ["get-userinfo"]
    registry = load_registry()
    tool = registry.tools["google__get-userinfo"]
    assert tool.read_only and tool.method == "GET"
    assert not any("gmail" in scope or "calendar" in scope for scope in tool.scopes)


def test_five_connection_examples_match_installed_read_only_tools():
    folder = EXAMPLE.parent / "self-hosted-connections"
    registry = load_registry()
    manifests = list(folder.glob("*.yaml"))
    assert len(manifests) == 5
    for path in manifests:
        config = CharmConfig.model_validate(yaml.safe_load(path.read_text()))
        assert config.auth is not None and len(config.auth.providers) == 1
        provider = config.auth.providers[0]
        assert provider.name == path.stem
        assert provider.connector_version == registry.connectors[provider.name].version
        assert len(provider.tools) == 1
        assert registry.tools[f"{provider.name}__{provider.tools[0]}"].read_only


def test_migrated_chat_preserves_history_and_managed_llm_configuration(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("migrated_chat", EXAMPLE / "src/main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "google_identity", AsyncMock(return_value="Fixture identity"))
    captured = {}

    class Message:
        def __init__(self, content):
            self.content = content

    class Model:
        def __init__(self, **kwargs):
            captured["options"] = kwargs

        def invoke(self, messages):
            captured["messages"] = [m.content for m in messages]
            return SimpleNamespace(content="fixture-reply")

    monkeypatch.setitem(sys.modules, "langchain_core.messages", SimpleNamespace(
        AIMessage=Message, HumanMessage=Message, SystemMessage=Message))
    monkeypatch.setitem(sys.modules, "langchain_openai", SimpleNamespace(ChatOpenAI=Model))
    result = module.invoke({"message": "next", "history": [
        {"role": "user", "content": "prior-question"},
        {"role": "assistant", "content": "prior-answer"}]})
    assert result == {"status": "success", "output": "fixture-reply"}
    assert captured["messages"][1:] == ["prior-question", "prior-answer", "next"]
    assert captured["options"] == {"model": DEFAULT_OPENCLAW_MODEL, "max_retries": 0}
    assert "Fixture identity" not in capsys.readouterr().out
    assert module.invoke({})["status"] == "error"


def test_profile_lookup_uses_only_the_declared_tool(monkeypatch):
    spec = importlib.util.spec_from_file_location("profile_chat", EXAMPLE / "src/main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import mcp
    import mcp.client.streamable_http as transport

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def initialize(self):
            pass

        async def call_tool(self, name, arguments):
            assert name == "google__get-userinfo"
            assert arguments == {"input": {}}
            return SimpleNamespace(isError=False, content=[SimpleNamespace(
                text=json.dumps({"email": "fixture@example.test", "name": "Fixture"}))])

    class Transport(Session):
        async def __aenter__(self):
            return None, None, None

    monkeypatch.setattr(transport, "streamable_http_client", lambda *_args, **_kwargs: Transport())
    monkeypatch.setattr(mcp, "ClientSession", lambda *_: Session())
    monkeypatch.setenv("CHARM_NANGO_MCP_URL", "https://broker.example.test/mcp")
    monkeypatch.setenv("CHARM_NANGO_SESSION_TOKEN", "fixture-scoped-session")
    assert "fixture@example.test" in asyncio.run(module.google_identity())
    monkeypatch.delenv("CHARM_NANGO_SESSION_TOKEN")
    with pytest.raises(RuntimeError, match="scoped Google session"):
        asyncio.run(module.google_identity())
