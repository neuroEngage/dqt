"""Tests for host_policy SSRF and DNS-rebinding protection (T2.4)."""

from __future__ import annotations

import pytest

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError
from dq.sources.domain.host_policy import (
    HostPolicyConfig,
    normalize_hostname,
    resolve_and_validate_host,
)


@pytest.mark.unit
@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.0.1.1",
        "::1",
        "[::1]",
        "::ffff:127.0.0.1",
        "169.254.169.254",
        "fe80::1",
        "metadata.google.internal",
        "metadata.google.internal.",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.10",
        "0.0.0.0",
    ],
)
def test_blocks_loopback_link_local_metadata_and_private(host: str) -> None:
    with pytest.raises(AppError) as exc_info:
        resolve_and_validate_host(host, 5432, resolver=lambda _h, _p: ["93.184.216.34"])
    assert exc_info.value.code == ErrorCode.HOST_UNREACHABLE


@pytest.mark.unit
def test_trailing_dot_and_ipv6_public_allowed() -> None:
    calls = 0

    def fake_resolver(hostname: str, _port: int) -> list[str]:
        nonlocal calls
        calls += 1
        assert hostname == "db.example.com"
        return ["93.184.216.34"]

    res = resolve_and_validate_host("db.example.com.", 5432, resolver=fake_resolver)
    assert res.hostname == "db.example.com"
    assert res.ip_address == "93.184.216.34"
    assert calls == 1

    res_v6 = resolve_and_validate_host("[2606:4700:4700::1111]", 5432)
    assert res_v6.is_ipv6 is True
    assert res_v6.ip_address == "2606:4700:4700::1111"


@pytest.mark.unit
def test_dns_rebinding_mixed_public_and_private_rejected() -> None:
    def rebinding_resolver(_h: str, _p: int) -> list[str]:
        return ["93.184.216.34", "169.254.169.254"]

    with pytest.raises(AppError) as exc_info:
        resolve_and_validate_host("evil.example.com", 5432, resolver=rebinding_resolver)
    assert exc_info.value.code == ErrorCode.HOST_UNREACHABLE


@pytest.mark.unit
def test_admin_allow_list_and_allow_private_hosts() -> None:
    # Private range allowed when allow_private_hosts=True
    res = resolve_and_validate_host(
        "internal.corp.",
        5432,
        policy=HostPolicyConfig(allow_private_hosts=True),
        resolver=lambda _h, _p: ["10.20.30.40"],
    )
    assert res.ip_address == "10.20.30.40"

    # Loopback still blocked even when allow_private_hosts=True unless explicitly allow-listed
    with pytest.raises(AppError):
        resolve_and_validate_host(
            "127.0.0.1",
            5432,
            policy=HostPolicyConfig(allow_private_hosts=True),
        )

    # Explicit CIDR allow-list allows specific host
    res2 = resolve_and_validate_host(
        "10.20.30.40",
        5432,
        policy=HostPolicyConfig(allow_list=("10.20.0.0/16",)),
    )
    assert res2.ip_address == "10.20.30.40"


@pytest.mark.unit
def test_empty_host_rejected() -> None:
    with pytest.raises(AppError) as exc_info:
        normalize_hostname("   ")
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR
