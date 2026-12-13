"""SSRF protection for the scraper: scheme, host, resolved-IP and allowlist checks."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal", "metadata", "instance-data"}
METADATA_IPS = {ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254")}


class UnsafeURL(ValueError):
    pass


def _ip_is_forbidden(ip: ipaddress._BaseAddress) -> bool:
    return (
        ip in METADATA_IPS
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def registrable_domain_matches(host: str, allowed_domain: str) -> bool:
    host = host.lower().rstrip(".")
    allowed_domain = allowed_domain.lower().lstrip(".")
    return host == allowed_domain or host.endswith("." + allowed_domain)


def validate_url(url: str, allowed_domains: list[str] | None = None, resolve: bool = True) -> str:
    """Raise UnsafeURL if the URL may not be fetched. Returns the normalised URL."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURL(f"unsupported scheme {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise UnsafeURL("credentials in URL are not allowed")
    host = (parsed.hostname or "").lower()
    if not host:
        raise UnsafeURL("missing host")
    if host in BLOCKED_HOSTNAMES or host.endswith(".local") or host.endswith(".internal"):
        raise UnsafeURL(f"blocked host {host}")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:  # not an IP literal (note: UnsafeURL subclasses ValueError, so raise outside the try)
        literal = None
    if literal is not None and _ip_is_forbidden(literal):
        raise UnsafeURL(f"forbidden address {host}")
    if allowed_domains is not None and not any(registrable_domain_matches(host, d) for d in allowed_domains):
        raise UnsafeURL(f"host {host} is not on the approved source allowlist")
    if resolve:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
        except socket.gaierror as exc:
            raise UnsafeURL(f"cannot resolve {host}") from exc
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if _ip_is_forbidden(ip):
                raise UnsafeURL(f"{host} resolves to forbidden address {ip}")
    return parsed.geturl()
