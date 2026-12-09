"""/api/v1/auth: the code after the password, and turning two-step sign-in on and off."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response, status
from pydantic import BaseModel, Field

from voice_platform.api.auth import _client_key, _set_session_cookies, _ttl
from voice_platform.api.dependencies import (
    CSRF_HEADER,
    SESSION_COOKIE,
    AppSettings,
    CurrentSession,
    Limiter,
    Mailer,
    Meta,
    SessionMaker,
    rate_limit,
    require_json_body,
    unauthenticated,
)
from voice_platform.api.errors import AppError
from voice_platform.identity import service, two_step
from voice_platform.identity.email import AccountEmail
from voice_platform.identity.passwords import MAX_LENGTH
from voice_platform.identity.tokens import csrf_matches
from voice_platform.shared.crypto import SecretBox

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class CodeRequest(BaseModel):
    # 6 digits from the app, or a backup code such as "abcde-fghjk". Spaces are ignored.
    code: str = Field(min_length=6, max_length=20)


class PasswordRequest(BaseModel):
    password: str = Field(max_length=MAX_LENGTH)


class TurnOffRequest(BaseModel):
    password: str = Field(max_length=MAX_LENGTH)
    code: str = Field(min_length=6, max_length=20)


class SignedInResponse(BaseModel):
    user_id: str
    organization_id: str | None
    csrf_token: str
    backup_codes_left: int | None = Field(
        description="Set when a backup code was used: how many are left"
    )


class TwoStepInfo(BaseModel):
    on: bool
    since: datetime | None
    backup_codes_left: int


class SetupInfo(BaseModel):
    key: str = Field(description="Type this into the authenticator app")
    setup_link: str = Field(description="otpauth:// link, for a QR code or a tap on the phone")


class BackupCodes(BaseModel):
    backup_codes: list[str] = Field(description="Shown once")


WRONG = AppError(401, "wrong_code", "That code isn't right. Check the app and try again.")
NOT_SET = AppError(409, "two_step_state", "Two-step sign-in isn't in that state. Reload the page.")


def _account_link(settings: AppSettings) -> str:
    return f"{settings.public_app_url}/account"


async def _per_user(limiter: Limiter, session: CurrentSession) -> None:
    await rate_limit(limiter, f"two_step:{session.user_id}", limit=10, window_seconds=900)


@router.post("/second-step", dependencies=[Depends(require_json_body)])
async def second_step(
    body: CodeRequest,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    sm: SessionMaker,
    settings: AppSettings,
    meta: Meta,
    limiter: Limiter,
    mailer: Mailer,
) -> SignedInResponse:
    """The code after the password. Five wrong codes and the password is needed again."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise unauthenticated()
    if not csrf_matches(
        request.headers.get(CSRF_HEADER, ""), token, settings.app_secret_key.get_secret_value()
    ):
        raise AppError(403, "csrf_failed", "Missing or invalid CSRF token.")
    await rate_limit(limiter, f"second_step:ip:{_client_key(meta)}", limit=50, window_seconds=900)
    try:
        done = await two_step.finish_sign_in(
            sm, SecretBox.from_settings(settings), token, body.code, meta, _ttl(settings)
        )
    except service.InvalidCredentialsError:
        raise AppError(
            401, "sign_in_again", "That took too long. Sign in again with your password."
        ) from None
    except two_step.TooManyTriesError:
        raise AppError(
            401, "too_many_tries", "Too many wrong codes. Sign in again with your password."
        ) from None
    except two_step.WrongCodeError:
        raise WRONG from None
    if done.with_backup_code:
        background.add_task(
            mailer.send, AccountEmail(done.email, "backup_code_used", _account_link(settings))
        )
    csrf = _set_session_cookies(response, done.session.token, settings)
    return SignedInResponse(
        user_id=str(done.session.user_id),
        organization_id=str(done.session.organization_id) if done.session.organization_id else None,
        csrf_token=csrf,
        backup_codes_left=done.backup_codes_left if done.with_backup_code else None,
    )


@router.get("/two-step")
async def two_step_info(session: CurrentSession, sm: SessionMaker) -> TwoStepInfo:
    now = await two_step.status(sm, session.user_id)
    return TwoStepInfo(on=now.on, since=now.since, backup_codes_left=now.backup_codes_left)


@router.post("/two-step/start")
async def start(
    body: PasswordRequest,
    session: CurrentSession,
    sm: SessionMaker,
    settings: AppSettings,
    limiter: Limiter,
) -> SetupInfo:
    """A new key for the authenticator app. Nothing changes until its first code is sent."""
    await _per_user(limiter, session)
    try:
        key, email = await two_step.start(
            sm, SecretBox.from_settings(settings), session.user_id, body.password
        )
    except service.InvalidCredentialsError:
        raise AppError(401, "wrong_password", "That password isn't right.") from None
    except two_step.TwoStepStateError:
        raise NOT_SET from None
    return SetupInfo(key=key, setup_link=two_step.setup_link(key, email, settings.two_step_issuer))


@router.post("/two-step/on")
async def turn_on(
    body: CodeRequest,
    session: CurrentSession,
    background: BackgroundTasks,
    sm: SessionMaker,
    settings: AppSettings,
    meta: Meta,
    limiter: Limiter,
    mailer: Mailer,
) -> BackupCodes:
    await _per_user(limiter, session)
    try:
        codes = await two_step.turn_on(
            sm,
            SecretBox.from_settings(settings),
            session.session_id,
            session.user_id,
            body.code,
            meta,
        )
    except two_step.WrongCodeError:
        raise WRONG from None
    except two_step.TwoStepStateError:
        raise NOT_SET from None
    background.add_task(
        mailer.send, AccountEmail(session.email, "two_step_on", _account_link(settings))
    )
    return BackupCodes(backup_codes=codes)


@router.post("/two-step/off", status_code=status.HTTP_204_NO_CONTENT)
async def turn_off(
    body: TurnOffRequest,
    session: CurrentSession,
    background: BackgroundTasks,
    sm: SessionMaker,
    settings: AppSettings,
    meta: Meta,
    limiter: Limiter,
    mailer: Mailer,
) -> None:
    await _per_user(limiter, session)
    try:
        await two_step.turn_off(
            sm, SecretBox.from_settings(settings), session.user_id, body.password, body.code, meta
        )
    except service.InvalidCredentialsError:
        raise AppError(401, "wrong_password", "That password isn't right.") from None
    except two_step.WrongCodeError:
        raise WRONG from None
    except two_step.TwoStepStateError:
        raise NOT_SET from None
    background.add_task(
        mailer.send, AccountEmail(session.email, "two_step_off", _account_link(settings))
    )


@router.post("/two-step/backup-codes")
async def new_backup_codes(
    body: CodeRequest,
    session: CurrentSession,
    sm: SessionMaker,
    settings: AppSettings,
    meta: Meta,
    limiter: Limiter,
) -> BackupCodes:
    """Ten new backup codes; the old ones stop working."""
    await _per_user(limiter, session)
    try:
        codes = await two_step.new_backup_codes(
            sm, SecretBox.from_settings(settings), session.user_id, body.code, meta
        )
    except two_step.WrongCodeError:
        raise WRONG from None
    except two_step.TwoStepStateError:
        raise NOT_SET from None
    return BackupCodes(backup_codes=codes)
