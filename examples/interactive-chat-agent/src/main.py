"""Multi-turn chat; Google credentials stay behind the scoped platform broker.

Adapted from the MIT-licensed Interactive Chat Agent by John. Each turn rebuilds
its messages from the worker-provided history. The existing managed LLM proxy
continues supplying ChatOpenAI configuration; no provider OAuth token is used.
"""

import asyncio
import json
import os

BASE_SYSTEM_PROMPT = (
    "You are a friendly and helpful assistant. "
    "Be concise and warm and ask clarifying questions if needed."
)


async def google_identity() -> str:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    endpoint = os.environ.get("CHARM_NANGO_MCP_URL")
    token = os.environ.get("CHARM_NANGO_SESSION_TOKEN")
    if not endpoint or not token:
        raise RuntimeError("A scoped Google session is required. Update and connect this Agent in Store.")
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, timeout=30) as http:
        async with streamable_http_client(endpoint, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                result = await session.call_tool("google__get-userinfo", {"input": {}})
                if result.isError:
                    raise RuntimeError("Google profile access could not be verified. Check the connection permissions.")
                text = next((item.text for item in result.content if hasattr(item, "text")), None)
                if not text:
                    raise RuntimeError("Google returned no profile information.")
                data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("email"), str):
        raise RuntimeError("Google did not return the requested account email.")
    name = data.get("name")
    if isinstance(name, str) and name:
        return f"The user signed in with Google as {name} ({data['email']})."
    return f"The user signed in with Google as {data['email']}."


def invoke(inputs: dict) -> dict:
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
    from langchain_openai import ChatOpenAI

    message = (inputs.get("message") or inputs.get("input") or inputs.get("task") or "").strip()
    if not message:
        return {"status": "error", "message": "No message provided."}
    history = inputs.get("history") or []
    identity = asyncio.run(google_identity())
    messages = [SystemMessage(content=f"{BASE_SYSTEM_PROMPT}\n\nContext: {identity}")]
    for entry in history:
        role = (entry.get("role") or "").lower()
        content = entry.get("content") or ""
        if role == "user":
            messages.append(HumanMessage(content=content))
        elif role in ("assistant", "ai"):
            messages.append(AIMessage(content=content))
    messages.append(HumanMessage(content=message))
    # ChatOpenAI reads the managed proxy settings injected by the worker.
    llm = ChatOpenAI(model="gpt-4o-mini", temperature=0.7)
    response = llm.invoke(messages)
    # Do not write account context, conversation content or credentials to logs.
    print(f"[ChatAgent] turns={len(history)} reply_complete=true")
    return {"status": "success", "output": response.content}


class Agent:
    def invoke(self, inputs: dict, **_) -> dict:
        return invoke(inputs)


agent = Agent()
