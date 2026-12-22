"""The only way PRISM makes outbound HTTP requests.

Administrators can point PRISM at any API, so this module enforces where requests may go:

* names are resolved here and the connection is made to the address that was checked, which
  defeats DNS rebinding;
* cloud metadata and other link-local addresses are always refused;
* private networks are refused unless explicitly allowed;
* redirects are not followed and responses are size-limited.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import ssl
import typing
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import certifi
import httpcore
import httpx

from prism_studio import __version__
from prism_studio.core.config import Settings
from prism_studio.core.errors import Invalid, UpstreamError

METADATA_ADDRESSES = {
    ipaddress.ip_address("fd00:ec2::254"),  # AWS IMDS over IPv6
    ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud
    ipaddress.ip_address("168.63.129.16"),  # Azure wire server
}
METADATA_NAMES = {"metadata.google.internal", "metadata", "instance-data"}
SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class BlockedDestination(UpstreamError):
    status = 422
    code = "destination_blocked"


def _unwrap(address: IPAddress) -> IPAddress:
    """See through IPv4-mapped, 6to4 and NAT64 forms such as ::ffff:169.254.169.254."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return address.ipv4_mapped
        if address.sixtofour:
            return address.sixtofour
        if address in ipaddress.ip_network("64:ff9b::/96"):
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def is_private(address: IPAddress) -> bool:
    return address.is_private or address.is_loopback or address in SHARED_ADDRESS_SPACE


def check_address(address: IPAddress, *, allow_private: bool) -> None:
    address = _unwrap(address)
    if address.is_link_local or address in METADATA_ADDRESSES:
        raise BlockedDestination("Link-local and cloud metadata addresses are never allowed.")
    unusable = address.is_reserved and not address.is_loopback  # Python counts ::1 as reserved
    if address.is_unspecified or address.is_multicast or unusable:
        raise BlockedDestination("This address cannot be used as a destination.")
    if is_private(address) and not allow_private:
        raise BlockedDestination(
            "This address is on a private network. An operator can allow it with "
            "PRISM_OUTBOUND_ALLOW_PRIVATE=true or PRISM_OUTBOUND_ALLOWED_HOSTS."
        )


@dataclass(frozen=True)
class OutboundPolicy:
    allow_private: bool
    allowed_hosts: frozenset[str] = frozenset()

    def host_is_listed(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return any(
            host == entry or (entry.startswith("*.") and host.endswith(entry[1:])) for entry in self.allowed_hosts
        )

    def check_url(self, url: str) -> None:
        """Checks that need no DNS lookup, so mistakes are reported when a URL is saved."""
        try:
            parts = urlsplit(url)
            host, _ = (parts.hostname or "").lower(), parts.port
        except ValueError as exc:
            raise Invalid("The URL is not valid.") from exc
        if parts.scheme not in {"http", "https"} or not host:
            raise Invalid("Enter a full URL that starts with https:// or http://.")
        if parts.username or parts.password:
            raise Invalid("Do not put credentials in the URL. Use the credential field.")
        if host in METADATA_NAMES:
            raise BlockedDestination("Cloud metadata services are never allowed.")
        if self.allowed_hosts and not self.host_is_listed(host):
            raise BlockedDestination(f"{host} is not in PRISM_OUTBOUND_ALLOWED_HOSTS.")
        literal = _literal(host)
        if literal:
            check_address(literal, allow_private=self.permits_private(host))

    def permits_private(self, host: str) -> bool:
        return self.allow_private or self.host_is_listed(host)

    def resolve(self, host: str, port: int) -> list[str]:
        """Resolve and check. Every returned address is safe to connect to."""
        try:
            found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError) as exc:
            raise UpstreamError(f"The host name {host} could not be found.") from exc
        addresses = list(dict.fromkeys(str(entry[4][0]).split("%")[0] for entry in found))
        for address in addresses:  # one bad record is enough to refuse the name
            check_address(ipaddress.ip_address(address), allow_private=self.permits_private(host))
        return addresses


def _literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


class _CheckedBackend(httpcore.NetworkBackend):
    """Connects only to addresses the policy accepted."""

    def __init__(self, policy: OutboundPolicy) -> None:
        self._policy = policy
        self._inner = httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        error: Exception | None = None
        for address in self._policy.resolve(host, port):
            try:
                return self._inner.connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
        raise error or httpcore.ConnectError(f"No address for {host}")


class _Body(httpx.SyncByteStream):
    def __init__(self, stream: Iterable[bytes]) -> None:
        self._stream = stream

    def __iter__(self) -> typing.Iterator[bytes]:
        try:
            yield from self._stream
        except httpcore.TimeoutException as exc:
            raise httpx.ReadTimeout(str(exc)) from exc
        except httpcore.NetworkError as exc:
            raise httpx.ReadError(str(exc)) from exc
        except httpcore.ProtocolError as exc:
            raise httpx.RemoteProtocolError(str(exc)) from exc

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if close:
            close()


class _CheckedTransport(httpx.BaseTransport):
    def __init__(self, policy: OutboundPolicy, context: ssl.SSLContext) -> None:
        self._pool = httpcore.ConnectionPool(ssl_context=context, network_backend=_CheckedBackend(policy))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        assert isinstance(request.stream, httpx.SyncByteStream)
        inner = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            response = self._pool.handle_request(inner)
        except httpcore.TimeoutException as exc:
            raise httpx.ConnectTimeout(str(exc), request=request) from exc
        except (httpcore.NetworkError, httpcore.ProtocolError, httpcore.UnsupportedProtocol) as exc:
            raise httpx.ConnectError(str(exc), request=request) from exc
        return httpx.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_Body(typing.cast("Iterable[bytes]", response.stream)),
            extensions=response.extensions,
        )

    def close(self) -> None:
        self._pool.close()


@dataclass
class Reply:
    status: int
    headers: httpx.Headers
    body: bytes

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise UpstreamError("The API replied with something that is not JSON.") from exc


@dataclass
class OutboundRequest:
    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    params: Mapping[str, str] = field(default_factory=dict)
    json_body: Any = None
    carries_secret: bool = False


class OutboundClient:
    def __init__(self, settings: Settings) -> None:
        self.policy = OutboundPolicy(
            allow_private=settings.allow_private_outbound,
            allowed_hosts=frozenset(settings.outbound_allowed_hosts),
        )
        context = ssl.create_default_context(cafile=certifi.where())
        if settings.outbound_ca_bundle:
            context.load_verify_locations(cafile=settings.outbound_ca_bundle)
        transport: httpx.BaseTransport
        if settings.outbound_proxy:
            # The company proxy resolves names and enforces egress rules; URL checks still apply.
            transport = httpx.HTTPTransport(verify=context, proxy=settings.outbound_proxy)
        else:
            transport = _CheckedTransport(self.policy, context)
        self._client = httpx.Client(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(settings.outbound_timeout_seconds, connect=15),
            headers={"User-Agent": f"prism-studio/{__version__}", "Accept": "application/json, */*;q=0.5"},
        )

    def close(self) -> None:
        self._client.close()

    def _is_internal(self, host: str) -> bool:
        return all(is_private(ipaddress.ip_address(a)) for a in self.policy.resolve(host, 80))

    def send(self, request: OutboundRequest, *, max_bytes: int) -> Reply:
        self.policy.check_url(request.url)
        parts = urlsplit(request.url)
        host = parts.hostname or ""
        if request.carries_secret and parts.scheme == "http" and not self._is_internal(host):
            raise Invalid(f"Use https:// for {host}. A credential must not cross the internet unencrypted.")
        try:
            built = self._client.build_request(
                request.method,
                httpx.URL(request.url).copy_merge_params(dict(request.params)),
                headers=dict(request.headers),
                json=request.json_body,
            )
            response = self._client.send(built, stream=True)
            try:
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise UpstreamError(f"The reply from {host} is larger than {max_bytes // (1024 * 1024)} MB.")
            finally:
                response.close()
        except httpx.TimeoutException as exc:
            raise UpstreamError(f"{host} did not answer in time.", code="upstream_timeout") from exc
        except (httpx.InvalidURL, UnicodeError) as exc:
            raise Invalid("The URL is not valid.") from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(f"Could not connect to {host}.", code="upstream_unreachable") from exc
        except ValueError as exc:  # for example an illegal header value; never echo it
            raise Invalid("A header or credential contains characters that cannot be sent.") from exc
        if 300 <= response.status_code < 400:
            raise UpstreamError(f"{host} answered with a redirect. Enter the final URL instead.")
        return Reply(response.status_code, response.headers, bytes(body))
