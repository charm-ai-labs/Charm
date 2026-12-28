import json
from pathlib import Path

from charm.contracts.uac import CharmConfig


def test_release_editor_fields_match_sdk():
    src = Path(__file__).parents[1] / "src/charm/contracts"
    editor = json.loads((src / "uac.v0.4.2.schema.json").read_text())
    sdk = CharmConfig.model_json_schema()
    assert editor["properties"]["release_notes"] == sdk["properties"]["release_notes"]
    field = "$defs", "RuntimeCapabilities", "properties", "data_schema"
    for key in field:
        editor, sdk = editor[key], sdk[key]
    assert editor == sdk


def test_sdk_metadata_and_manifest_format_are_independent():
    import tomllib
    from importlib.metadata import version

    from charm import __version__
    from charm.cli.commands import validate
    from charm.contracts.uac import is_compatible

    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    candidate = project["project"]["version"]
    assert validate.CHARM_SDK_VERSION == __version__ == version("charmos")
    assert is_compatible("0.4.2", candidate)
    assert is_compatible("0.4", "0.6.1")
    assert not is_compatible("0.7.0", candidate)
    assert not is_compatible("0.4.bad", candidate)


def test_final_sdk_release_supersedes_candidate(tmp_path, monkeypatch, capsys):
    from unittest.mock import MagicMock

    import httpx

    from charm.cli import app as cli

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli, "__version__", "0.7.0rc1")
    client = MagicMock()
    response = client.return_value.__enter__.return_value.get.return_value
    response.status_code = 200
    response.json.return_value = {"info": {"version": "0.7.0"}}
    monkeypatch.setattr(httpx, "Client", client)
    cli.check_for_updates()
    assert "A new version" in capsys.readouterr().out
