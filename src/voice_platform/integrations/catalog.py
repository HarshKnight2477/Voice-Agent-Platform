"""The providers a business can connect, with what each one can do and what it needs.

Secrets (passwords, tokens) and settings (options) are separate models: secrets are
encrypted and never returned by the API; settings are shown and editable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from voice_platform.integrations.custom_api import CustomApiSecrets, CustomApiSettings
from voice_platform.integrations.diary import ClosedDate, StaffMember
from voice_platform.integrations.google_calendar import GoogleSecrets, GoogleSettings
from voice_platform.integrations.mcp_tools import McpServerSecrets, McpServerSettings

Capability = Literal["scheduling", "sms", "email", "custom_tools", "mcp_tools"]
AuthType = Literal["none", "api_key", "oauth2", "credentials"]

_E164 = re.compile(r"^\+[1-9]\d{6,14}$")
_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoSecrets(_Strict):
    pass


class NativeCalendarSettings(_Strict):
    slot_minutes: int = Field(default=30, ge=5, le=240)
    reservation_minutes: int = Field(default=90, ge=15, le=600)
    appointment_minutes: int = Field(default=30, ge=5, le=480)
    seats_per_slot: int = Field(default=40, ge=1, le=2000)
    parallel_appointments: int = Field(default=1, ge=1, le=100)
    max_party_size: int = Field(default=10, ge=1, le=500)
    min_notice_minutes: int = Field(default=60, ge=0, le=10080)
    days_ahead: int = Field(default=60, ge=1, le=365)
    # The people appointments are booked with, and dates everyone is away (holidays).
    staff: list[StaffMember] = Field(default_factory=list, max_length=50)
    closed_dates: list[ClosedDate] = Field(default_factory=list, max_length=100)

    @field_validator("staff")
    @classmethod
    def _names(cls, v: list[StaffMember]) -> list[StaffMember]:
        names = [m.name.lower() for m in v]
        if len(set(names)) != len(names):
            raise ValueError("each person needs a different name")
        return v


class LocalOutboxSettings(_Strict):
    pass


class TwilioSecrets(_Strict):
    account_sid: str = Field(pattern=r"^AC[0-9a-fA-F]{32}$")
    auth_token: str = Field(min_length=16, max_length=64)


class TwilioSettings(_Strict):
    from_number: str

    @field_validator("from_number")
    @classmethod
    def _e164(cls, v: str) -> str:
        if not _E164.match(v):
            raise ValueError("use international format, e.g. +14155550123")
        return v


class SmtpSecrets(_Strict):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class SmtpSettings(_Strict):
    host: str
    port: int = Field(default=587, ge=1, le=65535)
    from_address: str = Field(min_length=3, max_length=200, pattern=r"^[^@\s]+@[^@\s]+$")
    starttls: bool = True

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not _HOST.match(v):
            raise ValueError("not a host name")
        return v


@dataclass(frozen=True)
class ProviderInfo:
    key: str
    name: str
    description: str
    capabilities: tuple[Capability, ...]
    auth: AuthType
    secrets_model: type[BaseModel]
    settings_model: type[BaseModel]
    single: bool = True  # at most one connection of this provider per business
    available: bool = True  # False = shown as "coming soon"


PROVIDERS: dict[str, ProviderInfo] = {
    p.key: p
    for p in (
        ProviderInfo(
            "native_calendar",
            "Built-in booking calendar",
            "Used by default: take reservations and appointments with no other system. Free "
            "times come from your opening hours; bookings show on the Bookings page. Connect "
            "it to change table sizes, booking lengths and notice.",
            ("scheduling",),
            "none",
            NoSecrets,
            NativeCalendarSettings,
        ),
        ProviderInfo(
            "google_calendar",
            "Google Calendar",
            "Use your Google Calendar: the agent only offers times you're free, and every "
            "booking appears in your calendar. Connect by signing in with Google.",
            ("scheduling",),
            "oauth2",
            GoogleSecrets,
            GoogleSettings,
        ),
        ProviderInfo(
            "local_outbox",
            "Test outbox (no real messages)",
            "Shows confirmation texts and emails on the Bookings page instead of sending "
            "them. For trying things out.",
            ("sms", "email"),
            "none",
            NoSecrets,
            LocalOutboxSettings,
        ),
        ProviderInfo(
            "twilio_sms",
            "Twilio SMS",
            "Send booking confirmations by text message from your Twilio number.",
            ("sms",),
            "api_key",
            TwilioSecrets,
            TwilioSettings,
        ),
        ProviderInfo(
            "custom_api",
            "Your own system (custom API)",
            "Let your agent look things up or make changes in your own system: describe the "
            "actions and your server receives signed requests.",
            ("custom_tools",),
            "api_key",
            CustomApiSecrets,
            CustomApiSettings,
            single=False,
        ),
        ProviderInfo(
            "mcp_server",
            "MCP server",
            "Use tools from a Model Context Protocol server. Only the tools you approve are "
            "used, and anything that changes data needs the caller's yes.",
            ("mcp_tools",),
            "api_key",
            McpServerSecrets,
            McpServerSettings,
            single=False,
        ),
        ProviderInfo(
            "smtp_email",
            "Email (SMTP)",
            "Send booking confirmations by email through your mail server or provider.",
            ("email",),
            "credentials",
            SmtpSecrets,
            SmtpSettings,
        ),
    )
}


def provider_for(key: str) -> ProviderInfo | None:
    return PROVIDERS.get(key)
