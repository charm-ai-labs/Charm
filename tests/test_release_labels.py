"""Exercise the checked-in workflow script with mocked GitHub responses and time."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def test_release_label_sync_is_independent_of_pull_requests():
    sync = workflow("sync-release-labels.yml")
    assert set(sync["on"]) == {"push", "workflow_dispatch"}
    assert sync["on"]["push"] == {
        "branches": ["main"],
        "paths": [".github/workflows/sync-release-labels.yml"],
    }
    assert sync["jobs"]["sync-release-labels"]["if"] == "github.ref == 'refs/heads/main'"
    check = workflow("release-label-check.yml")
    assert check["permissions"] == {"pull-requests": "read"}
    assert set(check["on"]["pull_request"]["types"]) == {
        "opened",
        "reopened",
        "synchronize",
        "labeled",
        "unlabeled",
        "ready_for_review",
    }


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runs the Actions script")
@pytest.mark.parametrize(
    ("states", "expected", "reads"),
    [
        ([["release:fix", "release:major"]], True, 1),
        ([[], ["release:skip"]], True, 2),
        ([["release:fix", "release:docs"], ["release:docs"]], True, 2),
        ([[]], False, 4),
        ([["release:major"]], False, 4),
        ([["release:docs", "release:infra"]], False, 4),
    ],
)
def test_release_check_uses_current_labels(states, expected, reads):
    job = workflow("release-label-check.yml")["jobs"]["release-label"]
    script = job["steps"][0]["with"]["script"]
    harness = (
        """
    const states = JSON.parse(process.argv[1]);
    let passed = true, reads = 0, elapsed = 0;
    const context = {repo: {owner:'test', repo:'demo'}, payload: {pull_request: {number:1, labels:[]}}};
    const core = {info() {}, setFailed() { passed = false; }};
    const setTimeout = (callback, ms) => { elapsed += ms; callback(); };
    const get = async ({pull_number}) => {
      if (pull_number !== 1) throw Error('wrong PR');
      const labels = states[Math.min(reads++, states.length - 1)].map(name => ({name}));
      return {data:{labels}};
    };
    const github = {rest:{pulls:{get}}};
    (async () => {
    """
        + script
        + """
    })().then(() => console.log(JSON.stringify([passed, reads, elapsed])));
    """
    )
    result = subprocess.check_output(
        ["node", "-e", harness, json.dumps(states)], text=True, timeout=5
    )
    assert json.loads(result) == [expected, reads, [0, 5000, 15000, 30000][reads - 1]]
