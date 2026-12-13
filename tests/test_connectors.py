import copy
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from charm.cli.commands.connector import app
from charm.connectors import load_connector, load_registry
from charm.connectors.registry import parse_connector
from charm.contracts.uac import AuthConfig

EXAMPLE = Path(__file__).parents[1] / "examples/connectors/linear/connector.json"


def test_five_packages_preserve_the_reviewed_catalog():
    registry = load_registry()
    assert set(registry.connectors) == {"google", "slack", "github", "notion", "discord"}
    assert len(registry.tools) == 25
    assert all(connector.logo().startswith(b"\x89PNG") for connector in registry.connectors.values())
    discord = registry.connectors["discord"]
    account = [registry.tools["discord__get-user"]]
    assert discord.consent(account) == (["identify"], {})
    bot = [registry.tools["discord__send-message"]]
    assert discord.consent(bot) == (["bot", "guilds", "identify"], {"permissions": "68608"})


def test_sixth_package_installs_without_code_changes_and_refuses_overwrites(tmp_path):
    runner = CliRunner()
    assert runner.invoke(app, ["validate", str(EXAMPLE)]).exit_code == 0
    target = tmp_path / "installed"
    assert runner.invoke(app, ["install", str(EXAMPLE), "--directory", str(target)]).exit_code == 0
    registry = load_registry(target)
    assert len(registry.connectors) == 6
    assert "linear__get-viewer" in registry.tools
    assert registry.tools["linear__get-viewer"].body_defaults == {"query": "query CharmViewer { viewer { id name } }"}
    assert runner.invoke(app, ["install", str(EXAMPLE), "--directory", str(target)]).exit_code != 0
    assert registry.connectors["linear"].digest == load_connector(EXAMPLE).digest


@pytest.mark.parametrize("change", [
    lambda p: p.update(client_secret="must-never-be-accepted"),
    lambda p: p.update(headers={"Authorization": "Bearer forbidden"}),
    lambda p: p.update(origins=["https://127.0.0.1"]),
    lambda p: p.update(origins=["http://api.linear.app"]),
    lambda p: p["tools"][0].update(url="https://internal.local/private"),
    lambda p: p["tools"][0].update(url="https://other.example.com/steal"),
    lambda p: p["tools"][0].update(bot=True),
    lambda p: p["tools"][0].update(properties={"x": {"$ref": "https://attacker.example/schema"}}),
    lambda p: p["oauth"].update(authorization_params={"redirect_uri": "https://attacker.example"}),
    lambda p: p["tools"].append(copy.deepcopy(p["tools"][0])),
    lambda p: p["tools"][0].update(properties={"query": {"type": "string"}}),
    lambda p: p["tools"][0].update(properties={"text": {"type": "string", "maxLength": 1000, "pattern": "^(a+)+$"}}),
    lambda p: p["tools"][0].update(properties={"text": {"type": "string"}}),
])
def test_invalid_or_credential_bearing_packages_fail_closed(change):
    package = json.loads(EXAMPLE.read_text())
    change(package)
    with pytest.raises(ValueError):
        parse_connector(json.dumps(package).encode())


def test_policy_digest_covers_version_scopes_headers_and_request_semantics():
    original = json.loads(EXAMPLE.read_text())
    digest = parse_connector(json.dumps(original).encode()).digest
    for change in (lambda p: p.update(version="1.0.1"),
                   lambda p: p.update(headers={"X-Api-Version": "2026-12"}),
                   lambda p: p["tools"][0].update(scopes=["write"]),
                   lambda p: p["tools"][0].update(body_defaults={"query": "query { viewer { id } }"})):
        package = copy.deepcopy(original)
        change(package)
        assert parse_connector(json.dumps(package).encode()).digest != digest


def test_symlinks_duplicate_keys_and_conflicting_ids_are_rejected(tmp_path):
    link = tmp_path / "linear.json"
    link.symlink_to(EXAMPLE)
    with pytest.raises(ValueError):
        load_registry(tmp_path)
    with pytest.raises(ValueError, match="Duplicate"):
        parse_connector(b'{"id":"one","id":"two"}')
    link.unlink()
    registry = load_registry()
    (tmp_path / "github.json").write_text(json.dumps(registry.connectors["github"].definition))
    with pytest.raises(ValueError, match="conflicts"):
        load_registry(tmp_path)


def test_manifest_preserves_exact_connector_version():
    auth = AuthConfig.model_validate({"mode": "mcp", "providers": [{"name": "linear", "connector_version": "1.0.0", "tools": ["get-viewer"]}]})
    assert auth.model_dump()["providers"][0]["connector_version"] == "1.0.0"
    schema = json.loads((Path(__file__).parents[1] / "src/charm/contracts/uac.v0.4.2.schema.json").read_text())
    assert "connector_version" in schema["$defs"]["AuthProvider"]["properties"]
    assert schema["$defs"]["AuthConfig"]["properties"]["mode"]["const"] == "mcp"


def test_main_cli_connector_validation_does_not_check_network_updates(monkeypatch):
    from charm.cli import app as cli
    def forbidden():
        raise AssertionError("Offline Connector command tried to check PyPI.")
    monkeypatch.setattr(cli, "check_for_updates", forbidden)
    assert CliRunner().invoke(cli.app, ["connector", "validate", str(EXAMPLE)]).exit_code == 0
