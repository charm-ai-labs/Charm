from types import SimpleNamespace

from charm.cli.commands.validate import _validate_auth_providers
from charm.connectors import load_registry
from charm.contracts.uac import AuthConfig


def test_installed_self_hosted_connectors_pass_offline_manifest_validation():
    registry = load_registry()
    providers = [{"name": connector.id, "connector_version": connector.version,
                  "tools": [tool.name for tool in connector.tools]}
                 for connector in registry.connectors.values()]
    auth = AuthConfig(mode="mcp", providers=providers)
    assert _validate_auth_providers(SimpleNamespace(auth=auth)) == []


def test_future_and_custom_integration_ids_are_not_an_offline_allowlist():
    auth = AuthConfig(mode="mcp", providers=[{"name": name, "tools": ["read"]} for name in ("future-api", "company-notion", "custom:legacy")])
    assert _validate_auth_providers(SimpleNamespace(auth=auth)) == []
    auth.providers[0].name = "../connections"
    assert _validate_auth_providers(SimpleNamespace(auth=auth))
