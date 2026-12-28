"""Exercise real HTTPX requests with DNS and TCP replaced at the socket boundary."""

import gzip
import socket
from unittest.mock import Mock

import httpcore
import httpx
import pytest

from core import public_http
from core.public_http import PublicOnlyBackend, public_client
from pipeline.destination_check import public_dns
from pipeline.programme_verification import MAX_PAGE_BYTES, CalendarPageFetcher, CalendarPageResult


def _answers(*addresses):
    return [
        (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
        for ip in addresses
    ]


@pytest.fixture
def network(monkeypatch):
    resolve = Mock(return_value=_answers("8.8.8.8"))
    connect = Mock()
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    return resolve, connect


@pytest.mark.parametrize(
    "addresses",
    [
        (),
        ("10.0.0.1",),
        ("127.0.0.1",),
        ("169.254.169.254",),
        ("224.0.0.1",),
        ("0.0.0.0",),
        ("::",),
        ("::1",),
        ("ff02::1",),
        ("::192.168.1.1",),
        ("::ffff:192.168.1.1",),
        ("::ffff:0:192.168.1.1",),
        ("2002:0a00:0001::",),
        ("2001:0:808:808:0:0:f5ff:fffe",),  # Teredo client 10.0.0.1
        ("64:ff9b::a9fe:a9fe",),
        ("64:ff9b:1::7f00:1",),
        ("8.8.8.8", "192.168.1.1"),
    ],
)
def test_refuses_the_whole_answer_before_connecting(network, addresses):
    resolve, connect = network
    resolve.return_value = _answers(*addresses)
    assert not public_dns("jobs.test", 443)
    with pytest.raises(httpcore.ConnectError):
        PublicOnlyBackend().connect_tcp("jobs.test", 443)
    connect.assert_not_called()


def test_resolver_failure_is_a_connect_error(network):
    resolve, connect = network
    resolve.side_effect = socket.gaierror("no such name")
    assert not public_dns("jobs.test", 443)
    with pytest.raises(httpcore.ConnectError):
        PublicOnlyBackend().connect_tcp("jobs.test", 443)
    connect.assert_not_called()


def test_connects_to_checked_address_but_keeps_hostname(network, monkeypatch):
    resolve, connect = network
    stream = httpcore.MockStream([b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"])
    stream.start_tls = Mock(wraps=stream.start_tls)
    connect.return_value = stream
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.test:8080")
    with public_client() as client:
        response = client.get("https://jobs.test/open")
    assert response.status_code == 200
    assert response.request.headers["host"] == "jobs.test"
    assert stream.start_tls.call_args.kwargs["server_hostname"] == "jobs.test"
    resolve.assert_called_once_with("jobs.test", 443, type=socket.SOCK_STREAM)
    assert connect.call_args.args == ("8.8.8.8", 443)


def test_fallback_uses_remaining_time(network, monkeypatch):
    resolve, connect = network
    resolve.return_value = _answers("8.8.8.8", "2606:4700:4700::1111")
    stream = httpcore.MockStream([])
    connect.side_effect = [httpcore.ConnectError("first"), stream]
    monkeypatch.setattr(public_http, "monotonic", Mock(side_effect=[0, 1, 3]))
    assert PublicOnlyBackend().connect_tcp("jobs.test", 443, timeout=5) is stream
    assert [(call.args[0], call.kwargs["timeout"]) for call in connect.call_args_list] == [
        ("8.8.8.8", 4),
        ("2606:4700:4700::1111", 2),
    ]


def test_all_failed_raises_last_error(network):
    resolve, connect = network
    resolve.return_value = _answers("8.8.8.8", "1.1.1.1")
    connect.side_effect = [httpcore.ConnectError("first"), httpcore.ConnectTimeout("last")]
    with pytest.raises(httpcore.ConnectTimeout, match="last"):
        PublicOnlyBackend().connect_tcp("jobs.test", 443)


def test_exhausted_budget_stops_before_next_address(network, monkeypatch):
    resolve, connect = network
    resolve.return_value = _answers("8.8.8.8", "1.1.1.1")
    connect.side_effect = httpcore.ConnectTimeout("first")
    monkeypatch.setattr(public_http, "monotonic", Mock(side_effect=[0, 1, 5]))
    with pytest.raises(httpcore.ConnectTimeout, match="first"):
        PublicOnlyBackend().connect_tcp("jobs.test", 443, timeout=5)
    connect.assert_called_once()


def test_redirect_to_private_host_is_refused(network):
    resolve, connect = network
    resolve.side_effect = [_answers("8.8.8.8"), _answers("10.0.0.1")]
    connect.return_value = httpcore.MockStream(
        [b"HTTP/1.1 302 Found\r\nLocation: http://internal.test/\r\nContent-Length: 0\r\n\r\n"]
    )
    with public_client(follow_redirects=True) as client, pytest.raises(httpx.ConnectError):
        client.get("https://jobs.test/open")
    assert [call.args[0] for call in resolve.call_args_list] == ["jobs.test", "internal.test"]
    connect.assert_called_once()


@pytest.mark.parametrize("robots", [False, True])
def test_calendar_stops_at_size_limit(robots):
    def chunks():
        yield b"x" * MAX_PAGE_BYTES
        yield b"x"
        pytest.fail("read past the size limit")

    def respond(request):
        if request.url.path == "/robots.txt" and not robots:
            return httpx.Response(404)
        if robots:
            assert request.url.path == "/robots.txt"
        return httpx.Response(200, content=chunks())

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = CalendarPageFetcher(client, sleeper=lambda _: None).fetch("https://jobs.test/")
    expected = "robots_unreachable" if robots else "too_large"
    assert result == CalendarPageResult("inconclusive", error_class=expected)


def test_calendar_decodes_compressed_body_once():
    def respond(request):
        text = b"User-agent: *\nAllow: /" if request.url.path == "/robots.txt" else b"apply"
        return httpx.Response(
            200, headers={"content-encoding": "gzip"}, content=[gzip.compress(text)]
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = CalendarPageFetcher(client, sleeper=lambda _: None).fetch("https://jobs.test/")
    assert result == CalendarPageResult("alive", "apply")
