"""Two-step sign-in: after the password, a 6-digit code from an authenticator app.

Codes follow RFC 6238 (TOTP: HMAC-SHA1, 30-second steps, 6 digits), which every authenticator
app understands (Google Authenticator, Microsoft Authenticator, 1Password, Authy...). The
app's key is stored encrypted like carrier passwords. A code works once, and a code from one
step before or after is accepted, for clocks that are a little off.

Ten backup codes, each usable once, are for a lost phone. They are stored hashed. Whoever runs
the platform can switch two-step sign-in off for an account with the cli.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.identity import passwords
from voice_platform.identity.models import User, UserBackupCode, UserSession
from voice_platform.identity.service import (
    InvalidCredentialsError,
    NewSession,
    RequestMeta,
    _audit,
    full_session,
    normalize_email,
)
from voice_platform.identity.tokens import hash_token
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.crypto import SecretBox

STEP_SECONDS = 30
DIGITS = 6
BACKUP_CODES = 10
# Wrong codes before the password has to be given again. With a million codes and 3 that are
# right at any moment, 5 tries win once in about 67,000 sign-ins.
CODE_TRIES = 5
_BACKUP_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i


class WrongCodeError(Exception):
    """The code is wrong, expired or already used."""


class TooManyTriesError(Exception):
    """Too many wrong codes: the password has to be given again."""


class TwoStepStateError(Exception):
    """Already on, not on, or no setup started."""


# ---------------------------------------------------------------- codes


def new_key() -> str:
    """160 random bits in base32, as authenticator apps expect."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key_bytes(key: str) -> bytes:
    return base64.b32decode(key + "=" * (-len(key) % 8))


def step_at(moment: datetime) -> int:
    return int(moment.timestamp()) // STEP_SECONDS


def code_for(key: str, step: int) -> str:
    digest = hmac.new(_key_bytes(key), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def matching_step(key: str, code: str, moment: datetime, last_step: int | None) -> int | None:
    """The step the code belongs to, if it is right now and newer than the last code used."""
    now = step_at(moment)
    for step in (now - 1, now, now + 1):
        if (last_step is None or step > last_step) and hmac.compare_digest(
            code_for(key, step), code
        ):
            return step
    return None


def setup_link(key: str, email: str, issuer: str) -> str:
    """The otpauth:// link an authenticator app reads (as a QR code or tapped on the phone)."""
    label = quote(f"{issuer}:{email}")
    return (
        f"otpauth://totp/{label}?secret={key}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


def _clean(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def _backup_hash(user_id: uuid.UUID, code: str) -> str:
    return hash_token(f"{user_id}:{_clean(code)}")


def _new_backup_code() -> str:
    raw = "".join(secrets.choice(_BACKUP_LETTERS) for _ in range(10))
    return f"{raw[:5]}-{raw[5:]}"


def _now() -> datetime:
    return datetime.now(UTC)


async def _replace_backup_codes(s: AsyncSession, user_id: uuid.UUID) -> list[str]:
    await s.execute(delete(UserBackupCode).where(UserBackupCode.user_id == user_id))
    codes = [_new_backup_code() for _ in range(BACKUP_CODES)]
    for code in codes:
        s.add(UserBackupCode(user_id=user_id, code_hash=_backup_hash(user_id, code)))
    return codes


async def _use_code(s: AsyncSession, box: SecretBox, user: User, code: str) -> str | None:
    """Checks an app code or a backup code and uses it up. `user` must be locked FOR UPDATE.
    Returns "app" or "backup" when it was right."""
    cleaned = _clean(code)
    if user.two_step_key is None or not cleaned:
        return None
    if len(cleaned) == DIGITS and cleaned.isdigit():
        step = matching_step(
            box.decrypt(user.two_step_key), cleaned, _now(), user.two_step_last_step
        )
        if step is None:
            return None
        user.two_step_last_step = step
        return "app"
    used = await s.execute(
        update(UserBackupCode)
        .where(
            UserBackupCode.user_id == user.id,
            UserBackupCode.code_hash == _backup_hash(user.id, cleaned),
            UserBackupCode.used_at.is_(None),
        )
        .values(used_at=_now())
    )
    return "backup" if used.rowcount else None  # type: ignore[attr-defined]


async def _locked_user(s: AsyncSession, user_id: uuid.UUID) -> User:
    user = await s.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise InvalidCredentialsError
    return user


# ---------------------------------------------------------------- the account page


@dataclass(frozen=True)
class TwoStepStatus:
    on: bool
    since: datetime | None
    backup_codes_left: int


async def status(sm: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> TwoStepStatus:
    async with tenant_transaction(sm, org_id=None, user_id=user_id) as s:
        user = await s.get(User, user_id)
        left = await s.scalar(
            select(func.count())
            .select_from(UserBackupCode)
            .where(UserBackupCode.user_id == user_id, UserBackupCode.used_at.is_(None))
        )
        on = user is not None and user.two_step_key is not None
        since = user.two_step_since if user else None
    return TwoStepStatus(on, since, int(left or 0) if on else 0)


async def _check_password(
    sm: async_sessionmaker[AsyncSession], user_id: uuid.UUID, password: str
) -> None:
    async with tenant_transaction(sm, org_id=None, user_id=user_id) as s:
        user = await s.get(User, user_id)
        stored = user.password_hash if user else None
    # Outside the transaction: hashing is slow on purpose.
    if user is None or not await passwords.verify_password(password, stored):
        raise InvalidCredentialsError


async def start(
    sm: async_sessionmaker[AsyncSession], box: SecretBox, user_id: uuid.UUID, password: str
) -> tuple[str, str]:
    """A new key for the app. The password is asked again, so a browser left signed in can't
    lock its owner out. Returns (key, email)."""
    await _check_password(sm, user_id, password)
    key = new_key()
    async with tenant_transaction(sm, org_id=None, user_id=user_id) as s:
        user = await _locked_user(s, user_id)
        if user.two_step_key is not None:
            raise TwoStepStateError
        user.two_step_waiting_key = box.encrypt(key)
        email = user.email
    return key, email


async def turn_on(
    sm: async_sessionmaker[AsyncSession],
    box: SecretBox,
    session: uuid.UUID,
    user_id: uuid.UUID,
    code: str,
    meta: RequestMeta,
) -> list[str]:
    """The first code from the app proves it is set up. Returns the backup codes, shown once.
    Every other session of this account is signed out: it was opened with the password only."""
    async with tenant_transaction(sm, org_id=None, user_id=user_id) as s:
        user = await _locked_user(s, user_id)
        if user.two_step_key is not None or user.two_step_waiting_key is None:
            raise TwoStepStateError
        key = box.decrypt(user.two_step_waiting_key)
        step = matching_step(key, _clean(code), _now(), None)
        if step is None:
            raise WrongCodeError
        user.two_step_key, user.two_step_waiting_key = user.two_step_waiting_key, None
        user.two_step_since, user.two_step_last_step = _now(), step
        codes = await _replace_backup_codes(s, user_id)
        await s.execute(
            update(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.id != session,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=_now())
        )
        _audit(s, "user.two_step_on", meta, actor=user_id)
    return codes


async def turn_off(
    sm: async_sessionmaker[AsyncSession],
    box: SecretBox,
    user_id: uuid.UUID,
    password: str,
    code: str,
    meta: RequestMeta,
) -> None:
    """Needs both the password and a code: a stolen session alone can't switch it off."""
    await _check_password(sm, user_id, password)
    wrong = False
    async with tenant_transaction(sm, org_id=None, user_id=user_id) as s:
        user = await _locked_user(s, user_id)
        if user.two_step_key is None:
            raise TwoStepStateError
        if await _use_code(s, box, user, code) is None:
            wrong = True
            _audit(s, "user.two_step_code_wrong", meta, actor=user_id)
        else:
            _clear(user)
            await s.execute(delete(UserBackupCode).where(UserBackupCode.user_id == user_id))
            _audit(s, "user.two_step_off", meta, actor=user_id)
    if wrong:
        raise WrongCodeError


def _clear(user: User) -> None:
    user.two_step_key = user.two_step_waiting_key = None
    user.two_step_since = user.two_step_last_step = None


async def new_backup_codes(
    sm: async_sessionmaker[AsyncSession],
    box: SecretBox,
    user_id: uuid.UUID,
    code: str,
    meta: RequestMeta,
) -> list[str]:
    """Ten new codes; the old ones stop working."""
    codes: list[str] = []
    async with tenant_transaction(sm, org_id=None, user_id=user_id) as s:
        user = await _locked_user(s, user_id)
        if user.two_step_key is None:
            raise TwoStepStateError
        if await _use_code(s, box, user, code) is None:
            _audit(s, "user.two_step_code_wrong", meta, actor=user_id)
        else:
            codes = await _replace_backup_codes(s, user_id)
            _audit(s, "user.backup_codes_replaced", meta, actor=user_id)
    if not codes:
        raise WrongCodeError
    return codes


# ---------------------------------------------------------------- signing in


@dataclass(frozen=True)
class SignedIn:
    session: NewSession
    email: str
    with_backup_code: bool
    backup_codes_left: int


async def finish_sign_in(
    sm: async_sessionmaker[AsyncSession],
    box: SecretBox,
    token: str,
    code: str,
    meta: RequestMeta,
    session_ttl: timedelta,
) -> SignedIn:
    """Second step: the session from the password becomes a real one, with a new token.

    InvalidCredentialsError: no such session waiting (expired, or signed out).
    WrongCodeError / TooManyTriesError: the try is counted before raising."""
    now = _now()
    outcome: SignedIn | type[Exception]
    async with tenant_transaction(sm, org_id=None, user_id=None) as s:
        waiting = await s.scalar(
            select(UserSession)
            .where(
                UserSession.token_hash == hash_token(token),
                UserSession.needs_code.is_(True),
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .with_for_update()
        )
        if waiting is None:
            raise InvalidCredentialsError
        user = await _locked_user(s, waiting.user_id)
        kind = await _use_code(s, box, user, code)
        if kind is None:
            waiting.code_tries += 1
            _audit(s, "user.two_step_code_wrong", meta, actor=user.id)
            if waiting.code_tries >= CODE_TRIES:
                waiting.revoked_at = now
                outcome = TooManyTriesError
            else:
                outcome = WrongCodeError
        else:
            waiting.revoked_at = now
            session = await full_session(s, user.id, meta, session_ttl)
            left = 0
            if kind == "backup":
                left = int(
                    await s.scalar(
                        select(func.count())
                        .select_from(UserBackupCode)
                        .where(UserBackupCode.user_id == user.id, UserBackupCode.used_at.is_(None))
                    )
                    or 0
                )
                _audit(s, "user.backup_code_used", meta, actor=user.id)
            outcome = SignedIn(session, user.email, kind == "backup", left)
    if isinstance(outcome, SignedIn):
        return outcome
    raise outcome


async def switch_off_for(sm: async_sessionmaker[AsyncSession], email: str) -> bool:
    """For whoever runs the platform, when someone has lost both phone and backup codes and
    has proved who they are some other way. Signs the account out everywhere."""
    address = normalize_email(email)
    async with tenant_transaction(sm, org_id=None, user_id=None) as s:
        user = await s.scalar(select(User).where(User.email == address).with_for_update())
        if user is None or user.two_step_key is None:
            return False
        _clear(user)
        await s.execute(delete(UserBackupCode).where(UserBackupCode.user_id == user.id))
        await s.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
            .values(revoked_at=_now())
        )
        _audit(
            s,
            "user.two_step_off",
            RequestMeta(ip=None, user_agent="cli", request_id=None),
            actor=user.id,
        )
    return True
