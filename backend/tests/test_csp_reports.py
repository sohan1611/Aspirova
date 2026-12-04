"""Exercise CSP report handling and the sanitized log contract."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from api.csp_reports import logger
from api.main import app, settings

client = TestClient(app)


def test_legacy_csp_report_logs_only_sanitized_fields(caplog) -> None:
    report = {
        "csp-report": {
            "violated-directive": "script-src-elem 'self' https://approved.example",
            "blocked-uri": "https://script.example:8443/private.js?key=private#fragment",
            "document-uri": "https://site.example/account?user=private#fragment",
            "original-policy": "script-src 'self'",
            "script-sample": "private sample",
            "user_id": "private id",
        },
    }
    with caplog.at_level(logging.INFO, logger=logger.name):
        response = client.post(
            "/csp-report",
            json=report,
            headers={
                "Content-Type": "application/csp-report; charset=utf-8",
                "X-Forwarded-For": "192.0.2.10",
            },
        )

    assert response.status_code == 204
    assert response.content == b""
    assert [json.loads(record.getMessage()) for record in caplog.records] == [
        {
            "violated-directive": "script-src-elem",
            "blocked-uri": "script.example",
            "document-uri": "/account",
        }
    ]


def test_reporting_api_batch_logs_one_line_per_csp_violation(caplog) -> None:
    report = [
        {
            "type": "csp-violation",
            "url": "https://site.example/pricing?secret=x",
            "body": {
                "effectiveDirective": "frame-src",
                "blockedURL": "https://frame.example/checkout?secret=x",
            },
        },
        {
            "type": "csp-violation",
            "body": {
                "effectiveDirective": "connect-src",
                "blockedURL": "http://192.0.2.10/health",
                "documentURL": "https://site.example/?secret=x",
            },
        },
        {"type": "deprecation", "body": {"id": "ignored"}},
    ]
    with caplog.at_level(logging.INFO, logger=logger.name):
        response = client.post(
            "/csp-report", json=report, headers={"Content-Type": "application/reports+json"}
        )

    assert response.status_code == 204
    assert [json.loads(record.getMessage()) for record in caplog.records] == [
        {
            "violated-directive": "frame-src",
            "blocked-uri": "frame.example",
            "document-uri": "/pricing",
        },
        {"violated-directive": "connect-src", "blocked-uri": None, "document-uri": "/"},
    ]


@pytest.mark.parametrize("media_type", ["application/csp-report", "application/reports+json"])
def test_rejects_oversize_streamed_reports(media_type, caplog) -> None:
    with caplog.at_level(logging.INFO, logger=logger.name):
        response = client.post(
            "/csp-report", content=iter([b" " * 8192] * 3), headers={"Content-Type": media_type}
        )
    assert response.status_code == 413
    assert not caplog.records


def test_csp_rate_limit_is_per_ip(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rate_limit_backend", "memory")
    monkeypatch.setattr(settings, "rate_limit_ip_csp_report_per_minute", 1)
    headers = {"Content-Type": "application/reports+json", "X-Forwarded-For": "192.0.2.10"}
    assert client.post("/csp-report", json=[], headers=headers).status_code == 204
    throttled = client.post("/csp-report", json=[], headers=headers)
    assert throttled.status_code == 429
    assert int(throttled.headers["retry-after"]) > 0
    headers["X-Forwarded-For"] = "192.0.2.11"
    assert client.post("/csp-report", json=[], headers=headers).status_code == 204


def test_uvicorn_access_log_omits_report_requests() -> None:
    def access_record(path: str) -> logging.LogRecord:
        return logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            "",
            0,
            '%s - "%s %s HTTP/%s" %d',
            ("192.0.2.10:1000", "POST", path, "1.1", 204),
            None,
        )

    access_log = logging.getLogger("uvicorn.access")
    assert not access_log.filter(access_record("/csp-report?user=private"))
    assert access_log.filter(access_record("/reports"))
