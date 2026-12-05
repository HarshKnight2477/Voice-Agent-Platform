"""Outbound requests to addresses a business typed in (web pages, their own API, MCP servers).

Checking the address before the request is not enough: the name can resolve to a public
address for the check and a private one for the connection (DNS rebinding). These transports
resolve the name themselves at connect time, refuse anything that is not a public internet
address, and connect to exactly the address they checked. TLS still verifies the real name.
"""

from __future__ import annotations

import asyncio
import ipaddress
import smtplib
import socket
from collections.abc import Iterable
from typing import Any

import httpcore
import httpx


def is_public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    # is_global excludes private, loopback, link-local (cloud metadata), carrier-grade NAT,
    # reserved and documentation ranges.
    return addr.is_global and not addr.is_multicast


def resolve_public_sync(host: str) -> str:
    """One public address for host; raises LookupError if any address it has is not public."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise LookupError(f"{host} could not be found") from exc
    ips = [str(info[4][0]) for info in infos]
    if not ips or not all(is_public_ip(ip) for ip in ips):
        raise LookupError(f"{host} points to a private network")
    return ips[0]


async def resolve_public(host: str) -> str:
    return await asyncio.to_thread(resolve_public_sync, host)


def smtp_public(host: str, port: int, timeout: float = 10) -> smtplib.SMTP:
    """An SMTP connection to a public mail server only, to the address that was checked.
    STARTTLS still verifies the certificate against the server's name."""
    ip = resolve_public_sync(host)  # LookupError if private
    smtp = smtplib.SMTP(timeout=timeout)
    smtp.connect(ip, port)
    smtp._host = host  # type: ignore[attr-defined]  # the name STARTTLS checks the cert against
    return smtp


class _PublicOnlyBackend:
    """Wraps an httpcore network backend; every TCP connection goes to a checked address."""

    def __init__(self, inner: Any, connect_error: type[Exception]) -> None:
        self._inner = inner
        self._connect_error = connect_error

    async def connect_tcp(  # same signature as httpcore's backends
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> Any:
        try:
            ip = await resolve_public(host)
        except LookupError as exc:
            raise self._connect_error(str(exc)) from exc
        return await self._inner.connect_tcp(
            ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> Any:
        raise self._connect_error("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def public_transport() -> httpx.AsyncHTTPTransport:
    """An httpx transport that only connects to public internet addresses (no proxies)."""
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    pool = transport._pool
    guarded: Any = _PublicOnlyBackend(pool._network_backend, httpcore.ConnectError)
    pool._network_backend = guarded
    return transport


def public_transport_mcp() -> Any:
    """The same, for the MCP SDK's own HTTP client (httpx2)."""
    import httpcore2
    import httpx2

    transport = httpx2.AsyncHTTPTransport(trust_env=False)
    pool = transport._pool
    guarded: Any = _PublicOnlyBackend(pool._network_backend, httpcore2.ConnectError)
    pool._network_backend = guarded
    return transport
