"""The business's own system as signed, gateway-checked agent tools."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.integrations.custom_api import (
    CustomApiSecrets,
    CustomApiSettings,
    build_tools,
    sign,
)
from voice_platform.providers.llm.scripted import ScriptedLLMProvider
from voice_platform.runtime.llm import LLMResponse, StopReason, ToolCall, Usage
from voice_platform.runtime.session import CallSession, SessionIdentity
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry

SECRET = "s" * 32
SETTINGS = {
    "base_url": "https://example.com/voice",
    "actions": [
        {
            "name": "order_status",
            "description": "Look up an order's delivery status by order number.",
            "path": "/orders/status",
            "parameters": [{"name": "order_number", "description": "The order number"}],
        },
        {
            "name": "place_order",
            "description": "Place a takeaway order for collection.",
            "path": "/orders",
            "parameters": [
                {"name": "item"},
                {"name": "quantity", "type": "integer"},
                {"name": "name"},
            ],
            "changes_data": True,
            "readback": "{quantity} {item} for {name}",
        },
        {"name": "get_hours", "description": "Shadowing a platform tool is not allowed."},
    ],
}


def _tools(seen: list[httpx.Request]) -> list[Any]:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        if body["action"] == "order_status":
            return httpx.Response(200, json={"status": "out for delivery", "eta_minutes": 15})
        return httpx.Response(201, json={"order_id": "A-77"})

    org = uuid.uuid4()
    return build_tools(
        org,
        CustomApiSettings.model_validate(SETTINGS),
        CustomApiSecrets(signing_secret=SECRET),
        reserved={t.name for t in PLATFORM_TOOLS},
        transport=httpx.MockTransport(handler),
    )


def test_settings_validation() -> None:
    with pytest.raises(ValidationError, match="https"):
        CustomApiSettings.model_validate({**SETTINGS, "base_url": "http://api.example.com"})
    with pytest.raises(ValidationError):
        CustomApiSettings.model_validate(
            {**SETTINGS, "actions": [{"name": "Bad Name!", "description": "x" * 20}]}
        )
    tools = _tools([])
    assert [t.name for t in tools] == ["order_status", "place_order"]  # get_hours skipped
    assert tools[1].requires_confirmation and not tools[0].requires_confirmation
    assert tools[0].owner_organization_id == tools[1].owner_organization_id


def _say(text: str) -> LLMResponse:
    return LLMResponse(text=text, stop_reason=StopReason.END, usage=Usage(1, 1))


def _call(name: str, args: dict[str, Any]) -> LLMResponse:
    return LLMResponse(
        text="",
        stop_reason=StopReason.TOOL_USE,
        tool_calls=(ToolCall("c", name, args),),
        usage=Usage(1, 1),
    )


async def test_calls_are_signed_checked_and_changes_need_a_yes() -> None:
    seen: list[httpx.Request] = []
    tools = _tools(seen)
    org = tools[0].owner_organization_id
    registry = ToolRegistry([*PLATFORM_TOOLS, *tools])
    config = AgentConfig.model_validate(
        {"business": {"name": "Cafe"}, "tools": [{"name": "order_status"}, {"name": "place_order"}]}
    )
    order = {"item": "masala dosa", "quantity": 2, "name": "Raj"}
    s = CallSession(
        SessionIdentity(org, uuid.uuid4(), uuid.uuid4(), "Desk", "call-x"),
        config,
        ScriptedLLMProvider(
            [
                _call("order_status", {"order_number": "1234"}),
                _say("It's out for delivery."),
                _call("place_order", order),
                _say("Two masala dosas for Raj, right?"),
                _call("place_order", order),
                _say("Done."),
            ]
        ),
        registry,
        ToolGateway(registry),
    )
    s.greeting()
    await s.handle_user_turn("Where is my order 1234?")
    assert len(seen) == 1
    req = seen[0]
    assert req.url == "https://example.com/voice/orders/status"
    ts = req.headers["x-voice-timestamp"]
    assert req.headers["x-voice-signature"] == sign(SECRET, ts, req.content)
    assert json.loads(req.content)["arguments"] == {"order_number": "1234"}

    await s.handle_user_turn("Can I order two masala dosas, name Raj?")
    assert len(seen) == 1  # nothing sent before the caller confirms
    assert s.state.pending_confirmation is not None
    assert s.state.pending_confirmation.readback == "2 masala dosa for Raj"
    await s.handle_user_turn("Yes please")
    assert len(seen) == 2 and json.loads(seen[1].content)["arguments"]["quantity"] == 2
    # Another business's agent can't use these tools.
    assert not ToolRegistry.available_to(tools[0], uuid.uuid4())


async def test_private_addresses_are_refused_at_call_time() -> None:
    settings = CustomApiSettings.model_validate({**SETTINGS, "base_url": "https://127.0.0.1"})
    [tool, *_] = build_tools(uuid.uuid4(), settings, CustomApiSecrets(signing_secret=SECRET), set())
    from voice_platform.runtime.state import ConversationState
    from voice_platform.tools.base import ToolContext, ToolFailure

    ctx = ToolContext(
        organization_id=uuid.uuid4(),
        agent_id=uuid.uuid4(),
        agent_version_id=uuid.uuid4(),
        call_id="c",
        config=AgentConfig.model_validate({"business": {"name": "X"}}),
        state=ConversationState(),
    )
    with pytest.raises(ToolFailure) as refused:
        await tool.handler(ctx, tool.input_model(order_number="1"))
    assert refused.value.code == "unavailable"
