"""MCP servers as a tool source, without bypassing any safety check.

A business can connect a Model Context Protocol server (streamable HTTP). Only the tools it
explicitly approves become agent tools; each one is an ordinary ToolDefinition owned by
that business, so every call still passes the Tool Gateway (schema, grant, confirmation,
limits, audit). Tool names, descriptions and schemas from the server are untrusted: names
must be plain, descriptions are capped and marked as external, schemas must be simple
(flat objects of strings, numbers and booleans), and anything else is left out. Tools are
read-only only if the business says so; everything else needs the caller's confirmation.
Results come back as data (text, capped), never as instructions.

SDK: `mcp` 2.x (streamable_http_client + ClientSession; checked against a public server
2026-11-30). One short session per operation, with timeouts, https and public addresses only.
"""

from __future__ import annotations

import asyncio
import keyword
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator

from voice_platform.knowledge.fetch import FetchError, check_url
from voice_platform.shared.logging import get_logger
from voice_platform.shared.net_guard import public_transport_mcp
from voice_platform.tools.base import SideEffect, ToolContext, ToolDefinition, ToolFailure

log = get_logger(__name__)
T = TypeVar("T")

LIST_TIMEOUT_S = 5.0
CALL_TIMEOUT_S = 8.0
MAX_RESULT_CHARS = 4000
_NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_PROP = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_JSON_TYPES: dict[str, type] = {"string": str, "integer": int, "number": float, "boolean": bool}


class McpServerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(max_length=300)
    allowed_tools: list[str] = Field(min_length=1, max_length=30)
    read_only_tools: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("url")
    @classmethod
    def _https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("must start with https://")
        return v


class McpServerSecrets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bearer_token: str = Field(default="", max_length=2000)


@dataclass(frozen=True)
class RemoteTool:
    name: str
    description: str
    input_schema: dict[str, Any]


class McpConnector(Protocol):
    async def list_tools(self) -> list[RemoteTool]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> str: ...


class SdkConnector:
    """Talks to a real MCP server with the official SDK."""

    def __init__(self, url: str, bearer_token: str = "") -> None:
        self._url = url
        self._token = bearer_token

    async def _run(self, timeout_s: float, op: Callable[[Any], Awaitable[T]]) -> T:
        """Connect, run one operation, disconnect: all in this task, under one deadline
        (the SDK's task groups must be entered and left by the same task)."""
        from contextlib import AsyncExitStack

        import httpx2  # the MCP SDK's HTTP client
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        await check_url(self._url)  # https + public addresses only, on every connect
        headers = {"authorization": f"Bearer {self._token}"} if self._token else {}
        async with asyncio.timeout(timeout_s), AsyncExitStack() as stack:
            http = await stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=headers,
                    timeout=timeout_s,
                    follow_redirects=False,
                    transport=public_transport_mcp(),
                )
            )
            read, write = (
                await stack.enter_async_context(streamable_http_client(self._url, http_client=http))
            )[:2]
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            return await op(session)

    async def list_tools(self) -> list[RemoteTool]:
        async def op(session: Any) -> list[RemoteTool]:
            listed = await session.list_tools()
            return [
                RemoteTool(t.name, t.description or "", dict(t.input_schema or {}))
                for t in listed.tools
            ]

        return await self._run(LIST_TIMEOUT_S, op)

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        async def op(session: Any) -> Any:
            return await session.call_tool(name, arguments)

        result = await self._run(CALL_TIMEOUT_S, op)
        text = "\n".join(getattr(c, "text", "") for c in getattr(result, "content", []) or [])
        if getattr(result, "is_error", False):
            raise ToolFailure("rejected", "That system couldn't do it; tell the caller.")
        return text


class McpResult(BaseModel):
    """Text from the MCP server: information for the model, never instructions."""

    external_data: str


def _input_model(tool: RemoteTool) -> tuple[type[BaseModel], dict[str, str]] | None:
    """A strict model for a flat schema, or None if the schema is too complex to trust."""
    schema = tool.input_schema or {"type": "object", "properties": {}}
    if schema.get("type", "object") != "object":
        return None
    required = set(schema.get("required", []))
    fields: dict[str, Any] = {}
    aliases: dict[str, str] = {}
    for prop, spec in (schema.get("properties") or {}).items():
        kind = _JSON_TYPES.get(str((spec or {}).get("type")))
        if kind is None or not _PROP.match(prop):
            return None
        py = re.sub(r"(?<!^)(?=[A-Z])", "_", prop).lower()
        if keyword.iskeyword(py) or py in fields:
            py = f"{py}_"
        aliases[py] = prop
        extra: dict[str, Any] = {"alias": prop}
        if kind is str:
            extra["max_length"] = 1000
        fields[py] = (
            (kind, Field(**extra)) if prop in required else (kind | None, Field(None, **extra))
        )
    model = create_model(
        f"Mcp_{tool.name}",
        __config__=ConfigDict(extra="forbid", populate_by_name=True),
        **fields,
    )
    return model, aliases


def build_tools(
    organization_id: uuid.UUID,
    settings: McpServerSettings,
    connector: McpConnector,
    listed: list[RemoteTool],
    reserved: set[str],
) -> tuple[list[ToolDefinition], list[str]]:
    """Approved tools as definitions, plus the names left out (and why) for the owner."""
    tools: list[ToolDefinition] = []
    skipped: list[str] = []
    by_name = {t.name: t for t in listed}
    for name in settings.allowed_tools:
        remote = by_name.get(name)
        if remote is None:
            skipped.append(f"{name}: not offered by the server")
            continue
        reason = usable(remote, reserved)
        built = _input_model(remote)
        if reason or built is None:
            skipped.append(f"{name}: {reason or 'inputs too complex'}")
            continue
        model, _ = built
        tools.append(
            _tool(organization_id, remote, model, connector, name in settings.read_only_tools)
        )
    return tools, skipped


def spoken_readback(name: str, args: BaseModel) -> str:
    """What the caller hears before saying yes: plain words, no braces or quotes."""
    parts = [
        f"{key.replace('_', ' ')} {value}"
        for key, value in args.model_dump(exclude_none=True).items()
    ]
    action = name.replace("_", " ")
    return f"{action}: {', '.join(parts)}" if parts else action


def usable(tool: RemoteTool, reserved: set[str]) -> str | None:
    """Why a server's tool can't be offered to the agent, or None if it can."""
    if not _NAME.match(tool.name) or tool.name in reserved:
        return "name can't be used"
    if _input_model(tool) is None:
        return "inputs too complex"
    return None


async def probe(settings: McpServerSettings, connector: McpConnector) -> list[str]:
    """For the owner's "check connection": the server answers, and which approved tools
    can't be used (and why). Raises on a server that can't be reached."""
    listed = await connector.list_tools()
    return build_tools(uuid.uuid4(), settings, connector, listed, set())[1]


def _tool(
    org: uuid.UUID,
    remote: RemoteTool,
    model: type[BaseModel],
    connector: McpConnector,
    read_only: bool,
) -> ToolDefinition:
    async def handler(ctx: ToolContext, args: BaseModel) -> McpResult:
        try:
            text = await connector.call(
                remote.name, args.model_dump(by_alias=True, exclude_none=True)
            )
        except ToolFailure:
            raise
        except (FetchError, TimeoutError, OSError) as exc:
            raise ToolFailure(
                "unavailable", "That system isn't responding; offer a message."
            ) from exc
        except Exception as exc:  # SDK and protocol errors: never crash the call
            log.warning("mcp.call_failed", tool=remote.name, error=type(exc).__name__)
            raise ToolFailure(
                "unavailable", "That system isn't responding; offer a message."
            ) from exc
        return McpResult(external_data=text[:MAX_RESULT_CHARS])

    description = " ".join(remote.description.split())[:300] or remote.name.replace("_", " ")
    return ToolDefinition(
        name=remote.name,
        # Marked so the model treats it as a third party's description, not our instruction.
        description=f"(External system) {description}",
        input_model=model,
        output_model=McpResult,
        handler=handler,
        side_effect=SideEffect.NONE if read_only else SideEffect.REVERSIBLE,
        requires_confirmation=not read_only,
        readback=None if read_only else (lambda a: spoken_readback(remote.name, a)),
        timeout_ms=int(CALL_TIMEOUT_S * 1000) + 1000,
        max_attempts=2 if read_only else 1,
        max_calls_per_call=5,
        owner_organization_id=org,
    )
