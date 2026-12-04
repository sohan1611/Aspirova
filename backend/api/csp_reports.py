"""Collect CSP violations without storing browser payloads."""

import ipaddress
import json
import logging
import re
from urllib.parse import SplitResult, urlsplit

from fastapi import APIRouter, HTTPException, Request, Response

router = APIRouter()
logger = logging.getLogger("uvicorn.error.csp_report")

_MAX_REPORT_BYTES = 16 * 1024
_DIRECTIVE = re.compile(r"[a-z][a-z-]{0,63}")
_HOSTNAME = re.compile(r"[a-z0-9.-]{1,253}")


class CSPReportAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn access logs include the client IP and request target.
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            return args[2].partition("?")[0] not in {"/csp-report", "/csp-report/"}
        return True


logging.getLogger("uvicorn.access").addFilter(CSPReportAccessFilter())


def _http_url(value: object) -> SplitResult | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        return url if url.scheme in {"http", "https"} and url.hostname else None
    except ValueError:
        return None


def _blocked_host(value: object) -> str | None:
    url = _http_url(value)
    host = url.hostname if url else None
    if not host or not _HOSTNAME.fullmatch(host):
        return None
    try:
        ipaddress.ip_address(host.rstrip("."))
    except ValueError:
        return host
    return None


def _log_report(directive: object, blocked: object, document: object) -> None:
    # Legacy browsers may append the policy's source list to the directive.
    name = directive.partition(" ")[0] if isinstance(directive, str) else ""
    if not _DIRECTIVE.fullmatch(name):
        return
    url = _http_url(document)
    logger.info(
        "%s",
        json.dumps(
            {
                "violated-directive": name,
                "blocked-uri": _blocked_host(blocked),
                "document-uri": (url.path or "/") if url else None,
            },
            separators=(",", ":"),
        ),
    )


@router.post("/csp-report", status_code=204)
async def receive_csp_report(request: Request) -> Response:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type not in {"application/csp-report", "application/reports+json"}:
        raise HTTPException(status_code=415, detail="Unsupported CSP report media type")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_REPORT_BYTES:
            raise HTTPException(status_code=413, detail="CSP report is too large")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(status_code=400, detail="Invalid CSP report JSON") from None

    if content_type == "application/csp-report" and isinstance(payload, dict):
        report = payload.get("csp-report")
        if isinstance(report, dict):
            _log_report(
                report.get("violated-directive") or report.get("effective-directive"),
                report.get("blocked-uri"),
                report.get("document-uri"),
            )
            return Response(status_code=204)
    if content_type == "application/reports+json" and isinstance(payload, list):
        for entry in payload:
            if isinstance(entry, dict) and entry.get("type") == "csp-violation":
                report = entry.get("body")
                if isinstance(report, dict):
                    _log_report(
                        report.get("effectiveDirective"),
                        report.get("blockedURL"),
                        report.get("documentURL") or entry.get("url"),
                    )
        return Response(status_code=204)
    raise HTTPException(status_code=400, detail="Invalid CSP report envelope")
