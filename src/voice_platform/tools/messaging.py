"""send_confirmation: text or email a booking's details to the customer.

The message body is written by code from the stored booking (never by the model), so the
tool can't be used to send arbitrary text. Sending is irreversible, so the caller confirms
first, and the idempotency key means a retry never sends twice.
"""

from __future__ import annotations

import re
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from voice_platform.integrations.ports import (
    IntegrationError,
    MessageReceipt,
    OutgoingMessage,
    SchedulingProvider,
)
from voice_platform.tools.base import SideEffect, ToolContext, ToolDefinition, ToolFailure

_PHONE = re.compile(r"^\+?[0-9][0-9 ()-]{6,18}[0-9]$")
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,}$", re.IGNORECASE)


class Messenger(Protocol):
    def channels(self) -> list[str]: ...

    async def send(self, message: OutgoingMessage) -> MessageReceipt: ...


class ConfirmationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reference: str = Field(min_length=4, max_length=12)
    channel: Literal["sms", "email"] = "sms"
    to: str | None = Field(
        default=None,
        max_length=200,
        description="Phone number or email. Leave empty to use the number on the booking.",
    )

    @field_validator("to")
    @classmethod
    def _to(cls, v: str | None) -> str | None:
        if v is not None and not (_PHONE.match(v) or _EMAIL.match(v)):
            raise ValueError("not a phone number or email address")
        return v


class ConfirmationResult(BaseModel):
    sent: bool
    channel: str


def compose(
    business: str, kind: str, when: str, party: int, reference: str, staff: str = ""
) -> str:
    what = "table" if kind == "reservation" else "appointment"
    people = f" for {party}" if kind == "reservation" else (f" with {staff}" if staff else "")
    return f"{business}: your {what}{people} on {when} is confirmed. Reference {reference}."[:320]


async def _send(ctx: ToolContext, args: ConfirmationArgs) -> ConfirmationResult:
    messenger: Messenger | None = ctx.services.get("messaging")
    scheduling: SchedulingProvider | None = ctx.services.get("scheduling")
    if messenger is None or args.channel not in messenger.channels() or scheduling is None:
        raise ToolFailure(
            "unavailable", "Confirmations can't be sent right now; give the reference instead."
        )
    try:
        booking = await scheduling.lookup(args.reference)
    except IntegrationError as exc:
        raise ToolFailure("not_found", "No booking with that reference.") from exc
    to = args.to or (booking.customer_phone if args.channel == "sms" else None)
    if not to:
        raise ToolFailure("invalid", "Ask where to send it (a phone number or email).")
    local = booking.starts_at.astimezone(ZoneInfo(ctx.config.business.timezone))
    when = (
        f"{local.strftime('%a')} {local.day} {local.strftime('%b')} at "
        + local.strftime("%I:%M %p").lstrip("0").replace(":00", "").lower()
    )
    body = compose(
        ctx.config.business.name,
        booking.kind,
        when,
        booking.party_size,
        booking.reference,
        booking.staff,
    )
    try:
        await messenger.send(
            OutgoingMessage(
                channel=args.channel,
                to=to,
                body=body,
                subject=f"Your booking at {ctx.config.business.name}",
                call_id=ctx.call_id,
                idempotency_key=ctx.idempotency_key,
            )
        )
    except IntegrationError as exc:
        raise ToolFailure(
            "unavailable", "The message couldn't be sent; give the reference instead."
        ) from exc
    return ConfirmationResult(sent=True, channel=args.channel)


SEND_CONFIRMATION = ToolDefinition(
    name="send_confirmation",
    description="Send the booking details to the customer by text (default) or email, after "
    "a booking is made. Needs the booking reference.",
    input_model=ConfirmationArgs,
    output_model=ConfirmationResult,
    handler=_send,
    required_scopes=frozenset({"messages:send"}),
    side_effect=SideEffect.IRREVERSIBLE,
    requires_confirmation=True,
    readback=lambda a: (
        f"send the booking details for {a.reference} by "
        + ("text" if a.channel == "sms" else "email")
        + (f" to {a.to}" if a.to else " to the number on the booking")
    ),
    timeout_ms=12000,
    max_calls_per_call=2,
)

MESSAGING_TOOLS = (SEND_CONFIRMATION,)
