from unittest.mock import Mock

import pytest
import typer
import yaml

from charm.cli.commands import push


@pytest.mark.parametrize(
    ("flag", "expected"),
    [(None, "Fixes search.\n改善搜尋。"), ("  CLI notes ", "CLI notes"), ("", "")],
)
def test_push_notes_are_separate_from_runtime(tmp_path, monkeypatch, flag, expected):
    manifest = {
        "version": "0.4.3",
        "id": "01d939af-cc48-4635-ab3d-aad036084ce7",
        "persona": {"name": "Example", "version": "1.0.0", "description": "Test"},
        "runtime": {"adapter": {"type": "custom"}},
        "interface": {"input": {}, "output": {}},
        "release_notes": "Fixes search.\n改善搜尋。\n",
    }
    path = tmp_path / "charm.yaml"
    path.write_text(yaml.safe_dump(manifest))
    monkeypatch.setattr(push, "get_token", lambda: "fixture")
    monkeypatch.setattr(push, "load_config", lambda: {})
    monkeypatch.setattr(push, "get_repo_info", lambda _: {"url": "", "branch": "", "commit": ""})
    init = Mock(status_code=200)
    init.json.return_value = {"upload_url": "https://example.invalid", "storage_path": "fixture"}
    result = Mock(status_code=200)
    result.json.return_value = {"status": "draft"}
    post = Mock(side_effect=[init, result])
    monkeypatch.setattr(push.httpx, "post", post)
    monkeypatch.setattr(push.httpx, "put", Mock(return_value=Mock(status_code=200)))
    push.push_command(str(tmp_path), False, None, True, flag, False)
    payload = post.call_args.kwargs["json"]
    assert payload["draft"] is True
    assert payload["release_notes"] == expected
    assert "release_notes" not in payload["metadata"]["uac"]
    assert yaml.safe_load(path.read_text()) == manifest
    for invalid in ("a" * 4001, "x\x00y"):
        with pytest.raises(typer.Exit) as stop:
            push.push_command(str(tmp_path), False, None, True, invalid, False)
        assert stop.value.exit_code == 1
    assert post.call_count == 2
