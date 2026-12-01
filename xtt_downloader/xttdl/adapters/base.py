"""Common adapter plumbing.

Each platform adapter is independent (own module, own error handling); this
file only holds helpers both use: running gallery-dl extractors in-process and
translating library errors into user-facing reasons.
"""
from __future__ import annotations

import calendar
import datetime as _dt
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Callable, Iterator

from ..models import (AuthRequired, Forbidden, NetworkError, NotFound, PostRec,
                      RateLimited, Target, VerificationRequired, XttError)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")

_GDL_LOCK = threading.RLock()
_gdl_ready = False


def gdl():
    """Import gallery-dl once with no user config files (we never read the
    user's own gallery-dl config, so behaviour is predictable)."""
    global _gdl_ready
    from gallery_dl import config
    with _GDL_LOCK:
        if not _gdl_ready:
            config.clear()
            config.set((), "user-agent", UA)
            _gdl_ready = True
    return config


@dataclass
class CollectState:
    """Mutable state the collector shares with an adapter run."""
    cursor: dict | None = None             # adapter-specific resume point
    should_stop: Callable[[], bool] = lambda: False
    log: Callable[[str, str], None] = lambda level, msg: None
    pages: int = 0
    exhausted: bool = False                # set when the source said "no more"
    extra: dict = field(default_factory=dict)


HOMEPAGES = {"x": "https://x.com/", "tiktok": "https://www.tiktok.com/"}


def network_ok(platform, timeout=8) -> bool:
    """Can we reach the platform at all?  Used to tell a network outage apart
    from a real extraction error when a library reports something vague."""
    import requests
    try:
        requests.head(HOMEPAGES[getattr(platform, "value", platform)], timeout=timeout,
                      headers={"User-Agent": UA}, allow_redirects=False)
        return True
    except Exception:  # noqa: BLE001
        return False


def classify(e: BaseException, platform) -> XttError:
    """map_error + outage detection for unclassified errors."""
    err = map_error(e)
    if type(err) is XttError and not network_ok(platform):
        return NetworkError("无法连接到平台（网络已断开或代理不可用）：" + err.detail[:120])
    return err


class Adapter:
    platform = None

    def iter_posts(self, target: Target, state: CollectState) -> Iterator[PostRec]:
        raise NotImplementedError

    def fetch_post(self, target: Target) -> PostRec:
        raise NotImplementedError

    def resolve(self, post_row) -> PostRec:
        """Return the post with a fresh, complete media list."""
        raise NotImplementedError


def ts_from_dt(d) -> int | None:
    if d is None:
        return None
    if isinstance(d, (int, float)):
        return int(d)
    if isinstance(d, _dt.datetime):
        # gallery-dl dates are naive UTC
        return calendar.timegm(d.timetuple()) if d.tzinfo is None else int(d.timestamp())
    return None


_NET_HINTS = ("timed out", "timeout", "connection", "network is unreachable", "temporary failure",
              "name resolution", "getaddrinfo", "remote end closed", "connection reset",
              "ssl", "proxy", "eof occurred", "max retries")


def map_error(e: BaseException) -> XttError:
    """Translate gallery-dl / yt-dlp / requests exceptions."""
    if isinstance(e, XttError):
        return e
    name = type(e).__name__
    msg = str(e)
    low = msg.lower()
    status = getattr(e, "status", None) or getattr(getattr(e, "response", None), "status_code", None)
    m = re.search(r"HTTP Error (\d{3})|\b(\d{3}) (?:Client|Server) Error|status(?: code)? (\d{3})", msg)
    if not status and m:
        status = int(next(g for g in m.groups() if g))
    if name in ("AuthRequired", "AuthenticationError") or "login" in low and "required" in low \
            or "log in" in low or "authenticated cookies" in low \
            or "could not authenticate" in low or "bad authentication" in low \
            or "invalid or expired token" in low or "session expired" in low:
        return AuthRequired(msg[:200])
    if name == "ChallengeError" or "captcha" in low or "verify" in low and "human" in low:
        return VerificationRequired(msg[:200])
    if status == 429 or "rate limit" in low or "too many requests" in low:
        return RateLimited(msg[:200])
    if "unexpected response from webpage request" in low:
        # TikTok served a non-standard page (anti-bot / verification wall)
        return RateLimited("TikTok 返回了异常页面，可能是访问过于频繁或要求验证，请稍后再试")
    if name == "NotFoundError" or status == 404 or "not found" in low or "no longer available" in low \
            or "'unavailable'" in low or "has been deleted" in low:
        return NotFound(msg[:200])
    if name == "AuthorizationError" or status in (401, 403) or "private" in low or "blocked" in low \
            or "not available in your" in low or "forbidden" in low:
        return Forbidden(msg[:200])
    if status and status >= 500:
        return NetworkError(f"服务器错误 HTTP {status}")
    if any(h in low for h in _NET_HINTS) or name in ("ConnectionError", "Timeout", "URLError",
                                                       "TransportError", "SSLError"):
        return NetworkError(msg[:200])
    err = XttError(f"{name}: {msg[:400]}")
    return err


class LogBridge(logging.Handler):
    """Forward a library's log records to our log callback."""

    def __init__(self, fn):
        super().__init__(logging.INFO)
        self.fn = fn

    def emit(self, record):
        try:
            self.fn(record.levelname.lower(), record.getMessage())
        except Exception:  # noqa: BLE001
            pass
