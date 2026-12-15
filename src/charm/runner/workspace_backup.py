"""Self-contained recovery primitives embedded in both runtime launchers."""

import base64
import hashlib
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path


def archive_digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack_backup(path, destination, expected):
    if not expected or archive_digest(path) != expected:
        raise ValueError("Backup verification failed")
    with tarfile.open(path, "r:gz") as archive:
        entries = archive.getmembers()
        if not entries:
            raise ValueError("Empty backup")
        for item in entries:
            parts = Path(item.name).parts
            if (
                not parts
                or parts[0] not in ("workspace", "openclaw")
                or ".." in parts
                or ".snapshots" in parts
                or not (item.isdir() or item.isfile())
            ):
                raise ValueError("Unexpected backup entry")
        archive.extractall(destination, members=entries, filter="data")
    if not (destination / "workspace").is_dir():
        raise ValueError("Incomplete backup")


def save_backup(workspace, identifier, home=None):
    workspace = Path(workspace)
    if workspace.is_symlink() or not workspace.is_dir():
        raise ValueError("Missing workspace")
    if not identifier or not identifier.isalnum() or len(identifier) > 64:
        raise ValueError("Invalid snapshot identifier")
    folder = workspace / ".snapshots"
    if folder.is_symlink():
        raise ValueError("Invalid backup directory")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / (identifier + ".tar.gz")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        archive = Path(tmp) / "snapshot"
        with tarfile.open(archive, "w:gz") as out:
            for source, name in [(workspace, "workspace"), (home, "openclaw")]:
                if source is None:
                    continue
                source = Path(source)
                source.mkdir(parents=True, exist_ok=True)
                out.add(source, arcname=name, recursive=False)
                for child in source.iterdir():
                    if child.name != ".snapshots":
                        out.add(child, arcname=name + "/" + child.name)
        digest = archive_digest(archive)
        unpack_backup(archive, Path(tmp) / "verify", digest)
        if target.exists():
            raise FileExistsError("Backup already exists")
        os.replace(archive, target)
    return digest


def restore_backup(workspace, archive, expected, home=None):
    workspace = Path(workspace)
    folder = workspace / ".snapshots"
    if (
        workspace.is_symlink()
        or folder.is_symlink()
        or Path(archive).is_symlink()
        or Path(archive).resolve().parent != folder.resolve()
    ):
        raise ValueError("Wrong backup scope")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        unpack_backup(archive, stage, expected)
        pairs = [(workspace, stage / "workspace")]
        if home is not None:
            if not (stage / "openclaw").is_dir():
                raise ValueError("Missing OpenClaw state")
            pairs.append((Path(home), stage / "openclaw"))
        # Keep a recovery copy on the same filesystem as each live directory.
        moved, removed, installed = [], [], []

        def preserve(src, dest):
            if src.is_symlink():
                raise OSError("Cannot relocate a symlink")
            if src.is_dir():
                # Object storage mounts cannot atomically rename a directory.
                dest.mkdir()
                shutil.copystat(src, dest)
                for child in list(src.iterdir()):
                    preserve(child, dest / child.name)
                try:
                    src.rmdir()
                except FileNotFoundError:
                    # An implicit directory disappears with its final object.
                    pass
                removed.append((src, dest))
            else:
                src.rename(dest)
                moved.append((dest, src))

        try:
            for live, source in pairs:
                live.mkdir(parents=True, exist_ok=True)
                backups = live / ".snapshots"
                if backups.is_symlink():
                    raise ValueError("Invalid recovery directory")
                backups.mkdir(mode=0o700, exist_ok=True)
                before = Path(tempfile.mkdtemp(prefix="before-", dir=backups))
                for old in list(live.iterdir()):
                    if old.name == ".snapshots":
                        continue
                    preserve(old, before / old.name)
                for new in source.iterdir():
                    path = live / new.name
                    installed.append(path)
                    if new.is_dir():
                        shutil.copytree(new, path)
                    else:
                        shutil.copy2(new, path)
                for entry in source.rglob("*"):
                    actual = live / entry.relative_to(source)
                    if entry.is_file() and archive_digest(actual) != archive_digest(entry):
                        raise OSError("Installed file verification failed")
        except BaseException:
            for path in reversed(installed):
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            for original, _ in reversed(removed):
                original.mkdir(exist_ok=True)
            for old, original in reversed(moved):
                old.rename(original)
            for original, saved in removed:
                shutil.copystat(saved, original)
            raise


def apply_workspace_update(workspace, identifier, encoded):
    """Apply only conflict-free file changes to a verified working copy."""
    workspace = Path(workspace)
    changes = json.loads(base64.b64decode(encoded, validate=True))
    if not changes:
        raise ValueError("Missing update plan")
    digest = save_backup(workspace, identifier)
    root = workspace / ".snapshots"
    original = root / (identifier + ".tar.gz")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        unpack_backup(original, stage, digest)
        candidate = stage / "workspace"
        for item in changes:
            if item == {"metadata_only": True}:
                continue
            relative = Path(item["name"])
            if (
                not relative.parts
                or relative.is_absolute()
                or any(part.startswith(".") for part in relative.parts)
            ):
                raise ValueError("Unsafe update path")
            dest = candidate / relative
            have = archive_digest(dest) if dest.is_file() else None
            if have == item["after"]:
                continue
            if have != item["before"] or dest.is_dir():
                raise ValueError("Local changes conflict with this update")
            if item["after"] is None:
                dest.unlink()
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(base64.b64decode(item["body"], validate=True))
                if archive_digest(dest) != item["after"]:
                    raise ValueError("Incorrect patch")
        staged = stage / "candidate"
        with tarfile.open(staged, "w:gz") as out:
            out.add(candidate, arcname="workspace")
        # Detect edits made while the candidate was being prepared.
        check = stage / "baseline"
        unpack_backup(original, check, digest)

        def manifest(base):
            return {
                path.relative_to(base): archive_digest(path) if path.is_file() else None
                for child in base.iterdir()
                if child.name != ".snapshots"
                for path in [child, *child.rglob("*")]
            }

        if manifest(workspace) != manifest(check / "workspace"):
            raise ValueError("Workspace modified during update")
        ready = root / (identifier + ".candidate")
        os.replace(staged, ready)
        try:
            restore_backup(workspace, ready, archive_digest(ready))
        finally:
            ready.unlink(missing_ok=True)
    return digest
