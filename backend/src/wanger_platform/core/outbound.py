"""HTTP to addresses that other people choose (webhooks, probes), with SSRF protection.

The host is resolved once, every address is checked, and the connection goes to the checked address. Resolving
again at connect time would let DNS rebinding swap in an internal address.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx

from wanger_platform.core.config import get_settings


class UnsafeTarget(ValueError):
    pass


def check_url(url: str) -> tuple[str, int]:
    """Static checks, used when a URL is registered."""
    parts = urlsplit(url)
    private_ok = get_settings().allow_private_targets
    if parts.scheme != "https" and not (private_ok and parts.scheme == "http"):
        raise UnsafeTarget("the URL must use https")
    if not parts.hostname or parts.username or parts.password or parts.fragment:
        raise UnsafeTarget("the URL must have a host and no credentials or fragment")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise UnsafeTarget("the port is not valid") from exc
    if not private_ok and port not in (443, 8443):
        raise UnsafeTarget("only ports 443 and 8443 are allowed")
    return parts.hostname, port


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped or ip.sixtofour
        if embedded is not None:
            return is_public(str(embedded))
        if ip in ipaddress.ip_network("64:ff9b::/96"):  # NAT64
            return False
    return ip.is_global and not ip.is_multicast


async def resolve(host: str, port: int) -> str:
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeTarget("the host does not resolve") from exc
    addresses = [str(item[4][0]) for item in found]
    if not get_settings().allow_private_targets and not all(is_public(a) for a in addresses):
        raise UnsafeTarget("the host resolves to a non-public address")
    return addresses[0]


async def request(
    method: str,
    url: str,
    *,
    content: bytes = b"",
    headers: dict[str, str] | None = None,
    timeout: float = 10,
) -> int:
    """Send a request and return only the status: response bodies of foreign hosts are never read or stored."""
    host, port = check_url(url)
    address = await resolve(host, port)
    target = httpx.URL(url).copy_with(host=address)
    host_header = host if port in (80, 443) else f"{host}:{port}"
    async with (
        httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client,
        client.stream(
            method,
            target,
            content=content,
            headers={"User-Agent": "Wanger-Platform/1", **(headers or {}), "Host": host_header},
            extensions={"sni_hostname": host},
        ) as response,
    ):
        return response.status_code
