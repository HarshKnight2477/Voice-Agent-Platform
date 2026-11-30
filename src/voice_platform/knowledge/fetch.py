"""Fetching a business's web page safely (server-side request forgery protection).

A URL typed by a customer must never let them read our internal network: only http(s),
only public IP addresses (checked after DNS resolution and again for every redirect), a
size cap, a timeout, and only page-like content types. Production should also route these
requests through an egress proxy that blocks private ranges (DNS can change between the
check and the connection).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT_S = 10.0
ALLOWED_TYPES = ("text/html", "text/plain", "application/pdf", "application/xhtml+xml")


class FetchError(Exception):
    """The page can't be fetched. The message is safe to show to the business."""


@dataclass(frozen=True)
class FetchedPage:
    url: str
    content_type: str
    data: bytes


def _is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("Use a full web address starting with http:// or https://.")
    if parts.username or parts.password:
        raise FetchError("Web addresses with a username or password aren't allowed.")
    if parts.port not in (None, 80, 443, 8080, 8443):
        raise FetchError("That port isn't allowed.")
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, parts.hostname, None)
    except socket.gaierror as exc:
        raise FetchError("That website couldn't be found.") from exc
    ips = {str(info[4][0]) for info in infos}
    if not ips or not all(_is_public(ip) for ip in ips):
        raise FetchError("That address points to a private network and can't be used.")


async def fetch_page(url: str, client: httpx.AsyncClient | None = None) -> FetchedPage:
    own = client is None
    http = client or httpx.AsyncClient(
        timeout=TIMEOUT_S,
        follow_redirects=False,
        headers={"User-Agent": "VoiceAgentPlatform-KnowledgeFetcher/1.0"},
    )
    try:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            await check_url(current)
            async with http.stream("GET", current) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    location = r.headers.get("location")
                    if not location:
                        raise FetchError("The website redirected without an address.")
                    current = urljoin(current, location)
                    continue
                if r.status_code != 200:
                    raise FetchError(f"The website answered with an error ({r.status_code}).")
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype not in ALLOWED_TYPES:
                    raise FetchError("That address isn't a web page or PDF.")
                body = bytearray()
                async for part in r.aiter_bytes():
                    body.extend(part)
                    if len(body) > MAX_BYTES:
                        raise FetchError("That page is too large (over 3 MB).")
                if ctype == "application/xhtml+xml":
                    ctype = "text/html"
                return FetchedPage(url=current, content_type=ctype, data=bytes(body))
        raise FetchError("The website redirected too many times.")
    except httpx.HTTPError as exc:
        raise FetchError("The website couldn't be reached.") from exc
    finally:
        if own:
            await http.aclose()
