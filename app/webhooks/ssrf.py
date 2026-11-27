"""Protection SSRF (OWASP API7) : en live, une URL de webhook ne peut pas viser le réseau interne."""

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

from app.errors import ApiError


def _bad(detail: str) -> ApiError:
    return ApiError(422, "invalid_webhook_url", "Unprocessable", detail)


def is_blocked_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%")[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


async def resolve_host(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise _bad("Host cannot be resolved") from None
    return sorted({str(i[4][0]) for i in infos})


async def validate_webhook_url(url: str, livemode: bool) -> None:
    try:
        parsed = urlparse(url)
        host_or_none = parsed.hostname
        port = parsed.port  # lève ValueError si le port est invalide
    except ValueError:
        raise _bad("Malformed URL") from None
    if parsed.scheme not in ("http", "https") or not host_or_none:
        raise _bad("URL must be http(s) with a host")
    if parsed.username or parsed.password:
        raise _bad("Credentials in URL are not allowed")
    if not livemode:
        return  # en test, on autorise localhost / merchant-demo
    host = host_or_none
    if host.lower() == "localhost" or host.lower().endswith(".localhost"):
        raise _bad("Private or local addresses are not allowed")
    ips = await resolve_host(host, port or (443 if parsed.scheme == "https" else 80))
    if not ips or any(is_blocked_ip(ip) for ip in ips):
        raise _bad("Private or local addresses are not allowed")
