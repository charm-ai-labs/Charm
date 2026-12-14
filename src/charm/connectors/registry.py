"""Shared connector contract for developer validation and the trusted platform broker."""

import base64
import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

MAX_BYTES = 512_000
IDENTIFIER = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
SAFE_PATTERNS = {
    r"^(?!\.{1,2}$)[A-Za-z0-9_@.:-]{1,255}$",
    r"^[A-Za-z0-9_-]+=*$",
    r"^[A-Za-z0-9_-]{1,255}$",
}


def public_origin(url: str) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if (parsed.scheme != "https" or not host or parsed.username or parsed.password
            or parsed.port not in (None, 443) or parsed.query or parsed.fragment
            or any(c in parsed.netloc for c in "{}\\%") or "." not in host
            or host.endswith((".localhost", ".local", ".internal"))
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or ".." in host):
        raise ValueError("Connector URLs must use a fixed public HTTPS origin.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return "https://" + host
    raise ValueError("Connector URLs cannot use literal IP addresses.")


@dataclass(frozen=True)
class Tool:
    provider: str
    name: str
    description: str
    method: str
    url: str
    scopes: tuple[str, ...]
    properties: dict[str, Any]
    required: tuple[str, ...] = ()
    body: bool = False
    bot: bool = False
    read_only: bool = False
    connector_digest: str = ""
    headers: dict[str, str] | None = None
    body_defaults: dict[str, Any] | None = None
    response_check: dict[str, Any] | None = None

    @property
    def key(self) -> str:
        return f"{self.provider}__{self.name}"

    @property
    def schema(self) -> dict[str, Any]:
        return {"type": "object", "additionalProperties": False, "required": ["input"], "properties": {
            "input": {"type": "object", "additionalProperties": False,
                      "properties": self.properties, "required": list(self.required)},
            "goal": {"type": "string", "maxLength": 1000},
            "intent": {"type": "string", "maxLength": 1000},
        }}

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "provider": self.provider, "description": self.description,
                "scopes": list(self.scopes), "inputSchema": self.schema,
                "readOnly": self.read_only, "bot": self.bot}


@dataclass(frozen=True)
class Connector:
    id: str
    version: str
    display_name: str
    digest: str
    definition: dict[str, Any]
    tools: tuple[Tool, ...]

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "version": self.version, "display_name": self.display_name,
                "digest": self.digest, "has_logo": bool(self.definition.get("logo_png"))}

    def consent(self, tools: list[Tool]) -> tuple[list[str], dict[str, str]]:
        scopes = {scope for tool in tools for scope in tool.scopes}
        params = dict(self.definition["oauth"].get("authorization_params", {}))
        if any(tool.bot for tool in tools):
            scopes.add("bot")
            params["permissions"] = "68608"
        return sorted(scopes), params

    def logo(self) -> bytes | None:
        value = self.definition.get("logo_png")
        return base64.b64decode(value, validate=True) if value else None

    def expand_scopes(self, scopes: list[str]) -> set[str]:
        available = set(scopes)
        implications = self.definition["oauth"].get("scope_implications", {})
        for _ in range(len(implications) + 1):
            expanded = available | {scope for key in available for scope in implications.get(key, [])}
            if expanded == available:
                break
            available = expanded
        return available


@dataclass(frozen=True)
class ConnectorRegistry:
    connectors: dict[str, Connector]
    tools: dict[str, Tool]


def _inspect(value: Any, depth: int = 0) -> None:
    if depth > 24:
        raise ValueError("Connector definition is too deeply nested.")
    if isinstance(value, dict):
        if any(key in value for key in ("$ref", "$dynamicRef", "$recursiveRef")):
            raise ValueError("Connector schemas cannot resolve external or recursive references.")
        if "pattern" in value and value["pattern"] not in SAFE_PATTERNS:
            raise ValueError("Connector schemas support reviewed patterns only; use bounds, enum or const.")
        if value.get("type") == "string" and not (
            isinstance(value.get("maxLength"), int) and 0 < value["maxLength"] <= 100_000
        ) and "enum" not in value and "const" not in value:
            raise ValueError("Connector string arguments require bounded maxLength.")
        if value.get("type") == "array" and not (isinstance(value.get("maxItems"), int) and 0 <= value["maxItems"] <= 1000):
            raise ValueError("Connector arrays require bounded maxItems.")
        if value.get("type") == "object" and value.get("additionalProperties") is not False:
            raise ValueError("Connector objects must reject undeclared fields.")
        for child in value.values():
            _inspect(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _inspect(child, depth + 1)


def load_connector(source: Path | str) -> Connector:
    path = Path(source)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("Connector must be a bounded regular JSON file, not a symlink.")
    return parse_connector(path.read_bytes())


def parse_connector(raw: bytes) -> Connector:
    if len(raw) > MAX_BYTES:
        raise ValueError("Connector file is too large.")
    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate connector field.")
            result[key] = value
        return result
    def invalid_constant(_):
        raise ValueError("Connector JSON must not contain nonfinite numbers.")
    definition = json.loads(raw, object_pairs_hook=no_duplicates, parse_constant=invalid_constant)
    schema = json.loads(files("charm.connectors").joinpath("connector.schema.json").read_text())
    errors = list(Draft202012Validator(schema).iter_errors(definition))
    if errors:
        # Do not echo arbitrary package values (which might accidentally contain a secret).
        raise ValueError("Invalid connector definition at " + ".".join(map(str, errors[0].absolute_path)))
    _inspect(definition)
    origins = set(definition["origins"])
    if any(public_origin(origin) != origin for origin in origins):
        raise ValueError("Allowed origins must contain only scheme and hostname.")
    headers = definition.get("headers", {})
    if any(not re.fullmatch(r"accept|content-type|[a-z][a-z0-9-]*version", name, re.IGNORECASE) for name in headers):
        raise ValueError("Only reviewed public API-version headers are supported.")
    oauth = definition["oauth"]
    if any(key.lower() in {"state", "redirect_uri", "client_id", "client_secret", "scope", "code_challenge", "code_challenge_method"}
           for key in oauth.get("authorization_params", {})):
        raise ValueError("Connector parameters cannot override OAuth security fields.")
    template = oauth.get("template")
    if template:
        public_origin(template["authorization_url"])
        public_origin(template["token_url"])
        if template.get("refresh_url"):
            public_origin(template["refresh_url"])
    logo = definition.get("logo_png")
    if logo:
        image = base64.b64decode(logo, validate=True)
        if (len(image) > 100_000 or image[:8] != b"\x89PNG\r\n\x1a\n" or image[12:16] != b"IHDR"
                or not 0 < int.from_bytes(image[16:20], "big") <= 512
                or not 0 < int.from_bytes(image[20:24], "big") <= 512):
            raise ValueError("Connector logo must be a bounded PNG of at most 512px per edge.")
    digest = hashlib.sha256(json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    tools = []
    names = set()
    for item in definition["tools"]:
        if item["name"] in names:
            raise ValueError("Duplicate connector tool name.")
        names.add(item["name"])
        if public_origin(item["url"]) not in origins:
            raise ValueError("Tool URL is outside the connector's reviewed origins.")
        placeholders = re.findall(r"\{([A-Za-z][A-Za-z0-9_]*)\}", urlsplit(item["url"]).path)
        if "{" in re.sub(r"\{[A-Za-z][A-Za-z0-9_]*\}", "", item["url"]) or "}" in re.sub(r"\{[A-Za-z][A-Za-z0-9_]*\}", "", item["url"]):
            raise ValueError("Invalid tool URL template.")
        if any(name not in item.get("required", []) or item["properties"].get(name, {}).get("type") != "string" for name in placeholders):
            raise ValueError("Path placeholders must reference required string arguments.")
        if not set(item.get("required", [])).issubset(item["properties"]):
            raise ValueError("Required tool arguments must be defined.")
        if item.get("bot") and (definition["id"] != "discord" or origins != {"https://discord.com"} or oauth["provider"] != "discord"):
            raise ValueError("The Discord installation policy cannot be used by another connector.")
        if set(item.get("body_defaults", {})) & set(item["properties"]):
            raise ValueError("Static request fields cannot overlap Agent-controlled inputs.")
        tool = Tool(provider=definition["id"], connector_digest=digest, headers=headers,
                    response_check=definition.get("response_check"),
                    **{**item, "scopes": tuple(item["scopes"]), "required": tuple(item.get("required", []))})
        Draft202012Validator.check_schema(tool.schema)
        tools.append(tool)
    return Connector(definition["id"], definition["version"], definition["display_name"], digest, definition, tuple(tools))


def load_registry(directory: Path | None = None) -> ConnectorRegistry:
    """Load bundled examples plus explicitly installed operator-reviewed packages."""
    connectors = {}
    for source in sorted(files("charm.connectors").joinpath("builtin").iterdir(), key=lambda p: p.name):
        if source.name.endswith(".json"):
            connector = parse_connector(source.read_bytes())
            connectors[connector.id] = connector
    if directory is not None:
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Connector directory must be an explicit regular directory.")
        sources = sorted(directory.iterdir())
        if len(sources) > 100:
            raise ValueError("Too many installed connector files.")
        for source in sources:
            if source.suffix != ".json":
                continue
            connector = load_connector(source)
            if connector.id in connectors:
                raise ValueError("Installed connector ID conflicts with another connector.")
            connectors[connector.id] = connector
    return ConnectorRegistry(connectors, {t.key: t for c in connectors.values() for t in c.tools})
