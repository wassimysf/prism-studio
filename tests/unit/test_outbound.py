"""Where PRISM may and may not send requests."""

from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from typing import Any

import pytest

from prism_studio.core.config import Settings
from prism_studio.core.errors import AppError, Invalid, UpstreamError
from prism_studio.net.outbound import BlockedDestination, OutboundClient, OutboundPolicy, OutboundRequest, check_address
from tests.upstream import upstream

STRICT = OutboundPolicy(allow_private=False)
LOCAL = OutboundPolicy(allow_private=True)


def build(tmp_path: Path, **values: Any) -> OutboundClient:
    return OutboundClient(Settings(data_dir=tmp_path, _env_file=None, **values))


@pytest.mark.parametrize(
    "address",
    ["169.254.169.254", "fe80::1", "::ffff:169.254.169.254", "fd00:ec2::254", "100.100.100.200", "168.63.129.16",
     "0.0.0.0", "224.0.0.1", "2002:a9fe:a9fe::1", "64:ff9b::a9fe:a9fe"],
)  # fmt: skip
def test_metadata_and_special_addresses_are_always_refused(address: str) -> None:
    for allow_private in (True, False):
        with pytest.raises(BlockedDestination):
            check_address(ipaddress.ip_address(address), allow_private=allow_private)


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.1.2.3", "192.168.1.1", "172.16.0.1", "::1", "fd12::1", "100.64.0.1", "::ffff:10.0.0.1"]
)
def test_private_addresses_need_permission(address: str) -> None:
    with pytest.raises(BlockedDestination):
        check_address(ipaddress.ip_address(address), allow_private=False)
    check_address(ipaddress.ip_address(address), allow_private=True)


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(address: str) -> None:
    check_address(ipaddress.ip_address(address), allow_private=False)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.org/x",
        "file:///etc/passwd",
        "example.org",
        "https://",
        "https://user:pass@example.org",
        "https://a:b/",
    ],
)
def test_malformed_urls(url: str) -> None:
    with pytest.raises(AppError):
        LOCAL.check_url(url)


def test_metadata_names_and_literals() -> None:
    for url in ("http://metadata.google.internal/x", "http://169.254.169.254/latest", "http://[::1]/"):
        with pytest.raises(BlockedDestination):
            STRICT.check_url(url)


def test_host_allow_list() -> None:
    policy = OutboundPolicy(allow_private=False, allowed_hosts=frozenset({"api.example.org", "*.corp.example"}))
    policy.check_url("https://api.example.org/v1")
    policy.check_url("https://gateway.corp.example/v1")
    for host in ("evil.example", "api.example.org.evil.example", "corp.example.evil"):
        with pytest.raises(BlockedDestination):
            policy.check_url(f"https://{host}/")


def test_a_name_that_points_inside_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """DNS rebinding: the URL looks public but resolves to a private or metadata address."""

    def fake(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        inside = {"rebind.example": "10.0.0.5", "metadata.example": "169.254.169.254"}[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (inside, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    client = build(tmp_path, outbound_allow_private=False)
    with pytest.raises(BlockedDestination):
        client.send(OutboundRequest("GET", "https://rebind.example/"), max_bytes=100)
    relaxed = build(tmp_path, outbound_allow_private=True)
    with pytest.raises(BlockedDestination):
        relaxed.send(OutboundRequest("GET", "https://metadata.example/"), max_bytes=100)


def test_a_credential_never_travels_unencrypted_over_the_internet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda h, p, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", p))]
    )
    with pytest.raises(Invalid, match="https://"):
        build(tmp_path).send(OutboundRequest("GET", "http://example.org/", carries_secret=True), max_bytes=100)


def test_requests_really_arrive(tmp_path: Path) -> None:
    with upstream(lambda call: (200, {"echo": call.body})) as server:
        request = OutboundRequest("POST", f"{server.url}/a?x=1", {"X-Test": "yes"}, {"y": "2 3"}, {"n": 1})
        reply = build(tmp_path).send(request, max_bytes=1000)
        assert reply.json() == {"echo": {"n": 1}}
        call = server.calls[0]
        assert (call.path, call.query, call.headers["x-test"]) == ("/a", {"x": "1", "y": "2 3"}, "yes")


def test_redirects_and_large_replies_are_refused(tmp_path: Path) -> None:
    client = build(tmp_path)
    with (
        upstream(lambda call: (302, {}, {"Location": "http://169.254.169.254/"})) as server,
        pytest.raises(UpstreamError, match="redirect"),
    ):
        client.send(OutboundRequest("GET", server.url), max_bytes=1000)
    with upstream(lambda call: (200, b"x" * 5000)) as server, pytest.raises(UpstreamError, match="larger"):
        client.send(OutboundRequest("GET", server.url), max_bytes=1000)


def test_connection_problems_are_explained(tmp_path: Path) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    with pytest.raises(UpstreamError, match="Could not connect"):
        build(tmp_path).send(OutboundRequest("GET", f"http://127.0.0.1:{port}/"), max_bytes=10)
    secret = "line\nbreak"
    with pytest.raises(AppError) as caught:
        build(tmp_path).send(
            OutboundRequest("GET", f"http://127.0.0.1:{port}/", {"Authorization": secret}), max_bytes=10
        )
    assert secret not in caught.value.message
