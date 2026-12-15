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


def persist(ws, prefix, before):
    if ws.is_symlink() or not ws.is_dir():
        raise ValueError("Workspace missing")
    files = []
    for path in ws.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Unsupported workspace entry")
        if path.is_file():
            files.append(path.relative_to(ws).as_posix())
    # Persist verified recovery archives before replacing any live file.
    for relative in sorted(files, key=lambda path: (not path.startswith(".snapshots/"), path)):
        data = (ws / relative).read_bytes()
        generation, old = before.pop(relative, ("0", None))
        if old == digest(data):
            continue
        if generation != "0" and relative.startswith(".snapshots/"):
            raise ValueError("Backup modification refused")
        result = json.loads(request("upload/" + BASE, {
            "name": prefix + relative, "uploadType": "media", "ifGenerationMatch": generation,
        }, data))
        if digest(download(prefix + relative, result["generation"])) != digest(data):
            raise OSError("Object verification failed")
    for relative, (generation, _) in before.items():
        if not relative.startswith(".snapshots/"):
            request(BASE + "/" + urllib.parse.quote(prefix + relative, safe=""),
                    {"ifGenerationMatch": generation}, method="DELETE")


def run():
    ws = Path(os.environ["CHARM_WORKSPACE_DIR"])
    local = os.environ.get("CHARM_MEMORY_PROVIDER", "local") == "local"
    prefix = ws.relative_to("/workspace").as_posix() + "/"
    ws.mkdir(parents=True, exist_ok=True)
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
        persist(ws, prefix, before)
    return result.returncode


if __name__ == "__main__":
    TOKEN = os.environ.pop("CHARM_SCOPED_STORAGE")
    BASE = "storage/v1/b/" + os.environ.pop("CHARM_SCOPED_BUCKET") + "/o"
    try:
        sys.exit(run())
    except Exception as exc:
        print("::CHARM_EVENT::" + json.dumps({"type": "error", "content": "Workspace sync failed", "category": type(exc).__name__, "status": getattr(exc, "code", None)}), flush=True)
        sys.exit(1)
