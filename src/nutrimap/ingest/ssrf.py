"""SSRF protection: scheme allowlist, credential rejection, DNS resolution with
validation of ALL addresses, blocklists for private/link-local/metadata ranges (spec §1).

connect-time re-validation lives in fetcher.ValidatingBackend (anti-DNS-rebinding).
"""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

BLOCKED_NETS = [
    ipaddress.ip_network(n)
    for n in [
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
        "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
        "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
        "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8", "2001:db8::/32",
    ]
]

ALLOWED_SCHEMES = {"http", "https"}


class SSRFBlocked(Exception):
    pass


def validate_ip(ip: str) -> None:
    addr = ipaddress.ip_address(ip)
    for net in BLOCKED_NETS:
        if addr in net:
            raise SSRFBlocked(f"blocked address: {ip} ({net})")


@dataclass
class ValidatedUrl:
    url: str
    host: str
    ips: list[str]


def validate_url(url: str) -> ValidatedUrl:
    p = urlparse(url)
    if p.scheme not in ALLOWED_SCHEMES:
        raise SSRFBlocked(f"unsupported scheme: {p.scheme!r}")
    if p.username or p.password:
        raise SSRFBlocked("credentials in URL are not allowed")
    host = p.hostname
    if not host:
        raise SSRFBlocked("missing host")
    if host in ("localhost",) or host.endswith(".localhost") or host.endswith(".local") or host.endswith(".internal"):
        raise SSRFBlocked(f"blocked host: {host}")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise SSRFBlocked(f"dns failure: {e}") from e
    ips: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise SSRFBlocked("no addresses resolved")
    for ip in ips:
        validate_ip(ip)
    return ValidatedUrl(url=url, host=host, ips=ips)


def resolve_and_validate_host(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None)
    ips: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in ips:
            ips.append(ip)
    for ip in ips:
        validate_ip(ip)
    return ips
