import csv
from pathlib import Path
from types import SimpleNamespace

from charm.cli.commands.validate import _validate_auth_providers
from charm.contracts.uac import AuthConfig


def test_every_catalog_provider_is_accepted_by_offline_manifest_validation():
    path = Path(__file__).resolve().parents[1] / "docs/assets/nango-integrations.csv"
    with path.open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1696
    assert len({row["provider"] for row in rows}) == len(rows)
    auth = AuthConfig(mode="mcp", providers=[{"name": row["provider"], "tools": ["read"]} for row in rows])
    assert _validate_auth_providers(SimpleNamespace(auth=auth)) == []


def test_future_and_custom_integration_ids_are_not_an_offline_allowlist():
    auth = AuthConfig(mode="mcp", providers=[{"name": name, "tools": ["read"]} for name in ("future-api", "company-notion", "custom:legacy")])
    assert _validate_auth_providers(SimpleNamespace(auth=auth)) == []
    auth.providers[0].name = "../connections"
    assert _validate_auth_providers(SimpleNamespace(auth=auth))
