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
