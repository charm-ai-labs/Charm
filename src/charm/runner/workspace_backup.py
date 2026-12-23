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


def persistent_state(workspace, adapter):
    """Compare durable state before and after restart without returning user data."""
    root = workspace / ".hermes" if adapter == "hermes" else workspace
    if not root.is_dir() or root.is_symlink():
        raise ValueError("Missing persistent state")
    state = hashlib.sha256()
    def paths(directory):
        for path in sorted(directory.iterdir()):
            if directory == root and path.name == ".snapshots":
                continue
            if path.is_dir() and not path.is_symlink():
                yield from paths(path)
            else:
                yield path

    for path in paths(root):
        relative = path.relative_to(root)
        if path.is_symlink():
            raise ValueError("Unexpected state link")
        if path.is_file():
            if adapter == "hermes" and path.name in ("sessions.db", "state.db"):
                import sqlite3
                from contextlib import closing

                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as database:
                    if database.execute("pragma quick_check").fetchone() != ("ok",):
                        raise ValueError("Invalid session database")
            if path.name.endswith("-shm"):
                continue
            state.update(json.dumps([str(relative), archive_digest(path)]).encode())
    return state.hexdigest()


def verify_loaded_bundle(workspace, payload, adapter, load):
    import io

    if len(payload) > 100 * 1024 * 1024:
        raise ValueError("Bundle exceeds limit")
    manifest = None
    total = 0
    seen: set[Path] = set()
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for item in archive:
            if item.isdir():
                continue
            name = Path(item.name)
            total += item.size
            if (not item.isfile() or name.is_absolute() or ".." in name.parts or name in seen
                    or total > 100 * 1024 * 1024 or len(seen) >= 5000):
                raise ValueError("Invalid runtime bundle")
            seen.add(name)
            stream = archive.extractfile(item)
            if not stream:
                raise ValueError("Missing runtime file")
            if str(name) in ("charm.yaml", "charm.yml"):
                if manifest is not None or item.size > 1024 * 1024:
                    raise ValueError("Invalid release metadata")
                raw = stream.read()
                manifest = load(raw)
                if adapter == "openclaw":
                    installed = workspace / name
                    if installed.is_symlink() or archive_digest(installed) != hashlib.sha256(raw).hexdigest():
                        raise ValueError("Installed manifest differs from release")
            elif adapter == "openclaw":
                dest = workspace / name
                expected = hashlib.sha256()
                while chunk := stream.read(1024 * 1024):
                    expected.update(chunk)
                if not dest.resolve().is_relative_to(workspace.resolve()) or archive_digest(dest) != expected.hexdigest():
                    raise ValueError("Installed asset differs from release")
    if not isinstance(manifest, dict):
        raise ValueError("Missing release manifest")
    version = (manifest.get("persona") or {}).get("version", "0.1.0")
    return {"version": str(version), "digest": hashlib.sha256(payload).hexdigest()}


def unpack_backup(path, destination, expected):
    if not expected or archive_digest(path) != expected:
        raise ValueError("Backup verification failed")
    with tarfile.open(path, "r:gz") as archive:
        entries: list[tarfile.TarInfo] = []
        seen: set[Path] = set()
        total = 0
        for entry in archive:
            name = Path(entry.name)
            total += entry.size
            if name in seen or len(entries) >= 100000 or total > 4 * 1024**3:
                raise ValueError("Backup exceeds restore limits or has duplicate files")
            seen.add(name)
            entries.append(entry)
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
        if total > shutil.disk_usage(destination.parent).free:
            raise OSError("Insufficient restore capacity")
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
