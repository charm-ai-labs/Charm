"""Cloud job wrapper. No shared mount or standing bucket permission is needed."""

import hashlib
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).digest()


def request(path, params, data=None, method=None):
    url = "https://storage.googleapis.com/" + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + TOKEN,
        "Content-Type": "application/octet-stream",
    })
    with urllib.request.urlopen(req, timeout=90) as response:
        return response.read()


def download(name, generation=None):
    return request(BASE + "/" + urllib.parse.quote(name, safe=""),
                   {"alt": "media", **({"generation": generation} if generation else {})})


def hydrate(ws, prefix):
    before = {}
    query = {"prefix": prefix, "fields": "nextPageToken,items(name,generation)"}
    while True:
        page = json.loads(request(BASE, query))
        for item in page.get("items", []):
            name = item["name"]
            relative = name.removeprefix(prefix)
            if not name.startswith(prefix) or any(x in {"", ".", ".."} for x in relative.rstrip("/").split("/")):
                if name == prefix:
                    continue
                raise ValueError("Invalid workspace entry")
            if relative.startswith(".snapshots/") and name != os.getenv("CHARM_ROLLBACK_SNAPSHOT_PATH", "").removeprefix("/workspace/"):
                # Never download old archives or recovery journals into normal jobs.
                continue
            path = ws / relative
            if name.endswith("/"):
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            data = download(name, item["generation"])
            path.write_bytes(data)
            before[relative] = (item["generation"], digest(data))
        if not page.get("nextPageToken"):
            return before
        query["pageToken"] = page["nextPageToken"]


def object_path(name):
    return BASE + "/" + urllib.parse.quote(name, safe="")


def upload(name, data, generation):
    result = json.loads(request("upload/" + BASE, {
        "name": name, "uploadType": "media", "ifGenerationMatch": generation,
    }, data))
    if digest(download(name, result["generation"])) != digest(data):
        raise OSError("Object verification failed")
    return result["generation"]


def recover(prefix, operation):
    """Undo interrupted writes only if every live object still matches either side."""
    import urllib.error

    root = prefix + ".snapshots/transactions/" + operation + "/"
    manifest = json.loads(download(root + "pending"))
    if manifest["prefix"] != prefix or manifest["operation"] != operation:
        raise ValueError("Wrong recovery scope")
    for i, (name, old, new) in enumerate(manifest["entries"]):
        if not name or name.startswith(("/", ".snapshots/")) or any(
            part in {"", ".", ".."} for part in name.split("/")
        ):
            raise ValueError("Invalid recovery entry")
        path = prefix + name
        try:
            generation = json.loads(request(object_path(path), {"fields": "generation"}))["generation"]
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            generation = "0"
        current = None if generation == "0" else digest(download(path, generation)).hex()
        if current == old:
            continue
        if current != new:
            raise ValueError("Concurrent workspace change")
        if old is None:
            request(object_path(path), {"ifGenerationMatch": generation}, method="DELETE")
        else:
            data = download(root + str(i))
            if digest(data).hex() != old:
                raise ValueError("Invalid preimage")
            upload(path, data, generation)


def persist(ws, prefix, before, operation=None):
    if ws.is_symlink() or not ws.is_dir():
        raise ValueError("Workspace missing")
    files = {}
    for path in ws.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Unsupported workspace entry")
        if path.is_file():
            with path.open("rb") as stream:
                files[path.relative_to(ws).as_posix()] = hashlib.file_digest(stream, "sha256").digest()

    changes = []
    # Persist verified recovery archives before replacing any live file.
    for name in sorted(files.keys() | before.keys()):
        generation, old = before.get(name, ("0", None))
        new = files.get(name)
        if old == new:
            continue
        if name.startswith(".snapshots/"):
            if new is None:
                continue
            if not operation:
                raise ValueError("Reserved backup path")
            if name.startswith(".snapshots/before-"):
                # Local swap directory. The transaction journal stores the preimage.
                continue
            if old is not None or name.startswith(".snapshots/transactions/"):
                raise ValueError("Backup modification refused")
            upload(prefix + name, (ws / name).read_bytes(), "0")
        else:
            changes.append((name, generation, old, new))

    if operation and changes:
        if len(operation) != 32 or any(c not in "0123456789abcdef" for c in operation):
            raise ValueError("Invalid operation")
        root = prefix + ".snapshots/transactions/" + operation + "/"
        entries = []
        for i, (name, generation, old, new) in enumerate(changes):
            if old is not None:
                original = download(prefix + name, generation)
                if digest(original) != old:
                    raise ValueError("Workspace changed")
                upload(root + str(i), original, "0")
            entries.append([name, old.hex() if old else None, new.hex() if new else None])
        upload(root + "pending", json.dumps({
            "prefix": prefix, "operation": operation, "entries": entries
        }).encode(), "0")

    try:
        for name, generation, _old, new in changes:
            if new is None:
                request(object_path(prefix + name), {"ifGenerationMatch": generation}, method="DELETE")
            else:
                data = (ws / name).read_bytes()
                if digest(data) != new:
                    raise ValueError("Local changes during persistence")
                upload(prefix + name, data, generation)
    except Exception:
        if operation and changes:
            recover(prefix, operation)
            print('::CHARM_EVENT::{"type":"status","content":"Workspace unchanged"}', flush=True)
        raise


def run():
    ws = Path(os.environ["CHARM_WORKSPACE_DIR"])
    local = os.environ.get("CHARM_MEMORY_PROVIDER", "local") == "local"
    prefix = ws.relative_to("/workspace").as_posix() + "/"
    ws.mkdir(parents=True, exist_ok=True)
    recovery = os.environ.pop("CHARM_RECOVER_OPERATION", "")
    if recovery:
        if not local or len(recovery) != 32 or any(c not in "0123456789abcdef" for c in recovery):
            raise ValueError("Invalid recovery")
        recover(prefix, recovery)
        return 0
    before = hydrate(ws, prefix) if local else {}
    if os.environ.get("CHARM_BUNDLE_GCS_PATH"):
        bundle = Path(os.environ["CHARM_BUNDLE_GCS_PATH"])
        bundle.parent.mkdir(parents=True, exist_ok=True)
        data = download(bundle.relative_to("/workspace").as_posix())
        if hashlib.sha256(data).hexdigest() != os.environ["CHARM_BUNDLE_SHA256"]:
            raise ValueError("Bundle verification failed")
        bundle.write_bytes(data)
    result = subprocess.run(["/bin/bash"], input=sys.stdin.buffer.read())
    if local and result.returncode == 0:
        persist(ws, prefix, before, os.environ.get("CHARM_RELEASE_OPERATION"))
    return result.returncode


if __name__ == "__main__":
    TOKEN = os.environ.pop("CHARM_SCOPED_STORAGE")
    BASE = "storage/v1/b/" + os.environ.pop("CHARM_SCOPED_BUCKET") + "/o"
    try:
        sys.exit(run())
    except Exception as exc:
        print("::CHARM_EVENT::" + json.dumps({"type": "error", "content": "Workspace sync failed", "category": type(exc).__name__, "status": getattr(exc, "code", None)}), flush=True)
        sys.exit(1)
