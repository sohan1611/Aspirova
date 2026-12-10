import pytest

from canary import classify

CHALLENGE = "challenged — expected for GitHub's datacenter IPs"


@pytest.mark.parametrize(
    ("status", "header", "body", "expected"),
    [
        (200, "", b"", ("ok", False)),
        (403, "challenge", b"", (CHALLENGE, False)),
        (403, "", b'<script src="/cdn-cgi/challenge-platform/">', (CHALLENGE, False)),
        (403, "", b"Forbidden", ("error", False)),
        (308, "", b"", ("error", False)),
        (404, "", b"", ("error", False)),
        (429, "challenge", b"", ("rate limited", True)),
        (503, "", b"", ("error", True)),
        (None, "", b"", ("connection error", True)),
    ],
)
def test_classify(status, header, body, expected) -> None:
    assert classify(status, header, body) == expected
