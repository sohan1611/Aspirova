"""Connect to public addresses only, including on redirects."""

import socket
from collections.abc import Iterable
from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address
from time import monotonic

import httpcore
import httpx

_EMBEDDED_V4 = (
    IPv6Network("::/96"),  # IPv4-compatible
    IPv6Network("::ffff:0:0:0/96"),  # IPv4-translated
    IPv6Network("64:ff9b::/96"),  # NAT64
)
_LOCAL_NAT64 = IPv6Network("64:ff9b:1::/48")


def is_public_address(address: str) -> bool:
    ip = ip_address(address)
    addresses = [ip]
    if isinstance(ip, IPv6Address):
        # A globally routed tunnel or translator can still target a private IPv4.
        if ip in _LOCAL_NAT64:
            return False
        if any(ip in prefix for prefix in _EMBEDDED_V4):
            addresses.append(IPv4Address(ip.packed[-4:]))
        if mapped := ip.ipv4_mapped or ip.sixtofour:
            addresses.append(mapped)
        if teredo := ip.teredo:
            addresses.extend(teredo)
    return all(addr.is_global and not addr.is_multicast for addr in addresses)


class PublicOnlyBackend(httpcore.SyncBackend):
    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        deadline = None if timeout is None else monotonic() + timeout
        try:
            answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = [answer[4][0] for answer in answers]
            if not addresses or not all(map(is_public_address, addresses)):
                raise httpcore.ConnectError("Expected only public addresses")
        except (OSError, ValueError) as exc:
            raise httpcore.ConnectError("Could not resolve host") from exc

        # Pin the TCP connection to a checked address. httpcore still uses the
        # original hostname for TLS, even if DNS changes before the handshake.
        last_error = None
        for address in addresses:
            remaining = None if deadline is None else deadline - monotonic()
            if remaining is not None and remaining <= 0:
                break
            try:
                return super().connect_tcp(
                    address,
                    port,
                    timeout=remaining,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise httpcore.ConnectTimeout("Connection timed out during DNS resolution")


def public_client(**kwargs) -> httpx.Client:
    transport = httpx.HTTPTransport()
    # HTTPX has no public hook for supplying an httpcore network backend.
    transport._pool._network_backend = PublicOnlyBackend()
    return httpx.Client(transport=transport, trust_env=False, **kwargs)
