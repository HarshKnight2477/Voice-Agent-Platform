"""Google Calendar: sign-in (OAuth 2.0 with PKCE) and a calendar-aware booking provider.

APIs used (developers.google.com, checked 2026-11-30):
- Authorize: https://accounts.google.com/o/oauth2/v2/auth (response_type=code,
  code_challenge_method=S256, access_type=offline, prompt=consent)
- Tokens:    POST https://oauth2.googleapis.com/token (authorization_code / refresh_token)
- Revoke:    POST https://oauth2.googleapis.com/revoke
- Free/busy: POST https://www.googleapis.com/calendar/v3/freeBusy
- Events:    POST/DELETE/PATCH https://www.googleapis.com/calendar/v3/calendars/{id}/events
Scopes (minimal): calendar.events (create our booking events) and calendar.freebusy (see
when the business is busy, without reading event details).

Design: bookings still live in the platform (references, dashboard, cancellation by
reference). Google decides what is free (its busy times are removed from the opening-hours
slots) and gets an event for every booking. If the event can't be created, the booking is
undone, so the two never disagree.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.diary import Diary
from voice_platform.integrations.models import Booking
from voice_platform.integrations.native_calendar import NativeCalendar
from voice_platform.integrations.ports import (
    BookingConfirmation,
    BookingRequest,
    IntegrationError,
    Slot,
    SlotQuery,
)
from voice_platform.shared.crypto import SecretBox, SecretBoxError

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 (an endpoint, not a secret)
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/calendar/v3"
SCOPES = (
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.freebusy",
)
STATE_TTL_SECONDS = 600
NEXT_FREE_OPEN_DAYS = 7  # Google is asked about at most this many days at once


class GoogleSecrets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=10)
    access_token: str = ""
    expires_at: float = 0


class GoogleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calendar_id: str = Field(default="primary", max_length=200)


# ---------------------------------------------------------------- OAuth


@dataclass(frozen=True)
class OAuthState:
    organization_id: uuid.UUID
    user_id: uuid.UUID
    code_verifier: str
    issued_at: float


def start_authorization(
    box: SecretBox,
    *,
    client_id: str,
    redirect_uri: str,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
) -> str:
    """The Google sign-in URL. The state is encrypted and carries the PKCE verifier and
    who started it, so the callback can't be replayed for another business or user."""
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    state = box.encrypt(
        json.dumps(
            {
                "o": str(organization_id),
                "u": str(user_id),
                "v": verifier,
                "t": time.time(),
                "n": secrets.token_hex(8),
            }
        )
    )
    return (
        AUTHORIZE_URL
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "false",
                "code_challenge": challenge.decode(),
                "code_challenge_method": "S256",
                "state": state,
            }
        )
    )


def read_state(box: SecretBox, state: str, now: float | None = None) -> OAuthState:
    try:
        data = json.loads(box.decrypt(state))
    except (SecretBoxError, ValueError) as exc:
        raise IntegrationError("unauthorized", "This sign-in link isn't valid.") from exc
    if (now or time.time()) - float(data["t"]) > STATE_TTL_SECONDS:
        raise IntegrationError("unauthorized", "This sign-in took too long. Please try again.")
    return OAuthState(uuid.UUID(data["o"]), uuid.UUID(data["u"]), data["v"], float(data["t"]))


async def exchange_code(
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code: str,
    code_verifier: str,
    client: httpx.AsyncClient | None = None,
) -> GoogleSecrets:
    data = await _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": code_verifier,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
        },
        client,
    )
    if not data.get("refresh_token"):
        raise IntegrationError(
            "unauthorized", "Google didn't grant offline access. Please try again."
        )
    granted = set(str(data.get("scope", "")).split())
    if not set(SCOPES) <= granted:
        raise IntegrationError("unauthorized", "Please allow calendar access when Google asks.")
    return GoogleSecrets(
        refresh_token=data["refresh_token"],
        access_token=data.get("access_token", ""),
        expires_at=time.time() + float(data.get("expires_in", 0)) - 60,
    )


async def _token_request(form: dict[str, str], client: httpx.AsyncClient | None) -> dict[str, Any]:
    http = client or httpx.AsyncClient(timeout=10)
    try:
        r = await http.post(TOKEN_URL, data=form)
    except httpx.HTTPError as exc:
        raise IntegrationError("unavailable", "Google couldn't be reached.") from exc
    finally:
        if client is None:
            await http.aclose()
    if r.status_code in (400, 401):
        raise IntegrationError("unauthorized", "Google refused the sign-in. Connect again.")
    if r.status_code != 200:
        raise IntegrationError("unavailable", "Google isn't responding right now.")
    body: dict[str, Any] = r.json()
    return body


async def revoke(token: str, client: httpx.AsyncClient | None = None) -> None:
    http = client or httpx.AsyncClient(timeout=10)
    try:
        await http.post(REVOKE_URL, data={"token": token})
    except httpx.HTTPError:
        pass  # best effort; the token is deleted on our side regardless
    finally:
        if client is None:
            await http.aclose()


# ---------------------------------------------------------------- calendar provider

SaveTokens = Callable[[GoogleSecrets], Awaitable[None]]
MarkReauth = Callable[[str], Awaitable[None]]


class GoogleCalendarClient:
    """Minimal Calendar API client with access-token refresh."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        tokens: GoogleSecrets,
        calendar_id: str,
        save_tokens: SaveTokens,
        mark_reauth: MarkReauth,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._id, self._secret = client_id, client_secret
        self._tokens = tokens
        self._calendar = calendar_id
        self._save, self._reauth = save_tokens, mark_reauth
        self._client = client

    async def _token(self) -> str:
        if self._tokens.access_token and self._tokens.expires_at > time.time():
            return self._tokens.access_token
        try:
            data = await _token_request(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": self._tokens.refresh_token,
                    "client_id": self._id,
                    "client_secret": self._secret,
                },
                self._client,
            )
        except IntegrationError as exc:
            if exc.kind == "unauthorized":
                await self._reauth("Google access was revoked or expired. Connect again.")
            raise
        self._tokens = GoogleSecrets(
            refresh_token=data.get("refresh_token") or self._tokens.refresh_token,
            access_token=data["access_token"],
            expires_at=time.time() + float(data.get("expires_in", 3600)) - 60,
        )
        await self._save(self._tokens)
        return self._tokens.access_token

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        token = await self._token()
        http = self._client or httpx.AsyncClient(timeout=8)
        try:
            r = await http.request(
                method, API + path, json=body, headers={"authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as exc:
            raise IntegrationError("unavailable", "Google Calendar isn't responding.") from exc
        finally:
            if self._client is None:
                await http.aclose()
        if r.status_code == 401:
            await self._reauth("Google access was revoked or expired. Connect again.")
            raise IntegrationError("unauthorized", "Google Calendar access was lost.")
        if r.status_code == 404:
            raise IntegrationError("not_found", "The calendar or event wasn't found.")
        if r.status_code == 429 or (r.status_code == 403 and "rateLimit" in r.text):
            raise IntegrationError("rate_limited", "Google Calendar is limiting requests.")
        if r.status_code >= 400:
            raise IntegrationError("unavailable", "Google Calendar refused the request.")
        return r.json() if r.content else None

    async def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        data = await self._call(
            "POST",
            "/freeBusy",
            {
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "items": [{"id": self._calendar}],
            },
        )
        cal = (data or {}).get("calendars", {}).get(self._calendar, {})
        if cal.get("errors"):
            raise IntegrationError("unavailable", "Google Calendar couldn't share free times.")
        return [
            (datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"]))
            for b in cal.get("busy", [])
        ]

    async def create_event(
        self, summary: str, description: str, start: datetime, end: datetime
    ) -> str:
        data = await self._call(
            "POST",
            f"/calendars/{quote(self._calendar, safe='')}/events",
            {
                "summary": summary,
                "description": description,
                "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": end.isoformat()},
            },
        )
        return str(data["id"])

    async def move_event(self, event_id: str, start: datetime, end: datetime) -> None:
        await self._call(
            "PATCH",
            f"/calendars/{quote(self._calendar, safe='')}/events/{quote(event_id, safe='')}",
            {"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}},
        )

    async def delete_event(self, event_id: str) -> None:
        try:
            await self._call(
                "DELETE",
                f"/calendars/{quote(self._calendar, safe='')}/events/{quote(event_id, safe='')}",
            )
        except IntegrationError as exc:
            if exc.kind != "not_found":  # already gone is fine
                raise


class GoogleCalendarScheduling:
    """SchedulingProvider: platform bookings + Google's busy times + Google events."""

    PROVIDER = "google_calendar"

    def __init__(
        self,
        native: NativeCalendar,
        google: GoogleCalendarClient,
        sm: async_sessionmaker[AsyncSession],
        organization_id: uuid.UUID,
        business_name: str,
    ) -> None:
        self._native, self._google = native, google
        self._sm, self._org = sm, organization_id
        self._business = business_name

    @staticmethod
    def _clear(
        slot_start: datetime, slot_end: datetime, busy: list[tuple[datetime, datetime]]
    ) -> bool:
        return all(not (s < slot_end and e > slot_start) for s, e in busy)

    @property
    def diary(self) -> Diary:
        return self._native.diary

    async def next_free(self, query: SlotQuery, limit: int = 2) -> list[Slot]:
        days = (await self._native.free_by_day(query))[:NEXT_FREE_OPEN_DAYS]
        if not days:
            return []
        everything = [slot for day in days for slot in day]
        busy = await self._google.busy(
            min(s.starts_at for s in everything), max(s.ends_at for s in everything)
        )
        out: list[Slot] = []
        for day in days:
            free = next((s for s in day if self._clear(s.starts_at, s.ends_at, busy)), None)
            if free is not None:
                out.append(free)
        return out[:limit]

    async def find_bookings(self, customer_name: str, phone: str) -> list[BookingConfirmation]:
        return await self._native.find_bookings(customer_name, phone)

    async def find_slots(self, query: SlotQuery, limit: int = 4) -> list[Slot]:
        candidates = await self._native.find_slots(query, limit=200)
        if not candidates:
            return []
        window_start = min(c.starts_at for c in candidates) - timedelta(hours=1)
        window_end = max(c.ends_at for c in candidates) + timedelta(hours=1)
        busy = await self._google.busy(window_start, window_end)
        free = [c for c in candidates if self._clear(c.starts_at, c.ends_at, busy)]
        if query.preferred_time is not None:
            wanted = (
                datetime.combine(query.day, query.preferred_time, free[0].starts_at.tzinfo)
                if free
                else None
            )
            if wanted is not None:
                free.sort(key=lambda s: abs((s.starts_at - wanted).total_seconds()))
        return free[:limit]

    async def book(self, request: BookingRequest) -> BookingConfirmation:
        person = self.diary.person(request.staff) if request.kind == "appointment" else None
        end = request.starts_at + self.diary.length(request.kind, person)
        busy = await self._google.busy(request.starts_at, end)
        if not self._clear(request.starts_at, end, busy):
            raise IntegrationError("conflict", "That time is now busy in the calendar.")
        confirmation = await self._native.book(request)
        if await self._external_id(confirmation.reference):
            return confirmation  # a retry of a booking that already has its event
        people = f" ({request.party_size} people)" if request.party_size > 1 else ""
        try:
            event_id = await self._google.create_event(
                f"{request.customer_name}{people}"
                + (f" with {confirmation.staff}" if confirmation.staff else ""),
                f"Booked by phone with {self._business}'s assistant. Reference "
                f"{confirmation.reference}."
                + (f" Phone {request.customer_phone}." if request.customer_phone else ""),
                confirmation.starts_at,
                confirmation.ends_at,
            )
        except IntegrationError:
            await self._native.cancel(confirmation.reference, confirmation.customer_name)
            raise
        await self._set_external(confirmation.reference, event_id)
        return confirmation

    async def _external_id(self, reference: str) -> str | None:
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            return await s.scalar(select(Booking.external_id).where(Booking.reference == reference))

    async def _set_external(self, reference: str, event_id: str) -> None:
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            await s.execute(
                update(Booking)
                .where(Booking.reference == reference)
                .values(external_id=event_id, external_provider=self.PROVIDER)
            )

    async def cancel(self, reference: str, customer_name: str) -> BookingConfirmation:
        confirmation = await self._native.cancel(reference, customer_name)
        event_id = await self._external_id(confirmation.reference)
        if event_id:
            await self._google.delete_event(event_id)
        return confirmation

    async def reschedule(
        self, reference: str, customer_name: str, new_start: datetime
    ) -> BookingConfirmation:
        current = await self._native.lookup(reference)
        end = new_start + (current.ends_at - current.starts_at)
        busy = await self._google.busy(new_start, end)
        event_id = await self._external_id(current.reference)
        # The booking's own event doesn't count as busy for its own move.
        if not self._clear(
            new_start,
            end,
            [b for b in busy if (b[0], b[1]) != (current.starts_at, current.ends_at)],
        ):
            raise IntegrationError("conflict", "That time is busy in the calendar.")
        moved = await self._native.reschedule(reference, customer_name, new_start)
        if event_id:
            await self._google.move_event(event_id, moved.starts_at, moved.ends_at)
        return moved

    async def lookup(self, reference: str) -> BookingConfirmation:
        return await self._native.lookup(reference)
