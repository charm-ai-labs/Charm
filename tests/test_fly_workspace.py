import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from charm.runner.backend.fly_io import FlyIoBackend


def workspace(monkeypatch):
    monkeypatch.setenv("FLY_API_TOKEN", "test-only")
    monkeypatch.setenv("FLY_APP_NAME", "example")
    backend = FlyIoBackend()
    machine = {"id": "vm", "state": "stopped", "config": {
        "env": {"CHARM_AGENT_ID": "a", "CHARM_USER_ID": "u"},
        "mounts": [{"path": "/workspace", "volume": "disk"}],
    }}
    backend.api = AsyncMock()
    backend.api.get_machine.return_value = machine
    backend._load_daemon_record = MagicMock(return_value=("vm", "disk", "running"))
    return backend, machine


@pytest.mark.parametrize("change", ["machine", "user", "agent", "volume", "path", "extra", "unavailable"])
def test_mismatch_prevents_control_and_dispatch(monkeypatch, change):
    backend, machine = workspace(monkeypatch)
    config = machine["config"]
    if change == "machine":
        machine["id"] = "replaced"
    elif change == "user":
        config["env"]["CHARM_USER_ID"] = "another"
    elif change == "agent":
        del config["env"]["CHARM_AGENT_ID"]
    elif change == "volume":
        config["mounts"][0]["volume"] = "other"
    elif change == "path":
        config["mounts"][0]["path"] = "/elsewhere"
    elif change == "extra":
        config["mounts"].append({})
    else:
        backend.api.get_machine.return_value = None
    client = MagicMock()

    async def run():
        for action in ("pause", "restart", "terminate"):
            result = await backend.control_machine(client, "a", "u", action)
            assert result["success"] is False
        run_config = SimpleNamespace(agent_id="a", env_vars={"CHARM_USER_ID": "u"}, supabase_client=client)
        events = [event async for event in backend.stream_logs(run_config)]
        assert "needs reconciliation" in events[-1]

    asyncio.run(run())
    client.table.assert_not_called()
    for method in ("create_machine", "create_volume", "start_machine", "stop_machine", "delete_machine", "delete_volume"):
        getattr(backend.api, method).assert_not_called()


def test_pause_requires_confirmation_and_current_record(monkeypatch):
    backend, machine = workspace(monkeypatch)
    machine["state"] = "started"
    client = MagicMock()
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    api = backend.api
    api.get_machine_state.return_value = "stopping"
    api.stop_machine.return_value = True
    for expected in ("old", "vm"):
        assert not asyncio.run(backend.control_machine(client, "a", "u", "pause", expected_machine_id=expected))["success"]
    api.stop_machine.assert_awaited_once()
    client.table.assert_not_called()
    api.get_machine_state.return_value = "stopped"
    query = client.table.return_value.update.return_value
    query.eq.return_value = query
    query.execute.return_value.data = [{"status": "stopped"}]
    assert asyncio.run(backend.control_machine(client, "a", "u", "pause", expected_machine_id="vm"))["success"]
    query.eq.assert_any_call("fly_volume_id", "disk")
    query.eq.assert_any_call("status", "running")
    query.execute.return_value.data = []
    assert not asyncio.run(backend.control_machine(client, "a", "u", "pause", expected_machine_id="vm"))["success"]


def test_volume_cleanup_failure_keeps_tracking_row(monkeypatch):
    backend, _ = workspace(monkeypatch)
    backend.api.delete_machine.return_value = True
    backend.api.delete_volume.return_value = False
    client = MagicMock()
    assert not asyncio.run(backend.control_machine(client, "a", "u", "terminate"))["success"]
    client.table.assert_not_called()


def test_lookup_failure_does_not_provision(monkeypatch):
    backend, _ = workspace(monkeypatch)
    del backend._load_daemon_record
    client = MagicMock()
    client.table.side_effect = TimeoutError()

    async def run():
        config = SimpleNamespace(agent_id="a", env_vars={"CHARM_USER_ID": "u"}, supabase_client=client)
        return [event async for event in backend.stream_logs(config)]

    assert "verify daemon record" in asyncio.run(run())[-1]
    backend.api.create_volume.assert_not_called()


@pytest.mark.parametrize("state", ["missing", "stopped", "changed", "started"])
def test_restart_must_confirm_current_workspace(monkeypatch, state):
    backend, machine = workspace(monkeypatch)
    client = MagicMock()
    after = dict(machine, state="started")
    if state == "missing":
        after = None
    elif state == "changed":
        after["id"] = "replacement"
    elif state == "stopped":
        after["state"] = state
    backend.api.get_machine.side_effect = [machine, after]
    backend._bring_machine_to_started = AsyncMock(return_value=(True, ""))
    result = asyncio.run(backend.control_machine(client, "a", "u", "restart"))
    assert result["success"] is (state == "started")
    assert client.table.called is (state == "started")


def test_automatic_start_does_not_restart_concurrently_started_machine(monkeypatch):
    backend, machine = workspace(monkeypatch)
    machine["state"] = "started"
    result = asyncio.run(backend.control_machine(MagicMock(), "a", "u", "restart", expected_machine_id="vm"))
    assert result["success"]
    backend.api.restart_machine.assert_not_awaited()


def test_manual_restart_waits_before_claiming_success(monkeypatch):
    backend, machine = workspace(monkeypatch)
    machine["state"] = "started"
    backend.api.restart_machine.return_value = True
    backend._wait_for_started = AsyncMock(return_value=False)
    client = MagicMock()
    assert not asyncio.run(backend.control_machine(client, "a", "u", "restart"))["success"]
    client.table.assert_not_called()


@pytest.mark.parametrize("status", ["paused", "unknown", "stopped", "running"])
def test_dispatch_checks_pause_and_observer_before_work(monkeypatch, status):
    backend, machine = workspace(monkeypatch)
    machine["state"] = "started"
    machine["config"]["env"]["CHARM_BOOTSTRAP_SCRIPT"] = backend._generate_bootstrap_script()
    backend._load_daemon_record.return_value = ("vm", "disk", status)
    backend._wait_for_health = AsyncMock(return_value=True)
    backend._dispatch_job = MagicMock()
    client = MagicMock()
    query = client.table.return_value.update.return_value
    query.eq.return_value = query
    query.execute.return_value.data = []
    observer = AsyncMock(side_effect=RuntimeError("private-provider-data"))
    cfg = SimpleNamespace(agent_id="a", image=None, env_vars={"CHARM_USER_ID": "u"},
                          supabase_client=client, resource_observer=observer)

    async def run():
        return [event async for event in backend.stream_logs(cfg)]

    events = asyncio.run(run())
    assert "private-provider-data" not in str(events)
    backend._dispatch_job.assert_not_called()
    if status == "running":
        observer.assert_awaited_once_with("fly", "example", "vm", "disk")
    elif status == "stopped":
        query.eq.assert_any_call("status", "stopped")
        observer.assert_not_called()
    else:
        backend.api.get_machine.assert_not_called()
        observer.assert_not_called()


@pytest.mark.parametrize("change", ["paused", "disk", "machine", "unknown", "unchanged"])
def test_recheck_assignment_after_observation(monkeypatch, change):
    backend, machine = workspace(monkeypatch)
    machine["state"] = "started"
    machine["config"]["env"]["CHARM_BOOTSTRAP_SCRIPT"] = backend._generate_bootstrap_script()
    backend._wait_for_health = AsyncMock(return_value=True)

    async def observe(*args):
        if change == "unknown":
            backend._load_daemon_record.side_effect = RuntimeError("private-record")
        else:
            backend._load_daemon_record.return_value = (
                "new" if change == "machine" else "vm", "new" if change == "disk" else "disk",
                "paused" if change == "paused" else "running",
            )

    async def dispatch(*args):
        yield "sent"

    backend._dispatch_job = MagicMock(side_effect=dispatch)
    cfg = SimpleNamespace(agent_id="a", image=None, env_vars={"CHARM_USER_ID": "u"},
                          supabase_client=MagicMock(), resource_observer=observe)

    async def run():
        return [event async for event in backend.stream_logs(cfg)]

    events = asyncio.run(run())
    assert "private-record" not in str(events)
    assert backend._dispatch_job.call_count == int(change == "unchanged")
    assert ("sent" in events) == (change == "unchanged")


def test_stale_pinned_image_never_started(monkeypatch):
    backend, machine = workspace(monkeypatch)
    machine["image_ref"] = {"digest": "sha256:" + "b" * 64}
    backend._bring_machine_to_started = AsyncMock()
    cfg = SimpleNamespace(agent_id="a", image="app@sha256:" + "a" * 64, env_vars={"CHARM_USER_ID": "u"},
                          supabase_client=MagicMock(), resource_observer=AsyncMock())

    async def run():
        return [event async for event in backend.stream_logs(cfg)]

    assert "verified release" in str(asyncio.run(run()))
    backend._bring_machine_to_started.assert_not_awaited()
    cfg.resource_observer.assert_not_called()
