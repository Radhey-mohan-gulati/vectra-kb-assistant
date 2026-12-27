"""Protection for a public server: access key, daily limits, size limit and browser security headers."""

import hmac
import re
import threading
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request

from app.config import Settings, get_settings

SettingsDep = Annotated[Settings, Depends(get_settings)]

MAX_BODY_BYTES = 64 * 1024
REQUEST_ID = re.compile(r"[A-Za-z0-9-]{1,64}")

# Only our own files may run. Google Fonts is the single outside source.
PAGE_POLICY = (
    "default-src 'self'; img-src 'self' data:; connect-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
# Swagger's own page loads its script from a CDN and starts it inline.
DOCS_POLICY = (
    "default-src 'self'; img-src 'self' data: https://fastapi.tiangolo.com; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Strict-Transport-Security": "max-age=31536000",
}


def security_headers(path: str) -> dict[str, str]:
    policy = DOCS_POLICY if path in ("/docs", "/docs/oauth2-redirect") else PAGE_POLICY
    return {**HEADERS, "Content-Security-Policy": policy}


def body_problem(request: Request) -> tuple[int, str] | None:
    """Refuse oversized uploads before reading them. Returns (status, message) or None."""
    if request.method not in ("POST", "PUT", "PATCH"):
        return None
    length = request.headers.get("content-length", "")
    if not length.isdigit():
        return 411, "Content-Length header is required."
    if int(length) > MAX_BODY_BYTES:
        return 413, "Request is too large."
    return None


def safe_request_id(value: str | None) -> str | None:
    """Accept a caller's request ID only if it is harmless to write into logs."""
    return value if value and REQUEST_ID.fullmatch(value) else None


def require_api_key(settings: SettingsDep, x_api_key: Annotated[str | None, Header()] = None) -> None:
    expected = settings.app_api_key
    if expected and not hmac.compare_digest((x_api_key or "").encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or wrong X-API-Key header")


class DailyLimit:
    """Counts messages per address and in total, so nobody can use up the free AI quota.

    The total is a second lock: an address can be faked, the total can't. Counts live in
    memory, which is enough for one small server.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._day = ""
        self._used: dict[str, int] = {}
        self._total = 0

    def allow(self, address: str, per_visitor: int, total: int) -> bool:
        today = datetime.now(UTC).date().isoformat()
        with self._lock:
            if today != self._day:
                self._day, self._used, self._total = today, {}, 0
            if self._total >= total or self._used.get(address, 0) >= per_visitor:
                return False
            self._used[address] = self._used.get(address, 0) + 1
            self._total += 1
            return True


daily_limit = DailyLimit()


def get_daily_limit() -> DailyLimit:
    return daily_limit


def within_daily_limit(
    request: Request, settings: SettingsDep, limit: Annotated[DailyLimit, Depends(get_daily_limit)]
) -> None:
    address = request.client.host if request.client else "unknown"
    if not limit.allow(address, settings.daily_messages_per_visitor, settings.daily_messages_total):
        raise HTTPException(
            status_code=429, detail="Today's demo limit is reached. Please come back tomorrow."
        )


# A random id the page creates per browser. It decides whose tickets you see.
Visitor = Annotated[str, Header(alias="X-Visitor-ID", pattern=r"^[A-Za-z0-9-]{8,64}$")]
