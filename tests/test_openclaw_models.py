import base64
import gzip
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from charm.adapters.openclaw import CharmOpenClawAdapter
from charm.contracts.uac import DEFAULT_OPENCLAW_MODEL, OpenClawConfig
from charm.runner.backend.fly_io import FlyIoBackend
from charm.runner.script_builder import BashScriptBuilder


def test_openclaw_defaults_and_explicit_model():
    schema = Path(__file__).parents[1] / "src/charm/contracts/uac.v0.4.2.schema.json"
    model = json.loads(schema.read_text())["$defs"]["OpenClawConfig"]["properties"]["model"]
    assert model["default"] == OpenClawConfig().model == DEFAULT_OPENCLAW_MODEL == "gpt-6.1-terra"
    assert OpenClawConfig(model="custom/model").model == "custom/model"


def test_documented_model_ids_track_the_sdk_default():
    docs = Path(__file__).parents[1] / "docs"
    for page in ("templates/openclaw", "adapters/openclaw", "references/manifest", "platform/keys"):
        assert f'model: "{DEFAULT_OPENCLAW_MODEL}"' in (docs / f"{page}.mdx").read_text()
    for page in ("templates/hermes", "adapters/hermes"):
        assert f"openai/{DEFAULT_OPENCLAW_MODEL}" in (docs / f"{page}.mdx").read_text()


def generated_patch():
    script = BashScriptBuilder.generate({}, {}, {}, adapter_type="openclaw")
    encoded = re.search(r"echo '([A-Za-z0-9+/=]+)' \| base64 -d \| python3", script)
    assert encoded
    return base64.b64decode(encoded[1]).decode()


def daemon_source():
    daemon = base64.b64decode(FlyIoBackend()._generate_bootstrap_script()).decode()
    server = daemon.split("'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]
    return server.split('print("[Charm Daemon] Listening', 1)[0]


def test_generated_openclaw_scripts_share_the_sdk_default():
    packed = re.search(r'gzip.decompress\(base64.b64decode\("([A-Za-z0-9+/=]+)"\)\)', daemon_source())
    assert packed
    for source in (generated_patch(), gzip.decompress(base64.b64decode(packed[1])).decode()):
        compile(source, "<generated>", "exec")
        assert DEFAULT_OPENCLAW_MODEL in source
        assert "__DEFAULT_OPENCLAW_MODEL__" not in source


@pytest.mark.parametrize("choice", [None, "openai/custom-model"])
@pytest.mark.parametrize("proxy", [False, True])
def test_adapter_and_serverless_choose_the_same_model(tmp_path, monkeypatch, choice, proxy):
    env = {"HOME": str(tmp_path)}
    options = {}
    if choice:
        options["model"] = env["CHARM_LLM_MODEL"] = choice
    if proxy:
        env.update(CHARM_LLM_PROXY_BASE="https://proxy.invalid/v1", CHARM_LLM_PROXY_KEY="fixture")
    path = tmp_path / ".openclaw" / "openclaw.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"agents": {"defaults": {"model": {"primary": "old/model"}}}}))
    subprocess.run([sys.executable, "-I", "-c", generated_patch()], env=env, check=True)
    config = json.loads(path.read_text())
    assert config["agents"]["defaults"]["model"]["primary"] == (choice or f"openai/{DEFAULT_OPENCLAW_MODEL}")
    if proxy:
        assert config["models"]["providers"]["openai"]["api"] == (
            "openai-completions" if choice else "openai-responses"
        )
    else:
        assert "models" not in config
    path.unlink()
    monkeypatch.setenv("CHARM_WORKSPACE_DIR", str(tmp_path))
    adapter = CharmOpenClawAdapter(SimpleNamespace(runtime=SimpleNamespace(config=OpenClawConfig(**options))))
    monkeypatch.setattr(adapter, "_openclaw_home", lambda _: str(path.parent))
    monkeypatch.setattr(adapter, "_build_mcp_servers", lambda: {})
    adapter._generate_openclaw_config(env)
    assert json.loads(path.read_text()) == config
    assert (path.parent / "agents/main/agent/auth-profiles.json").exists() == proxy


def test_daemon_model_is_scoped_to_each_job(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNNER_DAEMON_SECRET", "fixture")
    monkeypatch.delenv("CHARM_LLM_PROXY_BASE", raising=False)
    monkeypatch.delenv("CHARM_LLM_PROXY_KEY", raising=False)
    namespace = {}
    exec(daemon_source(), namespace)
    paths, configs = [], []

    def spawn(*args, env, **kwargs):
        path = Path(env["OPENCLAW_CONFIG_PATH"])
        paths.append(path)
        configs.append(json.loads(path.read_text()))
        return Mock(returncode=0, communicate=Mock(return_value=(b'{"payloads":[]}', b"")))

    for env in (
        {"CHARM_LLM_PROXY_BASE": "https://proxy.invalid/v1", "CHARM_LLM_PROXY_KEY": "fixture"},
        {"CHARM_LLM_MODEL": "other/explicit"},
        {},
    ):
        payload = json.dumps({"run_id": str(len(paths)), "workspace": str(tmp_path), "env": env}).encode()
        handler = object.__new__(namespace["H"])
        handler.path = "/job"
        handler.headers = {"Content-Length": len(payload), "X-Daemon-Secret": "fixture"}
        handler.rfile, handler.wfile = io.BytesIO(payload), io.BytesIO()
        handler.send_response = handler.send_header = handler.end_headers = Mock()
        with patch("subprocess.Popen", side_effect=spawn):
            handler.do_POST()
        assert b"internal_run_finished" in handler.wfile.getvalue()
        assert not paths[-1].exists()
    assert configs[0]["models"]["providers"]["litellm"]["api"] == "openai-responses"
    assert "models" not in configs[1] and "models" not in configs[2]
    assert [c["agents"]["defaults"]["model"]["primary"] for c in configs] == [
        f"litellm/{DEFAULT_OPENCLAW_MODEL}", "other/explicit", f"openai/{DEFAULT_OPENCLAW_MODEL}",
    ]
