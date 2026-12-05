"""A business's own system as agent tools ("custom API" integration).

The business describes a few actions (name, description, parameters, whether it changes
anything) and the URL of their system. Each action becomes a tool that only their agents
can use, and still goes through every Tool Gateway check (schema, grant, confirmation for
changes, limits, audit). Calls are POSTed as JSON, signed so their system can tell the
request is genuine:

    X-Voice-Timestamp: <unix seconds>
    X-Voice-Signature: sha256=<hex HMAC-SHA256 of "<timestamp>.<body>" with the signing secret>

Safety: https only, public addresses only (checked on every call, no redirects followed),
5-second timeout, 64 KB response cap, response returned to the model as untrusted data.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import uuid
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator

from voice_platform.knowledge.fetch import FetchError, check_url
from voice_platform.shared.net_guard import public_transport
from voice_platform.tools.base import SideEffect, ToolContext, ToolDefinition, ToolFailure

MAX_RESPONSE_BYTES = 64 * 1024
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
_PARAM = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CustomParam(_Strict):
    name: str
    type: Literal["string", "integer", "number", "boolean"] = "string"
    description: str = Field(default="", max_length=200)
    required: bool = True

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _PARAM.match(v):
            raise ValueError("parameter names are lowercase letters, digits and _")
        return v


class CustomAction(_Strict):
    name: str
    description: str = Field(min_length=10, max_length=400)
    path: str = Field(default="", max_length=200, pattern=r"^(/[A-Za-z0-9._~-]*)*$")
    parameters: list[CustomParam] = Field(default_factory=list, max_length=12)
    changes_data: bool = False  # True: the caller must confirm before it runs
    readback: str = Field(default="", max_length=200)  # e.g. "order {item} for {name}"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _TOOL_NAME.match(v):
            raise ValueError("action names are 3-41 lowercase letters, digits and _")
        return v


class CustomApiSettings(_Strict):
    base_url: str = Field(max_length=300)
    actions: list[CustomAction] = Field(min_length=1, max_length=20)

    @field_validator("base_url")
    @classmethod
    def _https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("must start with https://")
        return v.rstrip("/")

    @field_validator("actions")
    @classmethod
    def _unique(cls, v: list[CustomAction]) -> list[CustomAction]:
        names = [a.name for a in v]
        if len(set(names)) != len(names):
            raise ValueError("action names must be unique")
        return v


class CustomApiSecrets(_Strict):
    signing_secret: str = Field(min_length=16, max_length=200)


class CustomResult(BaseModel):
    """What their system answered. Passed to the model as data, never as instructions."""

    data: Any


def sign(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


_TYPES: dict[str, type] = {"string": str, "integer": int, "number": float, "boolean": bool}


def _input_model(action: CustomAction) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for p in action.parameters:
        kind = _TYPES[p.type]
        extra: dict[str, Any] = {"description": p.description} if p.description else {}
        if kind is str:
            extra["max_length"] = 500
        fields[p.name] = (
            (kind, Field(**extra)) if p.required else (kind | None, Field(None, **extra))
        )
    return create_model(f"Custom_{action.name}", __config__=ConfigDict(extra="forbid"), **fields)


def build_tools(
    organization_id: uuid.UUID,
    settings: CustomApiSettings,
    secrets: CustomApiSecrets,
    reserved: set[str],
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[ToolDefinition]:
    tools = []
    for action in settings.actions:
        if action.name in reserved:  # can't shadow a platform tool
            continue
        tools.append(_tool(organization_id, settings.base_url, action, secrets, transport))
    return tools


def _tool(
    org: uuid.UUID,
    base_url: str,
    action: CustomAction,
    secrets: CustomApiSecrets,
    transport: httpx.AsyncBaseTransport | None,
) -> ToolDefinition:
    url = base_url + action.path

    async def handler(ctx: ToolContext, args: BaseModel) -> CustomResult:
        try:
            await check_url(url)
        except FetchError as exc:
            raise ToolFailure("unavailable", "That system can't be reached right now.") from exc
        body = json.dumps(
            {
                "action": action.name,
                "arguments": args.model_dump(mode="json", exclude_none=True),
                "call_id": ctx.call_id,
                "idempotency_key": ctx.idempotency_key,
            },
            separators=(",", ":"),
        ).encode()
        ts = str(int(time.time()))
        headers = {
            "content-type": "application/json",
            "x-voice-timestamp": ts,
            "x-voice-signature": sign(secrets.signing_secret, ts, body),
            "idempotency-key": ctx.idempotency_key,
        }
        try:
            async with httpx.AsyncClient(
                timeout=5, follow_redirects=False, transport=transport or public_transport()
            ) as client:
                r = await client.post(url, content=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ToolFailure(
                "unavailable", "That system isn't responding; offer a message."
            ) from exc
        if r.status_code in (404, 409, 422):
            raise ToolFailure(
                "rejected", "Their system said no; tell the caller it couldn't be done."
            )
        if r.status_code >= 300:
            raise ToolFailure("unavailable", "That system isn't responding; offer a message.")
        if len(r.content) > MAX_RESPONSE_BYTES:
            raise ToolFailure("unavailable", "The answer was too large to use.")
        try:
            data = r.json()
        except ValueError:
            data = r.text[:2000]
        return CustomResult(data=data)

    def readback(args: BaseModel) -> str:
        values = args.model_dump(mode="json", exclude_none=True)
        if action.readback:
            return re.sub(
                r"\{([a-z0-9_]+)\}", lambda m: str(values.get(m.group(1), "")), action.readback
            )
        return f"{action.name.replace('_', ' ')}: " + ", ".join(
            f"{k} {v}" for k, v in values.items()
        )

    return ToolDefinition(
        name=action.name,
        description=action.description,
        input_model=_input_model(action),
        output_model=CustomResult,
        handler=handler,
        side_effect=SideEffect.REVERSIBLE if action.changes_data else SideEffect.NONE,
        requires_confirmation=action.changes_data,
        readback=readback if action.changes_data else None,
        timeout_ms=6000,
        max_attempts=1 if action.changes_data else 2,
        max_calls_per_call=5,
        owner_organization_id=org,
    )
