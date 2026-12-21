"""Opt-in shadow pilot. The Runner owns the model and the upstream connection."""

import os
import re
from urllib.parse import urlsplit
from uuid import UUID

import httpx


def complete(messages: list[dict[str, str]], *, operation: UUID, max_tokens: int) -> dict:
    """Make one non-streaming request. Keep operation stable for this logical call."""
    url = os.getenv("OPENAI_BASE_URL", "")
    model = os.getenv("CHARM_LLM_MODEL", "")
    session = os.getenv("OPENAI_API_KEY", "")
    base = urlsplit(url)
    if (
        base.scheme != "https" or not base.hostname or base.port not in (None, 443)
        or base.username is not None or base.password is not None or base.query or base.fragment
        or base.path != "/v1/meter" or not model or not re.fullmatch(r"[a-zA-Z0-9_-]{54}", session)
        or operation.version != 4 or type(max_tokens) is not int or max_tokens <= 0
    ):
        raise ValueError("An approved Runner session, operation UUID4 and positive token limit are required")
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=120) as client:
        response = client.post(
            url + "/chat/completions",
            headers={"Authorization": "Bearer " + session, "Idempotency-Key": str(operation)},
            json={"model": model, "messages": messages, "max_tokens": max_tokens},
        )
        response.raise_for_status()
        return response.json()
