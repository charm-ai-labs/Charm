import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from charm.runner import workspace_sync as sync
from charm.runner.backend.workspace_scope import boundary, identity


def test_storage_scope_excludes_other_users_agents_and_threads():
    user, agent, thread, bundle = [str(uuid4()) for _ in range(4)]
    ws = f"{user}/{agent}/{thread}"
    env = {"CHARM_USER_ID": user, "CHARM_WORKSPACE_DIR": "/workspace/" + ws,
           "CHARM_BUNDLE_GCS_PATH": f"/workspace/runner-bundles/{bundle}/bundle.tar.gz"}
    config = SimpleNamespace(agent_id=agent, env_vars=env)
    scope = boundary("private-bucket", config).to_json()
    rules = scope["accessBoundary"]["accessBoundaryRules"]
    assert len(rules) == 2
    expr = rules[0]["availabilityCondition"]["expression"]
    assert ws + "/'" in expr and "objectListPrefix" in expr
    assert rules[1]["availablePermissions"] == ["inRole:roles/storage.objectViewer"]
    assert f"runner-bundles/{bundle}/bundle.tar.gz'" in rules[1]["availabilityCondition"]["expression"]
    for wrong in (ws + "/../other", ws.replace(user, str(uuid4())), ws.replace(agent, str(uuid4())), ws + "'"):
        env["CHARM_WORKSPACE_DIR"] = "/workspace/" + wrong
        with pytest.raises(ValueError):
            boundary("private-bucket", config)
    assert identity("test-project").startswith("agent-workspace-sandbox@")
    with pytest.raises(ValueError):
        identity("")


def test_hydration_and_conditional_persistence(monkeypatch, tmp_path):
    monkeypatch.setattr(sync, "BASE", "objects", raising=False)
    calls = []

    def request(path, params, data=None, method=None):
        calls.append((path, params, data, method))
        if path == "objects":
            return json.dumps({"items": [{"name": "scope/d/file", "generation": "3"}]})
        if path.startswith("upload/"):
            return json.dumps({"generation": "4"})
        return b"before" if params["generation"] == "3" else b"new"

    monkeypatch.setattr(sync, "request", request)
    before = sync.hydrate(tmp_path, "scope/")
    assert (tmp_path / "d/file").read_bytes() == b"before"
    (tmp_path / "d/file").write_bytes(b"new")
    sync.persist(tmp_path, "scope/", before)
    assert calls[2][1]["ifGenerationMatch"] == "3"
    assert calls[3][1]["generation"] == "4"
    with pytest.raises(ValueError):
        sync.hydrate(tmp_path, "other/")
    (tmp_path / "link").symlink_to(tmp_path / "d/file")
    with pytest.raises(ValueError):
        sync.persist(tmp_path, "scope/", {})
