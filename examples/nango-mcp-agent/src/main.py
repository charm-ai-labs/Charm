"""A read-only example: runtime credentials are a scoped, short-lived MCP session."""

import asyncio
import os
import re


async def check_repository(repository: str) -> str:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Enter a repository as owner/repository.")
    url = os.environ.get("CHARM_NANGO_MCP_URL")
    token = os.environ.get("CHARM_NANGO_SESSION_TOKEN")
    if not url or not token:
        raise RuntimeError("Run this Agent through a Runner configured for managed MCP integrations.")
    owner, repo = repository.split("/", 1)
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx.Timeout(20, read=90)) as http:
        async with streamable_http_client(url, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                available = await session.list_tools()
                # Read the actual tool definitions each run; only one provider tool is allowed here.
                tools = [tool for tool in available.tools if tool.name.startswith("github__")]
                if len(tools) != 1:
                    raise RuntimeError("The declared GitHub tool is unavailable. Please reconnect and try again.")
                result = await session.call_tool(tools[0].name, arguments={
                    "input": {"owner": owner, "repo": repo},
                    "goal": "Check that a repository can be read through the connected account.",
                    "intent": "Read repository details without modifying it.",
                })
                if result.isError:
                    raise RuntimeError("GitHub could not read this repository. Check its name and your account access.")
    return f"GitHub is connected. Successfully read **{repository}**.\n\n[Open repository](https://github.com/{repository})"


class Agent:
    def invoke(self, inputs: dict, **_) -> str:
        repository = str(inputs.get("repository") or "nangohq/nango").strip()
        # Store presents this check as chat: greetings should still perform a real check.
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            repository = "nangohq/nango"
        return asyncio.run(check_repository(repository))


agent = Agent()
