import asyncio
import hashlib
import io
import json
import sqlite3
import tarfile
import urllib.error
import urllib.parse
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from charm.runner import workspace_sync as sync
from charm.runner.backend.fly_io import FlyIoBackend
from charm.runner.workspace_backup import persistent_state, verify_loaded_bundle


@pytest.mark.parametrize("conflict", [False, True])
def test_recover_interrupted_conditional_writes(monkeypatch, tmp_path, conflict):
    files = {"ws/a": ("1", b"old"), "ws/b": ("2", b"other")}
    monkeypatch.setattr(sync, "BASE", "objects", raising=False)
    generation = 2

    def request(path, params, data=None, method=None):
        nonlocal generation
        if path == "objects":
            return json.dumps({"items": [{"name": name, "generation": value[0]} for name, value in files.items()]})
        name = params.get("name") or urllib.parse.unquote(path.split("/", 1)[1])
        if path.startswith("upload/"):
            assert params["ifGenerationMatch"] == files.get(name, ("0",))[0]
            generation += 1
            if name == "ws/b":
                if conflict:
                    files["ws/a"] = ("99", b"concurrent edit")
                raise TimeoutError()
            files[name] = (str(generation), data)
            return json.dumps({"generation": str(generation)})
        if name not in files:
            raise urllib.error.HTTPError("", 404, "", {}, None)
        if "fields" in params:
            return json.dumps({"generation": files[name][0]})
        assert params.get("generation", files[name][0]) == files[name][0]
        return files[name][1]

    monkeypatch.setattr(sync, "request", request)
    before = sync.hydrate(tmp_path, "ws/")
    (tmp_path / "a").write_bytes(b"new")
    (tmp_path / "b").write_bytes(b"new")
    op = "a" * 32
    with pytest.raises(ValueError if conflict else TimeoutError):
        sync.persist(tmp_path, "ws/", before, op)
    assert files["ws/a"][1] == (b"concurrent edit" if conflict else b"old")
    assert files["ws/b"][1] == b"other"
    if not conflict:
        sync.recover("ws/", op)
        assert files["ws/a"][1] == b"old"


def test_hermes_real_sqlite_and_files(tmp_path):
    root = tmp_path / ".hermes"
    for folder in ["memory", "skills"]:
        (root / folder).mkdir(parents=True)
        (root / folder / "data").write_bytes(b"original")
    path = root / "sessions.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE session(id INTEGER PRIMARY KEY)")
    db.commit()
    db.close()
    original = persistent_state(tmp_path, "hermes")
    assert original == persistent_state(tmp_path, "hermes")
    (root / "skills/data").write_bytes(b"changed")
    assert original != persistent_state(tmp_path, "hermes")
    path.write_bytes(b"invalid database")
    with pytest.raises(sqlite3.DatabaseError):
        persistent_state(tmp_path, "hermes")


def test_deployed_assets_and_version_checked_against_archive(tmp_path):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, content in [("charm.yaml", b"persona: {version: 1.2.3}"), ("note.md", b"verified")]:
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    data = stream.getvalue()
    (tmp_path / "charm.yaml").write_bytes(b"persona: {version: 1.2.3}")
    (tmp_path / "note.md").write_bytes(b"verified")
    assert verify_loaded_bundle(tmp_path, data, "openclaw", yaml.safe_load) == {
        "digest": hashlib.sha256(data).hexdigest(), "version": "1.2.3",
    }
    (tmp_path / "charm.yaml").write_bytes(b"persona: {version: 1.2.2}")
    with pytest.raises(ValueError, match="manifest"):
        verify_loaded_bundle(tmp_path, data, "openclaw", yaml.safe_load)
    (tmp_path / "charm.yaml").write_bytes(b"persona: {version: 1.2.3}")
    (tmp_path / "note.md").write_bytes(b"wrong")
    with pytest.raises(ValueError):
        verify_loaded_bundle(tmp_path, data, "openclaw", yaml.safe_load)


@pytest.mark.parametrize("wrong", ["version", "digest", "boot", "state", None])
def test_restart_requires_real_boot_and_matching_release(wrong):
    backend = FlyIoBackend()
    api = backend.api = MagicMock()
    backend.app_name = "fixture"
    image = "fixture@sha256:" + "a" * 64
    claim = {"workspace": "workspace", "adapter": "openclaw", "version": "1.0.0", "digest": "b" * 64}
    api.get_machine = AsyncMock(return_value={"config": {
        "image": image, "env": {"CHARM_BOOTSTRAP_SCRIPT": backend._generate_bootstrap_script()},
    }})
    api.update_machine_bootstrap = AsyncMock(return_value=True)
    backend._restart_machine_after_config_update = AsyncMock(return_value=(True, ""))
    backend._wait_for_health = AsyncMock(return_value=True)
    session = MagicMock()
    response = session.post.return_value.__aenter__.return_value
    response.status = 200

    async def reply():
        if not api.update_machine_bootstrap.await_count:
            return {"state": "same"}
        result = {**claim, "boot": api.update_machine_bootstrap.await_args.args[2]["CHARM_RELEASE_BOOT"], "state": "same"}
        if wrong:
            result[wrong] = "different"
        return result

    response.json = reply
    call = backend.activate_release(session, "machine", "fixture", image, claim, "https://example.invalid/bundle")
    if wrong:
        with pytest.raises(RuntimeError):
            asyncio.run(call)
    else:
        asyncio.run(call)



def test_runtime_digest_overrides_configured_tag():
    from charm.runner.backend.fly_io import _matches_image

    digest = "sha256:" + "a" * 64
    machine = {"config": {"image": "fixture:old"}, "image_ref": {"digest": digest}}
    assert _matches_image(machine, "fixture@" + digest)
    machine["config"]["image"] = "fixture@sha256:" + "b" * 64
    assert not _matches_image(machine, machine["config"]["image"])
