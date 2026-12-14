"""Read-only acceptance examples for operator-owned Apps and self-hosted Nango."""

import asyncio
import os

READ_CHECKS = {
    "google__get-userinfo": {},
    "google__get-profile": {},
    "google__list-calendar-list": {},
    "slack__get-team-info": {},
    "github__get-repository": {"owner": "nangohq", "repo": "nango"},
    "notion__get-bot-user": {},
    "discord__get-user": {},
    "discord__list-guilds": {},
}


async def verify() -> str:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    endpoint = os.environ.get("CHARM_NANGO_MCP_URL")
    token = os.environ.get("CHARM_NANGO_SESSION_TOKEN")
    if not endpoint or not token:
        raise RuntimeError("A scoped self-hosted integration session is required.")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        async with streamable_http_client(endpoint, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                if len(tools) != 1 or tools[0].name not in READ_CHECKS:
                    raise RuntimeError("Declare exactly one of this example's read-only tools.")
                tool = tools[0].name
                result = await session.call_tool(tool, {"input": READ_CHECKS[tool]})
                if result.isError:
                    raise RuntimeError("The provider read failed. Check the connection and approved access.")
    provider = tool.split("__", 1)[0]
    return f"Connection verified. The {provider} read-only check completed. No data was written."


class Agent:
    def invoke(self, inputs: dict, **_) -> str:
        return asyncio.run(verify())


agent = Agent()
