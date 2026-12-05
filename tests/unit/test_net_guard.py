"""Outbound requests to business-entered addresses connect only to the public address that
was checked at connect time, so a name that changes its answer (DNS rebinding) can't reach
the platform's own network."""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import httpx
import pytest

from voice_platform.shared import net_guard


def _resolving_to(ip: str) -> Any:
    def fake(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    return fake


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.7", "169.254.169.254", "172.18.0.3"])
async def test_web_requests_never_connect_to_private_addresses(
    monkeypatch: pytest.MonkeyPatch, ip: str
) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _resolving_to(ip))
    async with httpx.AsyncClient(transport=net_guard.public_transport()) as client:
        with pytest.raises(httpx.ConnectError, match="private network"):
            await client.get("http://shop.example.com/menu")


async def test_mcp_requests_never_connect_to_private_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx2

    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _resolving_to("10.1.2.3"))
    async with httpx2.AsyncClient(transport=net_guard.public_transport_mcp()) as client:
        with pytest.raises(httpx2.ConnectError, match="private network"):
            await client.get("https://mcp.example.com/mcp")


async def test_connects_to_exactly_the_address_it_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    """The name is resolved once, by the guard, and that address is the one connected to."""
    seen: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seen.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    lookups: list[str] = []

    def fake(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    monkeypatch.setattr(net_guard.socket, "getaddrinfo", fake)
    # Treat loopback as public for this one test, so a local server can answer.
    monkeypatch.setattr(net_guard, "is_public_ip", lambda ip: True)
    async with server, httpx.AsyncClient(transport=net_guard.public_transport()) as client:
        r = await client.get(f"http://shop.example.com:{port}/menu")
    assert r.text == "ok"
    assert lookups == ["shop.example.com"]
    assert b"host: shop.example.com:" in seen[0].lower()


def test_mail_servers_must_be_public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _resolving_to("192.168.0.10"))
    with pytest.raises(LookupError, match="private network"):
        net_guard.smtp_public("mail.example.com", 587)
