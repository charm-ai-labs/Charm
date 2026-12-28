import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

from charm.runner.backend.base import ExecutionBackend, RunConfig
from charm.runner.cancellation import cancellation_requested, stream_with_cancellation


def config(client=None):
    return RunConfig(agent_id="agent", run_id="run-one", input_payload={},
                     env_vars={"CHARM_RUN_ID": "run-one", "CHARM_USER_ID": "alice"},
                     file_urls={}, script_content="", host_artifact_path="/tmp/artifacts",
                     host_cache_dir="/tmp/cache", supabase_client=client)


def test_cancellation_is_bound_to_the_run_and_authenticated_owner():
    client = MagicMock()
    query = client.table.return_value.select.return_value
    query.eq.return_value = query
    query.maybe_single.return_value.execute.return_value = SimpleNamespace(data={"status": "cancelling"})
    assert asyncio.run(cancellation_requested(config(client)))
    assert query.eq.call_args_list[0].args == ("id", "run-one")
    assert query.eq.call_args_list[1].args == ("user_id", "alice")


def test_stop_interrupts_a_quiet_execution_only_after_backend_acknowledges():
    async def exercise():
        requested = False
        stopped = False

        class Backend(ExecutionBackend):
            async def stream_logs(self, configuration):
                nonlocal requested
                requested = True
                yield 'data: {"type":"status","content":"Running"}\n\n'
                await asyncio.Event().wait()

            async def cancel(self, run_id):
                nonlocal stopped
                assert run_id == "run-one"
                stopped = True
                return True

            async def cleanup(self, run_id):
                pass

        client = MagicMock()
        query = client.table.return_value.select.return_value
        query.eq.return_value = query
        query.maybe_single.return_value.execute.side_effect = lambda: SimpleNamespace(
            data={"status": "cancelling" if requested else "running"})
        events = [event async for event in stream_with_cancellation(Backend(), config(client))]
        assert stopped
        assert '"cancelled"' in events[-1]
        assert len(events) == 2

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_an_already_cancelled_run_never_starts_the_backend():
    client = MagicMock()
    query = client.table.return_value.select.return_value
    query.eq.return_value = query
    query.maybe_single.return_value.execute.return_value = SimpleNamespace(data={"status": "cancelling"})
    backend = MagicMock()

    async def exercise():
        return [event async for event in stream_with_cancellation(backend, config(client))]

    assert '"cancelled"' in asyncio.run(exercise())[0]
    backend.stream_logs.assert_not_called()


def test_cloud_run_cancel_targets_only_its_recorded_execution(monkeypatch):
    from unittest.mock import AsyncMock

    from charm.runner.backend import cloud_run

    client = MagicMock()
    operation = MagicMock()
    operation.result = AsyncMock()
    client.cancel_execution = AsyncMock(return_value=operation)
    monkeypatch.setattr(cloud_run.run_v2, "ExecutionsAsyncClient", lambda: client)
    backend = object.__new__(cloud_run.CloudRunBackend)
    backend._executions = {"run-one": "projects/test/locations/region/jobs/job/executions/exact-run"}

    async def exercise():
        assert not await backend.cancel("another-run")
        assert await backend.cancel("run-one")
    asyncio.run(exercise())
    client.cancel_execution.assert_awaited_once_with(name=backend._executions["run-one"])
    operation.result.assert_awaited_once_with(timeout=30)


def test_fly_daemon_cancel_requires_auth_and_stops_only_the_owned_job():
    import base64
    import io
    import json
    import os
    import signal
    import subprocess
    import sys

    from charm.runner.backend.fly_io import FlyIoBackend

    source = base64.b64decode(FlyIoBackend()._generate_bootstrap_script()).decode().split("'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]
    namespace = {}
    exec(source.split('print("[Charm Daemon] Listening', 1)[0], namespace)
    namespace["SECRET"] = "test-internal"
    owned = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"], start_new_session=True)
    other = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"], start_new_session=True)
    namespace["REGISTERED"].add("run-one")
    namespace["ACTIVE"]["run-one"] = owned

    def cancel(run_id, secret):
        handler = object.__new__(namespace["H"])
        handler.path = "/cancel"
        payload = json.dumps({"run_id": run_id}).encode()
        handler.headers = {"Content-Length": len(payload), "X-Daemon-Secret": secret}
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        handler.do_POST()
        return handler.send_response.call_args.args[0], handler.wfile.getvalue()
    try:
        assert cancel("run-one", "wrong")[0] == 401
        assert owned.poll() is None
        assert cancel("another-run", "test-internal")[0] == 404
        status, body = cancel("run-one", "test-internal")
        assert status == 200 and json.loads(body)["status"] == "cancelled"
        assert owned.poll() is not None
        assert other.poll() is None
    finally:
        for process in (owned, other):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def test_mcp_manifest_requires_explicit_tools_and_rejects_retired_token_mode():
    import pytest
    from pydantic import ValidationError

    from charm.contracts.uac import AuthConfig

    assert AuthConfig(mode="mcp", providers=[{"name": "github", "tools": ["get-repository"]}]).mode == "mcp"
    assert AuthConfig(mode="mcp", providers=[{"name": "github", "tools": ["get-repository"]}]).providers[0].tools == ["get-repository"]
    for value in ({"mode": "mcp", "providers": [{"name": "github"}]},
                  {"mode": "mcp", "providers": [{"name": "github", "scopes": ["repo"], "tools": ["get-repository"]}]},
                  {"providers": [{"name": "google", "scopes": ["openid"]}]},
                  {"providers": [{"name": "github", "tools": ["get-repository"]}]},
                  {"mode": "tokens", "providers": [{"name": "github", "tools": ["get-repository"]}]}):
        with pytest.raises(ValidationError):
            AuthConfig(**value)


def test_observer_remains_on_host_and_cancels_only_own_execution():
    from unittest.mock import AsyncMock

    import pytest

    from charm.runner.backend.cloud_run import CloudRunBackend

    backend = object.__new__(CloudRunBackend)
    backend.project_id = "example"
    backend._executions = {}
    backend.cancel = AsyncMock(return_value=True)
    cfg = config()
    observe = AsyncMock()
    cfg.resource_observer = observe
    assert "resource_observer" not in cfg.model_dump()
    job = "projects/example/locations/us-central1/jobs/chat"
    name = job + "/executions/chat-123"
    for invalid in [job, name + "/other", name.replace("example", "elsewhere")]:
        with pytest.raises(ValueError):
            asyncio.run(backend._record_execution(cfg, job, invalid))
    backend.cancel.assert_not_called()
    observe.assert_not_called()
    observe.side_effect = RuntimeError("unavailable")
    with pytest.raises(RuntimeError):
        asyncio.run(backend._record_execution(cfg, job, name))
    observe.assert_awaited_once_with("gcp", "example", name, None)
    backend.cancel.assert_awaited_once_with(cfg.run_id)
    assert backend._executions == {cfg.run_id: name}
