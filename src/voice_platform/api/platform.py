"""/api/v1/platform: for whoever runs the platform (OPERATOR_EMAIL), not for businesses.

Connecting online services by hand: save a key, try the service out, switch a job to it. A key
goes in and never comes out again; only its last characters are shown.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, status
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from voice_platform.api.dependencies import (
    AppSettings,
    ConnectedServices,
    Limiter,
    Mailer,
    Operator,
    SessionMaker,
    rate_limit,
)
from voice_platform.api.errors import AppError
from voice_platform.connections import checks
from voice_platform.connections.catalog import JOBS, VENDORS, VENDORS_BY_ID, Job
from voice_platform.connections.models import (
    PlatformEvent,
    PlatformSettings,
    ServiceChoice,
    ServiceConnection,
)
from voice_platform.connections.online import OnlineService, ServiceError
from voice_platform.connections.service import (
    online_service,
    platform_rules,
    record,
    reread_documents,
)
from voice_platform.identity.email import AccountEmail
from voice_platform.shared.config import Settings
from voice_platform.shared.crypto import SecretBox
from voice_platform.usage.costing import UNIT_SIZE, PriceBook
from voice_platform.usage.limits import lines_in_use

router = APIRouter(prefix="/api/v1/platform", tags=["platform"])

# What a job is billed by, besides the cheaper rates for repeated input.
PRICED_BY: dict[Job, tuple[str, ...]] = {
    "listen": ("stt_minutes",),
    "speak": ("tts_characters",),
    "think": ("llm_input_tokens", "llm_output_tokens"),
    "search": (),
}
_KEY = re.compile(r"[\x21-\x7e]+")
_LISTED = re.compile(r"[^@\s]*@[^@\s]+\.[^@\s]+")

Price = Annotated[Decimal, Field(ge=0, le=10_000)]
VoiceName = Annotated[str, Field(min_length=1, max_length=100)]


async def warn_operator(
    background: BackgroundTasks,
    operator: Operator,
    limiter: Limiter,
    mailer: Mailer,
    settings: AppSettings,
) -> Callable[[], Awaitable[None]]:
    """Whoever gets into the operator's account could have callers' voices sent to a server of
    their own. The operator hears about changes by email; a few in a row are one email."""

    async def changed() -> None:
        key = f"platform_changed:{operator.user_id}"
        if await limiter.hit(key, limit=1, window_seconds=600):
            link = f"{settings.public_app_url}/ai-services"
            background.add_task(mailer.send, AccountEmail(operator.email, "platform_changed", link))

    return changed


Changed = Annotated[Callable[[], Awaitable[None]], Depends(warn_operator)]


# ---------------------------------------------------------------- schemas


class ModelOut(BaseModel):
    id: str
    name: str
    note: str


class ConnectionOut(BaseModel):
    key_hint: str
    base_url: str | None
    trouble: Literal["key_refused", "no_credit", "too_busy"] | None
    trouble_at: datetime | None
    updated_at: datetime


class VendorJobOut(BaseModel):
    job: Job
    models: list[ModelOut]
    any_model: bool = Field(description="Another model of this service may be typed in")
    limit: str | None = Field(description="What a normal account of this service allows")


class VendorOut(BaseModel):
    id: str
    name: str
    about: str
    key_url: str
    needs_address: bool
    jobs: list[VendorJobOut]
    connection: ConnectionOut | None


class JobOut(BaseModel):
    job: Job
    vendor: str | None = Field(description="None: the server's own")
    model: str | None
    own: str = Field(description='What the server has itself; "none" = nothing')
    ready: bool
    voices: list[str]
    prices: dict[str, Decimal]


class ServicesOut(BaseModel):
    vendors: list[VendorOut]
    jobs: list[JobOut]
    can_call: bool


class ConnectionIn(BaseModel):
    api_key: SecretStr = Field(max_length=500)
    base_url: str | None = Field(default=None, max_length=300)


class ConnectionSaved(BaseModel):
    key_hint: str
    models: list[str] = Field(description="What the service says it has; can be empty")


class ServiceIn(BaseModel):
    vendor: str = Field(max_length=32)
    model: str = Field(min_length=1, max_length=120)
    voices: list[VoiceName] = Field(default_factory=list, max_length=10)
    # US dollars per minute, per 1,000 characters or per million tokens. Only needed for
    # models that aren't in the price book.
    prices: dict[str, Price] = Field(default_factory=dict)

    @field_validator("prices")
    @classmethod
    def _known(cls, v: dict[str, Decimal]) -> dict[str, Decimal]:
        if unknown := set(v) - set(UNIT_SIZE):
            raise ValueError(f"unknown kind of price: {', '.join(sorted(unknown))}")
        return v


class ServiceTestOut(BaseModel):
    ok: bool
    message: str
    seconds: float | None
    detail: str
    sound: str | None = Field(description="A spoken sample: base64 WAV")
    switched: bool = False


class PlatformSettingsIn(BaseModel):
    signup: Literal["open", "listed", "closed"]
    signup_allowed: list[Annotated[str, Field(max_length=254)]] = Field(max_length=500)
    calls_at_once: int = Field(ge=0, le=100_000, description="Of all businesses; 0 = no limit")

    @field_validator("signup_allowed")
    @classmethod
    def _addresses(cls, v: list[str]) -> list[str]:
        out = sorted({x.strip().lower() for x in v if x.strip()})
        for x in out:
            if not _LISTED.fullmatch(x):
                raise ValueError(f"{x} is not an email address or a domain like @example.com")
        return out


class PlatformSettingsOut(PlatformSettingsIn):
    calls_now: int


class EventOut(BaseModel):
    created_at: datetime
    actor: str
    action: str
    details: dict[str, Any]


# ---------------------------------------------------------------- services


def _vendor_out(vendor_id: str, connection: ServiceConnection | None) -> VendorOut:
    v = VENDORS_BY_ID[vendor_id]
    return VendorOut(
        id=v.id,
        name=v.name,
        about=v.about,
        key_url=v.key_url,
        needs_address=not v.base_url,
        jobs=[
            VendorJobOut(
                job=job,
                models=[ModelOut(id=m.id, name=m.name, note=m.note) for m in models],
                any_model=job in v.any_model,
                limit=v.limits.get(job),
            )
            for job, models in v.models.items()
        ],
        connection=ConnectionOut.model_validate(connection, from_attributes=True)
        if connection
        else None,
    )


@router.get("/services")
async def get_services(_: Operator, sm: SessionMaker, settings: AppSettings) -> ServicesOut:
    async with sm() as s:
        connections = {c.vendor: c for c in await s.scalars(select(ServiceConnection))}
        choices = {c.job: c for c in await s.scalars(select(ServiceChoice))}
    own = {
        "listen": settings.speech_provider,
        "speak": settings.speech_provider,
        "think": settings.llm_provider,
        "search": settings.embedding_provider,
    }
    jobs = []
    for job in JOBS:
        choice = choices.get(job)
        options = choice.options if choice else {}
        jobs.append(
            JobOut(
                job=job,
                vendor=choice.vendor if choice else None,
                model=choice.model if choice else None,
                own=own[job],
                ready=choice is not None or own[job] != "none",
                voices=options.get("voices") or [],
                prices=options.get("prices") or {},
            )
        )
    return ServicesOut(
        vendors=[_vendor_out(v.id, connections.get(v.id)) for v in VENDORS],
        jobs=jobs,
        can_call=all(j.ready for j in jobs if j.job != "search"),
    )


def _known_vendor(vendor: str) -> str:
    if vendor not in VENDORS_BY_ID:
        raise AppError(404, "not_found", "Service not found.")
    return vendor


def _address(raw: str | None, settings: Settings) -> str:
    url = (raw or "").strip().rstrip("/")
    try:
        parts = urlsplit(url)
        fine = (
            parts.scheme in ("http", "https")
            and bool(parts.hostname)
            and not (parts.username or parts.password or parts.query or parts.fragment)
            and (parts.port is None or parts.port > 0)
        )
    except ValueError:
        fine = False
    if not fine:
        raise AppError(
            422, "invalid_address", "Enter the service's address, like https://example.com/v1."
        )
    if settings.hosted and parts.scheme != "https":
        raise AppError(422, "invalid_address", "The address must start with https://.")
    return url


@router.put("/connections/{vendor}")
async def save_connection(
    vendor: str,
    body: ConnectionIn,
    operator: Operator,
    sm: SessionMaker,
    settings: AppSettings,
    live: ConnectedServices,
    limiter: Limiter,
    changed: Changed,
) -> ConnectionSaved:
    """Save a key, if the service accepts it. A new address always needs the key again, so a
    key can't be sent somewhere else by changing only the address."""
    await rate_limit(limiter, f"connect:{operator.user_id}", limit=60, window_seconds=3600)
    custom = not VENDORS_BY_ID[_known_vendor(vendor)].base_url
    key = body.api_key.get_secret_value().strip()
    if custom and not key:
        key = "not-needed"  # servers of one's own often have none
    if not _KEY.fullmatch(key):
        raise AppError(422, "invalid_key", "Paste the key exactly as the service shows it.")
    box = SecretBox.from_settings(settings)
    new = ServiceConnection(
        vendor=vendor,
        base_url=_address(body.base_url, settings) if custom else None,
        api_key_encrypted=box.encrypt(key),
        key_hint=key[-4:] if len(key) >= 12 else "",
    )
    try:
        models = await checks.list_models(online_service(settings, box, new, "think", "", {}))
    except ServiceError as exc:
        why = checks.explain(exc)
        raise AppError(422, "key_not_accepted", f"Not saved. {why.message}") from None
    async with sm() as s, s.begin():
        await s.merge(new)
        row = await s.get(ServiceConnection, vendor)
        assert row is not None
        row.trouble = row.trouble_at = None
        row.updated_at = datetime.now(UTC)
        record(s, operator.email, "connection.saved", vendor=vendor, address=new.base_url)
    live.forget()
    await changed()
    return ConnectionSaved(key_hint=new.key_hint, models=models)


@router.delete("/connections/{vendor}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(
    vendor: str, operator: Operator, sm: SessionMaker, live: ConnectedServices, changed: Changed
) -> None:
    async with sm() as s, s.begin():
        used = list(
            await s.scalars(select(ServiceChoice.job).where(ServiceChoice.vendor == vendor))
        )
        if used:
            raise AppError(409, "in_use", "This service is in use. Switch to another one first.")
        row = await s.get(ServiceConnection, vendor)
        if row is None:
            raise AppError(404, "not_found", "Service not found.")
        await s.delete(row)
        record(s, operator.email, "connection.deleted", vendor=vendor)
    live.forget()
    await changed()


async def _connection(s: AsyncSession, vendor: str) -> ServiceConnection:
    row = await s.get(ServiceConnection, _known_vendor(vendor))
    if row is None:
        raise AppError(409, "not_connected", "Save a key for this service first.")
    return row


@router.get("/connections/{vendor}/models")
async def connection_models(
    vendor: str, operator: Operator, sm: SessionMaker, settings: AppSettings, limiter: Limiter
) -> list[str]:
    """What the service says it has, to pick from."""
    await rate_limit(limiter, f"connect:{operator.user_id}", limit=60, window_seconds=3600)
    async with sm() as s:
        row = await _connection(s, vendor)
    box = SecretBox.from_settings(settings)
    try:
        return await checks.list_models(online_service(settings, box, row, "think", "", {}))
    except ServiceError as exc:
        raise AppError(502, "service_failed", checks.explain(exc).message) from None


async def _candidate(
    job: Job, body: ServiceIn, sm: SessionMaker, settings: Settings
) -> OnlineService:
    model = body.model.strip()
    if not model or not checks.supports(_known_vendor(body.vendor), job, model):
        raise AppError(422, "wrong_service", "This service can't do that with this model.")
    async with sm() as s:
        row = await _connection(s, body.vendor)
    options: dict[str, Any] = {}
    if job == "speak" and body.vendor == "custom":
        options["voices"] = list(dict.fromkeys(body.voices))
    if body.prices:
        prices = {k: float(v) for k, v in body.prices.items()}
        if job == "think" and "llm_input_tokens" in prices:
            # Repeated input is often cheaper; without a price for it, count it in full.
            prices.setdefault("llm_cached_tokens", prices["llm_input_tokens"])
            prices.setdefault("llm_cache_write_tokens", prices["llm_input_tokens"])
        options["prices"] = prices
    return online_service(settings, SecretBox.from_settings(settings), row, job, model, options)


def _test_out(result: checks.Outcome, *, switched: bool = False) -> ServiceTestOut:
    return ServiceTestOut(
        ok=result.ok,
        message=result.message,
        seconds=round(result.seconds, 2) if result.seconds is not None else None,
        detail=result.detail,
        sound=base64.b64encode(result.sound).decode() if result.sound else None,
        switched=switched,
    )


@router.post("/services/{job}/test")
async def test_service(
    job: Job,
    body: ServiceIn,
    operator: Operator,
    sm: SessionMaker,
    settings: AppSettings,
    limiter: Limiter,
) -> ServiceTestOut:
    """Try a service out without using it for calls. Costs a fraction of a cent."""
    await rate_limit(limiter, f"try:{operator.user_id}", limit=60, window_seconds=3600)
    return _test_out(await checks.try_out(await _candidate(job, body, sm, settings), settings))


@router.put("/services/{job}")
async def switch_service(
    job: Job,
    body: ServiceIn,
    operator: Operator,
    sm: SessionMaker,
    settings: AppSettings,
    live: ConnectedServices,
    limiter: Limiter,
    changed: Changed,
) -> ServiceTestOut:
    """Try a service out and, if it works, use it from the next call on."""
    await rate_limit(limiter, f"try:{operator.user_id}", limit=60, window_seconds=3600)
    service = await _candidate(job, body, sm, settings)
    _needs_prices(job, service, body, settings)
    result = await checks.try_out(service, settings)
    if not result.ok:
        return _test_out(result)
    async with sm() as s, s.begin():
        connection = await _connection(s, body.vendor)
        connection.trouble = connection.trouble_at = None
        before = await s.get(ServiceChoice, job)
        other_model = before is None or (before.vendor, before.model) != (
            service.vendor,
            service.model,
        )
        await s.merge(
            ServiceChoice(
                job=job,
                vendor=service.vendor,
                model=service.model,
                options={**service.options, **result.options},
            )
        )
        if job == "search" and other_model:
            await reread_documents(s)
        record(
            s,
            operator.email,
            "service.switched",
            job=job,
            vendor=service.vendor,
            model=service.model,
        )
    live.forget()
    await changed()
    return _test_out(result, switched=True)


def _needs_prices(job: Job, service: OnlineService, body: ServiceIn, settings: Settings) -> None:
    """Without a price a call would count as free, and no monthly budget would ever be reached."""
    book = PriceBook.load(settings.price_book_path)
    now = datetime.now(UTC)
    missing = [
        kind
        for kind in PRICED_BY[job]
        if kind not in body.prices and not book.knows(kind, service.vendor, service.model, now)
    ]
    if missing:
        raise AppError(
            422,
            "price_missing",
            "Enter what this model costs, so spending limits work. Use 0 if it is free.",
        )


@router.delete("/services/{job}", status_code=status.HTTP_204_NO_CONTENT)
async def use_own(
    job: Job, operator: Operator, sm: SessionMaker, live: ConnectedServices, changed: Changed
) -> None:
    """Back to what the server has itself."""
    async with sm() as s, s.begin():
        gone = await s.execute(delete(ServiceChoice).where(ServiceChoice.job == job))
        if getattr(gone, "rowcount", 0):
            if job == "search":
                await reread_documents(s)
            record(s, operator.email, "service.own_used", job=job)
    live.forget()
    await changed()


# ---------------------------------------------------------------- who may sign up, calls at once


@router.get("/settings")
async def get_platform_settings(
    _: Operator, sm: SessionMaker, settings: AppSettings
) -> PlatformSettingsOut:
    async with sm() as s:
        rules = await platform_rules(s, settings)
        calls_now = await lines_in_use(s, None, reserved=False)
    return PlatformSettingsOut.model_validate(
        {
            "signup": rules.signup,
            "signup_allowed": list(rules.signup_allowed),
            "calls_at_once": rules.calls_at_once,
            "calls_now": calls_now,
        }
    )


@router.put("/settings")
async def save_platform_settings(
    body: PlatformSettingsIn,
    operator: Operator,
    sm: SessionMaker,
    settings: AppSettings,
    changed: Changed,
) -> PlatformSettingsOut:
    async with sm() as s, s.begin():
        await s.merge(
            PlatformSettings(
                id=1,
                signup=body.signup,
                signup_allowed=body.signup_allowed,
                calls_at_once=body.calls_at_once,
            )
        )
        record(
            s,
            operator.email,
            "settings.saved",
            signup=body.signup,
            listed=len(body.signup_allowed),
            calls_at_once=body.calls_at_once,
        )
    await changed()
    return await get_platform_settings(operator, sm, settings)


@router.get("/events")
async def list_events(_: Operator, sm: SessionMaker) -> list[EventOut]:
    """The last changes on this page."""
    async with sm() as s:
        rows = await s.scalars(select(PlatformEvent).order_by(PlatformEvent.id.desc()).limit(50))
        return [EventOut.model_validate(r, from_attributes=True) for r in rows]
