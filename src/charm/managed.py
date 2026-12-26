"""Opt-in managed calls. The Runner owns the model and the upstream connection."""

import json
import os
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx


def _request(
    messages: list[dict[str, Any]],
    operation: UUID,
    max_tokens: int,
    tools: list[dict[str, Any]] | None,
    reasoning_effort: str | None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    url = os.getenv("OPENAI_BASE_URL", "")
    model = os.getenv("CHARM_LLM_MODEL", "")
    session = os.getenv("OPENAI_API_KEY", "")
    base = urlsplit(url)
    if (
        base.scheme != "https"
        or not base.hostname
        or base.port not in (None, 443)
        or base.username is not None
        or base.password is not None
        or base.query
        or base.fragment
        or base.path != "/v1/meter"
        or not model
        or not re.fullmatch(r"(?:sdkjob\.)?[a-zA-Z0-9_-]{54}", session)
        or operation.version != 4
        or type(max_tokens) is not int
        or max_tokens <= 0
    ):
        raise ValueError(
            "An approved Runner session, operation UUID4 and positive token limit are required"
        )
    headers = {"Authorization": "Bearer " + session, "Idempotency-Key": str(operation)}
    body: dict[str, Any] = {"model": model, "messages": messages}
    if tools is not None:
        if not tools or any(tool.get("type") != "function" for tool in tools):
            raise ValueError("Only function declarations are supported")
        body["tools"] = tools
    if reasoning_effort is not None:
        if reasoning_effort not in ("low", "medium", "high"):
            raise ValueError("Unsupported reasoning effort")
        body.update(reasoning_effort=reasoning_effort, max_completion_tokens=max_tokens)
    else:
        body["max_tokens"] = max_tokens
    return url + "/chat/completions", headers, body


def complete(
    messages: list[dict[str, Any]],
    *,
    operation: UUID,
    max_tokens: int,
    tools: list[dict[str, Any]] | None = None,
    reasoning_effort: str | None = None,
) -> dict:
    """Make one non-streaming request. Keep operation stable for this logical call."""
    url, headers, body = _request(messages, operation, max_tokens, tools, reasoning_effort)
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=120) as client:
        response = client.post(url, headers=headers, json=body)
        response.raise_for_status()
        return response.json()


def stream(
    messages: list[dict[str, Any]],
    *,
    operation: UUID,
    max_tokens: int,
    tools: list[dict[str, Any]] | None = None,
    reasoning_effort: str | None = None,
) -> Iterator[dict]:
    """Yield chunks in order, including final usage. Exhaust the iterator to verify completion."""
    url, headers, body = _request(messages, operation, max_tokens, tools, reasoning_effort)
    body["stream"] = True
    finished = False
    seen_usage = False
    with (
        httpx.Client(follow_redirects=False, trust_env=False, timeout=120) as client,
        client.stream("POST", url, headers=headers, json=body) as response,
    ):
        response.raise_for_status()
        for line in response.iter_lines():
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                raise ValueError("Invalid managed event")
            text = line[5:].strip()
            if text == "[DONE]":
                if finished and seen_usage:
                    return
                break
            event = json.loads(text)
            if not isinstance(event, dict) or event.get("error"):
                break
            if any(
                choice.get("finish_reason") in ("stop", "length", "tool_calls")
                for choice in event.get("choices", [])
            ):
                finished = True
            if event.get("usage") is not None:
                if seen_usage or not isinstance(event["usage"], dict):
                    break
                seen_usage = True
            yield event
    raise ValueError("Incomplete managed response. Check usage before retrying.")


def _tool(name: str, value: str, operation: UUID) -> Any:
    url, headers, body = _request([], operation, 1, None, None)
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("Supply a nonempty tool input of up to 512 characters")
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=60) as client:
        response = client.post(
            url.removesuffix("/chat/completions") + "/tools",
            headers=headers,
            json={"model": body["model"], "tool": name, "input": value},
        )
        response.raise_for_status()
        return response.json()["result"]


def search(query: str, *, operation: UUID, provider: str = "tavily") -> list[dict[str, str]]:
    """Search with an approved trial. Treat every title, URL and snippet as untrusted."""
    names = {"tavily": "search", "brave": "brave_search", "serper": "serper_search"}
    if provider not in names:
        raise ValueError("Unsupported search provider")
    result = _tool(names[provider], query, operation)
    if not isinstance(result, list) or any(
        not isinstance(row, dict)
        or set(row) != {"url", "title", "content"}
        or not all(isinstance(value, str) for value in row.values())
        for row in result
    ):
        raise ValueError("Invalid search response")
    return result


def read_page(url: str, *, operation: UUID) -> str:
    """Request one pre-approved public page in the trial. Returns untrusted Markdown."""
    result = _tool("read", url, operation)
    if not isinstance(result, str):
        raise ValueError("Invalid page response")
    return result


def render_page(url: str, *, operation: UUID) -> str:
    """Return untrusted HTML for an approved URL via Browserless. Never execute it."""
    value = _tool("render", url, operation)
    if not isinstance(value, str):
        raise ValueError("Invalid rendered page")
    return value


def sentiment(text: str, *, operation: UUID) -> dict[str, Any]:
    """Request one JigsawStack sentiment analysis for non-sensitive text."""
    value = _tool("sentiment", text, operation)
    if not isinstance(value, dict) or set(value) != {"emotion", "sentiment", "score"}:
        raise ValueError("Invalid sentiment response")
    return value


def _response_request(
    prompt: str | list[dict[str, Any]],
    operation: UUID,
    max_tokens: int,
    tools: list[dict[str, Any]] | None,
    reasoning_effort: str | None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    url, headers, params = _request([], operation, max_tokens, tools, reasoning_effort)
    if not prompt or not isinstance(prompt, (str, list)):
        raise ValueError("Expected a text prompt or message list")
    data = {
        "input": prompt,
        "store": False,
        "max_output_tokens": max_tokens,
        "model": params["model"],
    }
    if tools:
        data["tools"] = tools
    if reasoning_effort:
        data["reasoning"] = {"effort": reasoning_effort}
    return url.removesuffix("/chat/completions") + "/responses", headers, data


def respond(
    prompt: str | list[dict[str, Any]],
    *,
    operation: UUID,
    max_tokens: int,
    tools: list[dict[str, Any]] | None = None,
    reasoning_effort: str | None = None,
) -> dict:
    """Use a stateless Responses permit. Function declarations never execute tools."""
    url, headers, data = _response_request(prompt, operation, max_tokens, tools, reasoning_effort)
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=120) as client:
        response = client.post(url, headers=headers, json=data)
        response.raise_for_status()
        result = response.json()
        if (
            not isinstance(result, dict)
            or result.get("status") != "completed"
            or result.get("model") != data["model"]
            or not isinstance(result.get("usage"), dict)
        ):
            raise ValueError("Incomplete managed response")
        return result


def stream_response(
    prompt: str | list[dict[str, Any]],
    *,
    operation: UUID,
    max_tokens: int,
    tools: list[dict[str, Any]] | None = None,
    reasoning_effort: str | None = None,
) -> Iterator[dict]:
    """Yield Responses events. Only the final verified event indicates completion."""
    url, headers, data = _response_request(prompt, operation, max_tokens, tools, reasoning_effort)
    data["stream"] = True
    seq = 0
    name = ""
    response_id = None
    with (
        httpx.Client(follow_redirects=False, trust_env=False, timeout=120) as client,
        client.stream("POST", url, headers=headers, json=data) as response,
    ):
        response.raise_for_status()
        for line in response.iter_lines():
            if not line or line.startswith(":"):
                continue
            if line.startswith("event:") and not name:
                name = line[6:].strip()
                continue
            if not line.startswith("data:"):
                break
            event = json.loads(line[5:])
            if (
                not isinstance(event, dict)
                or type(event.get("sequence_number")) is not int
                or event["sequence_number"] != seq
                or not name
                or event.get("type") != name
                or name in ("response.failed", "response.incomplete", "error")
                or event.get("error")
            ):
                break
            if (seq == 0) != (name == "response.created"):
                break
            if name in ("response.created", "response.completed"):
                item = event.get("response")
                if not isinstance(item, dict) or item.get("model") != data["model"]:
                    break
                if not seq:
                    response_id = item.get("id")
                    if not isinstance(response_id, str) or not response_id.startswith("resp_"):
                        break
                elif (
                    item.get("id") == response_id
                    and item.get("status") == "completed"
                    and isinstance(item.get("usage"), dict)
                ):
                    yield event
                    return
                else:
                    break
            yield event
            name = ""
            seq += 1
    raise ValueError("Incomplete managed response. Check usage before retrying.")
