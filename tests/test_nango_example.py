import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock

import pytest


def load_example():
    path = Path(__file__).resolve().parents[1] / "examples/nango-mcp-agent/src/main.py"
    spec = importlib.util.spec_from_file_location("github_connection_example", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("text", "repository"), [("hi", "nangohq/nango"), ("other/project", "other/project")])
def test_chat_input_still_requires_a_repository_tool_result(monkeypatch, text, repository):
    example = load_example()
    check = AsyncMock(return_value="actual-provider-result")
    monkeypatch.setattr(example, "check_repository", check)
    assert example.agent.invoke({"repository": text}) == "actual-provider-result"
    check.assert_awaited_once_with(repository)


def test_provider_errors_are_not_replaced_with_a_success(monkeypatch):
    example = load_example()
    monkeypatch.setattr(example, "check_repository", AsyncMock(side_effect=RuntimeError("provider rejected request")))
    with pytest.raises(RuntimeError, match="provider rejected request"):
        example.agent.invoke({"repository": "hi"})
