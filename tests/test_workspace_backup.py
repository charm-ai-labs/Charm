import base64
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile

import pytest

from charm.runner.backend.fly_io import FlyIoBackend
from charm.runner.script_builder import BashScriptBuilder
from charm.runner.workspace_backup import archive_digest, restore_backup, save_backup


@pytest.mark.parametrize("daemon", [True, False])
def test_snapshot_restore_and_failed_restore_preserve_data(tmp_path, daemon):
    ws = tmp_path / "live"
    ws.mkdir()
    home = tmp_path / "home" if daemon else None
    if home:
        home.mkdir()
        (home / "memory").write_text("saved")
    (ws / "skill").write_text("before")
    digest = save_backup(ws, "abc", home)
    archive = ws / ".snapshots/abc.tar.gz"
    (ws / "skill").write_text("after")
    if home:
        (home / "memory").write_text("changed")
    for source, expected in [(archive, "wrong"), (archive.with_name("missing"), digest)]:
        with pytest.raises((ValueError, FileNotFoundError)):
            restore_backup(ws, source, expected, home)
        assert (ws / "skill").read_text() == "after"
    restore_backup(ws, archive, digest, home)
    assert (ws / "skill").read_text() == "before"
    if home:
        assert (home / "memory").read_text() == "saved"
    assert next((ws / ".snapshots").glob("before-*/skill")).read_text() == "after"
    archive.write_bytes(b"bad")
    with pytest.raises(tarfile.ReadError):
        restore_backup(ws, archive, archive_digest(archive), home)
    assert (ws / "skill").read_text() == "before"


def test_generated_runtime_syntax():
    bash = BashScriptBuilder.generate({}, {}, {})
    subprocess.run(["bash", "-n"], input=bash, text=True, check=True)
    daemon = base64.b64decode(FlyIoBackend._generate_bootstrap_script(None)).decode()
    assert len(base64.b64encode(daemon.encode())) < 32768
    managed = BashScriptBuilder.generate(
        {"CHARM_UPGRADE_PLAN": base64.b64encode(os.urandom(18000)).decode()},
        {},
        {},
        adapter_type="openclaw",
    )
    assert len(base64.b64encode(gzip.compress(bash.encode()))) < 32768
    assert len(base64.b64encode(gzip.compress(managed.encode()))) < 32768
    compile(daemon.split("'PYEOF'\n")[1].split("\nPYEOF")[0], "daemon.py", "exec")


def patch(old=b"before", new=b"after", name="note.md"):
    return base64.b64encode(
        json.dumps(
            [
                {
                    "name": name,
                    "before": hashlib.sha256(old).hexdigest(),
                    "after": hashlib.sha256(new).hexdigest(),
                    "body": base64.b64encode(new).decode(),
                }
            ]
        ).encode()
    ).decode()


def test_real_generated_script_upgrade_and_rollback(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "note.md").write_text("before")
    bash = BashScriptBuilder.generate({}, {}, {})

    def run(**kwargs):
        return subprocess.run(
            ["bash"],
            input=bash,
            text=True,
            capture_output=True,
            cwd=tmp_path,
            env={
                "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
                "CHARM_WORKSPACE_DIR": str(ws),
                **kwargs,
            },
            timeout=10,
        )

    upgraded = run(CHARM_UPGRADE_PLAN=patch(), CHARM_UPGRADE_SNAPSHOT_VERSION="aaa")
    assert upgraded.returncode == 0, upgraded.stderr
    assert "UPGRADE_COMPLETE: verified" in upgraded.stdout
    assert (ws / "note.md").read_text() == "after"
    archive = ws / ".snapshots/aaa.tar.gz"
    failed = run(CHARM_ROLLBACK_SNAPSHOT_PATH=str(archive), CHARM_BACKUP_DIGEST="invalid")
    assert failed.returncode != 0 and "ROLLBACK_RESTORE_COMPLETE" not in failed.stdout
    assert '"exit_code":0' not in failed.stdout
    assert (ws / "note.md").read_text() == "after"
    result = run(
        CHARM_ROLLBACK_SNAPSHOT_PATH=str(archive), CHARM_BACKUP_DIGEST=archive_digest(archive)
    )
    assert "ROLLBACK_RESTORE_COMPLETE" in result.stdout
    assert (ws / "note.md").read_text() == "before"
    large = tmp_path / "data-only"
    large.write_text(patch(new=b"x" * 1024 * 1024))
    upgraded = run(CHARM_UPGRADE_PLAN_FILE=str(large), CHARM_UPGRADE_SNAPSHOT_VERSION="bbb")
    assert upgraded.returncode == 0 and (ws / "note.md").stat().st_size == 1024 * 1024


def test_conflict_scope_and_repeated_backup(tmp_path):
    from charm.runner.workspace_backup import apply_workspace_update

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "note.md").write_text("mine")
    with pytest.raises(ValueError, match="conflict"):
        apply_workspace_update(ws, "first", patch())
    with pytest.raises(FileExistsError):
        save_backup(ws, "first")
    with pytest.raises(ValueError, match="Unsafe"):
        apply_workspace_update(ws, "second", patch(name="../other"))
    outside = tmp_path / "outside.tar.gz"
    shutil.copy2(ws / ".snapshots/first.tar.gz", outside)
    with pytest.raises(ValueError, match="scope"):
        restore_backup(ws, outside, archive_digest(outside))
    assert (ws / "note.md").read_text() == "mine"
    assert len(list((ws / ".snapshots").glob("*.tar.gz"))) == 2


def test_interrupted_restore_preserves_current_files(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "note").write_text("old")
    digest = save_backup(ws, "backup")
    (ws / "note").write_text("new")

    def fail(*args):
        raise OSError("out of space")

    monkeypatch.setattr(shutil, "copy2", fail)
    with pytest.raises(OSError):
        restore_backup(ws, ws / ".snapshots/backup.tar.gz", digest)
    assert (ws / "note").read_text() == "new"


@pytest.mark.parametrize("interrupt", [True, False])
def test_object_storage_disallows_directory_rename(tmp_path, monkeypatch, interrupt):
    from pathlib import Path

    ws = tmp_path / "ws"
    nested = ws / "notes" / "personal"
    nested.mkdir(parents=True)
    (nested / "item").write_text("saved")
    digest = save_backup(ws, "backup")
    (nested / "item").write_text("new")
    original = Path.rename

    def file_only(path, dest):
        assert not path.is_dir()
        return original(path, dest)

    monkeypatch.setattr(Path, "rename", file_only)
    if interrupt:
        def fail(*args):
            raise OSError("interrupted")

        monkeypatch.setattr(shutil, "copytree", fail)
        with pytest.raises(OSError):
            restore_backup(ws, ws / ".snapshots/backup.tar.gz", digest)
        assert (nested / "item").read_text() == "new"
    else:
        restore_backup(ws, ws / ".snapshots/backup.tar.gz", digest)
        assert (nested / "item").read_text() == "saved"


def test_daemon_update_and_restore_job(tmp_path, monkeypatch):
    import io
    from unittest.mock import Mock
    from unittest.mock import patch as mock_server

    patch_plan = patch()
    daemon = base64.b64decode(FlyIoBackend._generate_bootstrap_script(None)).decode()
    code = daemon.split("'PYEOF'\n")[1].split("\nPYEOF")[0]
    monkeypatch.setenv("RUNNER_DAEMON_SECRET", "test-only")
    namespace = {}
    with mock_server("http.server.ThreadingHTTPServer"):
        exec(compile(code, "daemon.py", "exec"), namespace)

    def request(env):
        data = json.dumps({"run_id": "test", "workspace": str(tmp_path), "env": env}).encode()
        cls = namespace["H"]
        handler = object.__new__(cls)
        handler.path = "/job"
        handler.headers = {"Content-Length": len(data), "X-Daemon-Secret": "test-only"}
        handler.rfile = io.BytesIO(data)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.do_POST()
        return handler.wfile.getvalue()

    (tmp_path / "note.md").write_text("before")
    events = request({"CHARM_UPGRADE_SNAPSHOT_VERSION": "abc", "CHARM_UPGRADE_PLAN": patch_plan})
    assert b"UPGRADE_COMPLETE: verified" in events
    assert (tmp_path / "note.md").read_text() == "after"
    archive = tmp_path / ".snapshots/abc.tar.gz"
    events = request(
        {
            "CHARM_ROLLBACK_SNAPSHOT_PATH": str(archive),
            "CHARM_BACKUP_DIGEST": archive_digest(archive),
        }
    )
    assert b"ROLLBACK_RESTORE_COMPLETE" in events
    assert (tmp_path / "note.md").read_text() == "before"
