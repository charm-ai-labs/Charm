import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from charm.runner.backend.fly_api_client import FlyApiClient
from charm.runner.backend.fly_io import FlyIoBackend


def test_tokens_are_per_job_and_removed_from_existing_machine_configs():
    async def exercise():
        api = FlyApiClient("test-admin", "test-app")
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(return_value={"id": "machine"})
        config = SimpleNamespace(agent_id="agent", run_id="test-run", image="image", input_payload={}, timeout_seconds=10,
                                 env_vars={"SLACK_ACCESS_TOKEN": "job-one", "NANGO_SECRET_KEY": "server-only",
                                           "CHARM_USER_ID": "alice", "CHARM_NANGO_SESSION_TOKEN": "run-session",
                                           "CHARM_NANGO_MCP_URL": "https://api.nango.dev/session/run/mcp", "NANGO_API_KEY": "server-only"})
        await api.create_machine(session, config, None, "bootstrap")
        persistent = session.post.call_args.kwargs["json"]["config"]["env"]
        assert "SLACK_ACCESS_TOKEN" not in persistent and "NANGO_SECRET_KEY" not in persistent
        assert "CHARM_NANGO_SESSION_TOKEN" not in persistent and "CHARM_NANGO_MCP_URL" not in persistent
        assert "NANGO_API_KEY" not in persistent
        assert persistent["CHARM_AGENT_ID"] == config.agent_id
        legacy = {"env": {**config.env_vars, "CHARM_AGENT_ID": config.agent_id}, "image": "image"}
        api.get_machine = AsyncMock(return_value={"config": legacy})
        assert await api.update_machine_bootstrap(session, "machine", {}, "bootstrap")
        assert session.post.call_args.kwargs["json"]["config"]["env"] == persistent
        config.env_vars["CHARM_INTERNAL_SECRET"] = "per-workspace"
        legacy["env"]["CHARM_INTERNAL_SECRET"] = "obsolete"
        assert await api.update_machine_bootstrap(session, "machine", {"RUNNER_DAEMON_SECRET":"per-workspace"}, "bootstrap")
        rotated = session.post.call_args.kwargs["json"]["config"]["env"]
        assert "CHARM_INTERNAL_SECRET" not in rotated and rotated["RUNNER_DAEMON_SECRET"] == "per-workspace"
        async def events():
            yield b'data: {"type":"final"}\n\n'
        response.content.iter_any = MagicMock(side_effect=events)
        backend = FlyIoBackend()
        for token in ("job-one", "job-two", None):
            if token:
                config.env_vars["SLACK_ACCESS_TOKEN"] = token
            else:
                del config.env_vars["SLACK_ACCESS_TOKEN"]
            events_seen = [event async for event in backend._dispatch_job(session, "machine", config)]
            assert len(events_seen) == 1 and '"final"' in events_seen[0]
            env = session.post.call_args.kwargs["json"]["env"]
            assert env.get("SLACK_ACCESS_TOKEN") == token
            assert "CHARM_INTERNAL_SECRET" not in env
            assert "NANGO_SECRET_KEY" not in env
            assert env["CHARM_NANGO_SESSION_TOKEN"] == "run-session"
            assert "NANGO_API_KEY" not in env
    asyncio.run(exercise())
