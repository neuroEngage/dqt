"""Host policy validation and DNS-rebinding protection for source connections."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
ResolverFn = Callable[[str, int], list[str]]

# Cloud metadata endpoints (AWS/GCP/Azure/Alibaba)
_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "169.254.169.254",
        "100.100.100.200",
        "fd00:ec2::254",
    }
)


@dataclass(frozen=True, slots=True)
class HostPolicyConfig:
    """Configuration for host validation and DNS resolution."""

    allow_private_hosts: bool = False
    allow_list: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedHost:
    """Result of validating and resolving a target host once."""

    hostname: str
    ip_address: str
    port: int
    is_ipv6: bool


def normalize_hostname(host: str) -> str:
    """Normalize a hostname or IP literal.

    Strips whitespace, IPv6 brackets (``[::1]`` -> ``::1``), and trailing DNS dots
    (``db.example.com.`` -> ``db.example.com``). Raises ``VALIDATION_ERROR`` on empty host.
    """
    cleaned = host.strip()
    if not cleaned:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Host must not be empty")
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1].strip()
    if cleaned.endswith(".") and len(cleaned) > 1:
        cleaned = cleaned.rstrip(".")
    if not cleaned:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Host must not be empty")
    return cleaned


def default_dns_resolver(hostname: str, port: int) -> list[str]:
    """Resolve ``hostname`` once via ``socket.getaddrinfo`` and return unique IP strings."""
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError(
            ErrorCode.HOST_UNREACHABLE,
            f"Unknown or unresolvable host: {hostname}",
            {"host": hostname, "reason": str(exc)},
        ) from exc

    ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        raw_ip = str(sockaddr[0])
        # Strip IPv6 zone ID if present (e.g. fe80::1%eth0)
        ip_str = raw_ip.split("%", 1)[0]
        if ip_str not in seen:
            seen.add(ip_str)
            ips.append(ip_str)
    if not ips:
        raise AppError(
            ErrorCode.HOST_UNREACHABLE,
            f"DNS returned no addresses for host: {hostname}",
            {"host": hostname},
        )
    return ips


def _parse_ip(value: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _is_allow_listed(hostname: str, ip: IPAddress, allow_list: Sequence[str]) -> bool:
    host_lower = hostname.lower()
    for entry in allow_list:
        norm = entry.strip().lower().rstrip(".")
        if not norm:
            continue
        if norm == host_lower:
            return True
        if "/" in norm:
            try:
                net = ipaddress.ip_network(norm, strict=False)
                if ip in net:
                    return True
            except ValueError:
                continue
        else:
            entry_ip = _parse_ip(norm)
            if entry_ip is not None and entry_ip == ip:
                return True
    return False


def _validate_ip(ip: IPAddress, hostname: str, policy: HostPolicyConfig) -> None:
    # Unwrap IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1)
    effective_ip: IPAddress = ip
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        effective_ip = ip.ipv4_mapped

    if _is_allow_listed(hostname, effective_ip, policy.allow_list):
        return

    if effective_ip.is_loopback:
        raise AppError(
            ErrorCode.HOST_UNREACHABLE,
            f"Connection to loopback address is blocked: {effective_ip}",
            {"host": hostname, "ip": str(effective_ip), "reason": "loopback"},
        )
    if effective_ip.is_link_local:
        raise AppError(
            ErrorCode.HOST_UNREACHABLE,
            f"Connection to link-local/metadata address is blocked: {effective_ip}",
            {"host": hostname, "ip": str(effective_ip), "reason": "link_local"},
        )
    if effective_ip.is_multicast or effective_ip.is_unspecified or effective_ip.is_reserved:
        raise AppError(
            ErrorCode.HOST_UNREACHABLE,
            f"Connection to non-routable address is blocked: {effective_ip}",
            {"host": hostname, "ip": str(effective_ip), "reason": "non_routable"},
        )
    if effective_ip.is_private and not policy.allow_private_hosts:
        raise AppError(
            ErrorCode.HOST_UNREACHABLE,
            f"Connection to private network address is blocked: {effective_ip}",
            {"host": hostname, "ip": str(effective_ip), "reason": "private"},
        )


def resolve_and_validate_host(
    host: str,
    port: int,
    *,
    policy: HostPolicyConfig | None = None,
    resolver: ResolverFn = default_dns_resolver,
) -> ResolvedHost:
    """Validate a host against SSRF / host-policy rules and resolve DNS once.

    Edge cases:
    - Handles IPv6 literals (with or without brackets) and trailing-dot hostnames.
    - Blocks cloud metadata hostnames even before DNS resolution unless allow-listed.
    - Validates *all* resolved IPs so DNS-rebinding responses mixing public + private IPs fail.
    - Returns the first validated IP so callers can pin ``hostaddr`` and prevent rebinding.
    """
    cfg = policy or HostPolicyConfig()
    hostname = normalize_hostname(host)

    if hostname.lower() in _METADATA_HOSTS and not any(
        e.strip().lower().rstrip(".") == hostname.lower() for e in cfg.allow_list
    ):
        raise AppError(
            ErrorCode.HOST_UNREACHABLE,
            f"Connection to metadata host is blocked: {hostname}",
            {"host": hostname, "reason": "metadata"},
        )

    literal_ip = _parse_ip(hostname)
    if literal_ip is not None:
        _validate_ip(literal_ip, hostname, cfg)
        return ResolvedHost(
            hostname=hostname,
            ip_address=str(literal_ip),
            port=port,
            is_ipv6=isinstance(literal_ip, ipaddress.IPv6Address),
        )

    resolved_ips = resolver(hostname, port)
    parsed_ips: list[IPAddress] = []
    for raw_ip in resolved_ips:
        ip = _parse_ip(raw_ip)
        if ip is None:
            raise AppError(
                ErrorCode.HOST_UNREACHABLE,
                f"Resolver returned invalid IP address for {hostname}: {raw_ip}",
                {"host": hostname},
            )
        _validate_ip(ip, hostname, cfg)
        parsed_ips.append(ip)

    chosen = parsed_ips[0]
    return ResolvedHost(
        hostname=hostname,
        ip_address=str(chosen),
        port=port,
        is_ipv6=isinstance(chosen, ipaddress.IPv6Address),
    )
