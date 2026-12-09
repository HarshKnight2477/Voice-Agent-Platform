"""One online service doing one job: its address, key and model, and how it says "no"."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic import SecretStr

from voice_platform.connections.catalog import Job, Style
from voice_platform.shared.net_guard import public_transport

Trouble = Literal["key_refused", "no_credit", "too_busy"]
_NO_CREDIT = ("insufficient_quota", "insufficient credit", "credit balance", "out of credit")


class ServiceError(Exception):
    """An online service refused or failed. The message is safe to log: never the key, never
    what a caller said."""

    def __init__(self, status: int, trouble: Trouble | None, detail: str = "") -> None:
        super().__init__(f"status {status}" + (f" ({trouble})" if trouble else ""))
        self.status = status  # 0: no answer at all
        self.trouble = trouble
        self.detail = detail  # the service's own words; only shown to the platform's operator

    @property
    def retryable(self) -> bool:
        if self.trouble in ("key_refused", "no_credit"):
            return False
        return self.status in (0, 408, 429) or self.status >= 500


# Services allow so many requests at once, and each takes about a second: whoever is refused
# gets through a moment later. Giving up at once would end the call.
BUSY_WAITS = (0.2, 0.4, 0.8, 1.2)


async def pause(seconds: float) -> None:
    """Not exactly that long, so that calls refused together don't all come back together."""
    await asyncio.sleep(seconds * random.uniform(0.6, 1.4))  # noqa: S311


def trouble_in(status: int, body: str) -> Trouble | None:
    """Trouble only the platform's operator can solve, if that is what the answer means."""
    text = body.lower()
    if status == 402 or (status in (400, 403, 429) and any(p in text for p in _NO_CREDIT)):
        return "no_credit"
    if status in (401, 403) or (status == 400 and "api key not valid" in text):
        return "key_refused"
    return "too_busy" if status == 429 else None


@dataclass(frozen=True)
class OnlineService:
    job: Job
    vendor: str
    style: Style
    model: str
    base_url: str
    api_key: SecretStr
    options: Mapping[str, Any] = field(default_factory=dict)
    # A typed-in address on a hosted server may only be a public one.
    public_only: bool = False
    # Told about trouble, so the operator hears of it (see service.TroubleLog).
    report: Callable[[str, Trouble], None] | None = field(default=None, compare=False, repr=False)

    def headers(self) -> dict[str, str]:
        key = self.api_key.get_secret_value()
        if self.style == "sarvam":
            return {"api-subscription-key": key}
        if self.style == "deepgram":
            return {"Authorization": f"Token {key}"}
        if self.style == "anthropic":
            return {"x-api-key": key, "anthropic-version": "2023-06-01"}
        return {"Authorization": f"Bearer {key}"}

    def client(self, timeout_seconds: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=self.headers(),
            timeout=httpx.Timeout(timeout_seconds, connect=3.0),
            transport=public_transport() if self.public_only else None,
        )

    def noticed(self, trouble: Trouble | None) -> None:
        if trouble and self.report:
            self.report(self.vendor, trouble)

    def error(self, status: int, body: str) -> ServiceError:
        trouble = trouble_in(status, body)
        self.noticed(trouble)
        return ServiceError(status, trouble, self._without_key(body)[:300])

    def _without_key(self, text: str) -> str:
        key = self.api_key.get_secret_value()
        return text.replace(key, "[key]") if key else text

    async def send(
        self, client: httpx.AsyncClient, method: str, path: str, **kwargs: Any
    ) -> httpx.Response:
        """One request, asked again while the service is too busy. ServiceError unless it said
        yes in the end."""
        for wait in (*BUSY_WAITS, None):
            try:
                r = await client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                raise ServiceError(0, None, type(exc).__name__) from exc
            if r.status_code == 200:
                return r
            error = self.error(r.status_code, r.text)
            if wait is None or error.trouble != "too_busy":
                raise error
            await pause(wait)
        raise AssertionError("unreachable")


def read_json(r: httpx.Response) -> dict[str, Any]:
    try:
        data = r.json()
    except ValueError as exc:
        raise ServiceError(502, None, "not a JSON answer") from exc
    if not isinstance(data, dict):
        raise ServiceError(502, None, "unexpected answer")
    return data
