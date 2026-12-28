import re
from pathlib import Path

import yaml


def test_openclaw_runtime_uses_the_reviewed_cli_and_transport():
    root = Path(__file__).resolve().parents[1]
    text = (root / "docker/Dockerfile.openclaw").read_text()
    versions = re.findall(r"^RUN npm install -g openclaw@(\S+)$", text, re.M)
    assert len(versions) == 1 and re.fullmatch(r"\d{4}\.\d+\.\d+(?:-\d+)?", versions[0])
    assert f'cli.version !== "{versions[0]}"' in text
    assert "@openclaw/ai/package.json" in text and "ai.version !== cli.version" in text
    assert "RUN --network=none" in text and "openclaw agent --help" in text
    assert "--local --agent --message --json" in text


def test_production_runtime_publication_requires_manual_main_commit():
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/build-runtimes-prod.yml").read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"workflow_dispatch"}
    assert triggers["workflow_dispatch"]["inputs"]["sdk_sha"]["required"]
    job = workflow["jobs"]["build-runtimes"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    run = "\n".join(step.get("run", "") for step in job["steps"])
    assert 'git merge-base --is-ancestor "$SDK_SHA" origin/main' in run
    assert 'runner-$runtime:sha-$SDK_SHA' in run
    assert 'org.opencontainers.image.revision' in run
    assert 'http_client' in run
    assert 'git ls-tree HEAD -- src docker pyproject.toml' in run
    assert 'io.charmos.runtime.inputs=$inputs' in run
    assert run.count('docker build "${labels[@]}"') == 2
    guard = run.index('"$actual_inputs" != "$inputs"')
    assert run.index('docker pull "$image"') < guard < run.index('docker push "$image"')
    assert run.index('http_client') < run.index('docker push "$image"')
    assert ':prod' not in run and ':latest' not in run
    for adapter in ("langchain", "crewai", "openclaw"):
        text = (root / f"docker/Dockerfile.{adapter}").read_text()
        assert "ARG BASE_IMAGE=" in text and "FROM ${BASE_IMAGE}" in text


def test_private_runtime_build_does_not_publish_community_packages_by_default():
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/build-runtimes-prod.yml").read_text())
    inputs = workflow.get("on", workflow.get(True))["workflow_dispatch"]["inputs"]
    assert inputs["publish_community"]["type"] == "boolean"
    assert inputs["publish_community"]["default"] is False
    build = workflow["jobs"]["build-runtimes"]
    assert "packages" not in workflow["permissions"]
    assert "packages" not in build.get("permissions", {})
    assert "ghcr.io" not in str(build)
    assert "base_digest" in build["outputs"]
    publish = workflow["jobs"]["publish-community"]
    assert publish["needs"] == "build-runtimes"
    assert publish["if"] == "github.ref == 'refs/heads/main' && inputs.publish_community == true"
    assert publish["permissions"]["packages"] == "write"
    script = "\n".join(step.get("run", "") for step in publish["steps"])
    assert "runner-base@$BASE_DIGEST" in script
    assert "ghcr.io/$owner/charm-base:sha-$SDK_SHA" in script
    assert ":latest" not in script


def test_staging_dispatch_waits_for_all_runtime_inputs():
    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    build = yaml.safe_load((workflows / "deploy-staging.yml").read_text())
    dispatch = yaml.safe_load((workflows / "trigger-runner.yml").read_text())
    assert set(dispatch.get("on", dispatch.get(True))) == {"workflow_call"}
    assert "pyproject.toml" in build.get("on", build.get(True))["push"]["paths"]
    assert build["jobs"]["notify-runner"]["needs"] == "build-runtimes"
    assert build["jobs"]["notify-runner"]["uses"] == "./.github/workflows/trigger-runner.yml"
    assert build["jobs"]["build-runtimes"]["if"] == "github.ref == 'refs/heads/main'"
    script = build["jobs"]["build-runtimes"]["steps"][-1]["run"]
    assert "base langchain crewai openclaw" in script
    assert "git ls-tree HEAD -- src docker pyproject.toml" in script
    assert "io.charmos.runtime.inputs=$inputs" in script
    assert "org.opencontainers.image.revision=$GITHUB_SHA" in script
    assert "BASE_IMAGE=$prefix/runner-base:staging" in script
