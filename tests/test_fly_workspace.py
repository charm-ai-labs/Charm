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
