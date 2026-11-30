"""Recognise X / TikTok links (no manual platform choice needed).

`parse(url)` works offline on full links.  Short links (t.co, vm./vt.tiktok.com,
tiktok.com/t/...) need one redirect lookup: `resolve_short(url)` follows the
redirect chain with HEAD/GET (no body download) and then calls `parse`.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .models import Platform, Target, UnsupportedLink

X_HOSTS = {"x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com",
           "www.x.com", "www.twitter.com", "fxtwitter.com", "vxtwitter.com",
           "fixupx.com", "fixvx.com"}
TT_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}
SHORT_HOSTS = {"t.co", "vm.tiktok.com", "vt.tiktok.com"}

# X paths that are not user names
X_RESERVED = {"home", "explore", "i", "search", "settings", "notifications",
              "messages", "compose", "login", "logout", "signup", "tos",
              "privacy", "hashtag", "intent", "share", "jobs", "lists"}

_HANDLE_X = r"[A-Za-z0-9_]{1,15}"
_HANDLE_TT = r"[A-Za-z0-9_.]{1,40}"

URL_RE = re.compile(r"https?://[^\s<>\"'，。、；]+", re.I)


def extract_urls(text: str) -> list[str]:
    """Pull every http(s) URL out of pasted text (one per line or mixed)."""
    out = []
    for m in URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(").,;!?）】")
        if u not in out:
            out.append(u)
    # bare "x.com/..." / "tiktok.com/..." without scheme
    for m in re.finditer(r"(?<![/\w.])((?:www\.)?(?:x|twitter|tiktok)\.com/[^\s<>\"']+)", text or "", re.I):
        u = "https://" + m.group(1)
        if not any(u.split("://", 1)[1] in o for o in out):
            out.append(u)
    return out


def _split(url: str):
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url.lstrip("/")
    s = urlsplit(url)
    host = (s.hostname or "").lower()
    path = re.sub(r"/{2,}", "/", s.path or "/")
    return host, path, s.query


def is_short(url: str) -> bool:
    host, path, _ = _split(url)
    return host in SHORT_HOSTS or (host in TT_HOSTS and path.startswith("/t/"))


def parse(url: str) -> Target:
    host, path, query = _split(url.strip())
    if host in X_HOSTS:
        return _parse_x(path)
    if host in TT_HOSTS:
        return _parse_tt(path)
    if host in SHORT_HOSTS:
        raise UnsupportedLink("短链接需要先联网解析：" + url)
    raise UnsupportedLink(url)


def _parse_x(path: str) -> Target:
    m = re.match(rf"^/(?:i/web/|i/)?(?:({_HANDLE_X})/)?status(?:es)?/(\d+)", path)
    if m:
        handle, pid = m.group(1), m.group(2)
        return Target(Platform.X, "post", f"https://x.com/{handle or 'i'}/status/{pid}",
                      handle=handle, post_id=pid)
    m = re.match(rf"^/({_HANDLE_X})(?:/(media|with_replies|highlights)?)?/?$", path)
    if m and m.group(1).lower() not in X_RESERVED:
        h = m.group(1)
        return Target(Platform.X, "profile", f"https://x.com/{h}/media", handle=h)
    raise UnsupportedLink("不是 X 作品或主页链接：" + path)


def _parse_tt(path: str) -> Target:
    # share short-links can resolve to "/@/video/ID" (no user name)
    m = re.match(rf"^/@({_HANDLE_TT})?/(video|photo)/(\d+)", path)
    if m:
        h, _, pid = m.groups()
        # photo posts also open fine under /video/; keep the original form
        return Target(Platform.TIKTOK, "post", f"https://www.tiktok.com/@{h or '_'}/{m.group(2)}/{pid}",
                      handle=h, post_id=pid)
    m = re.match(r"^/(?:v|share/video)/(\d+)(?:\.html)?", path)
    if m:
        pid = m.group(1)
        return Target(Platform.TIKTOK, "post", f"https://www.tiktok.com/@_/video/{pid}", post_id=pid)
    m = re.match(rf"^/@({_HANDLE_TT})/?$", path)
    if m:
        h = m.group(1)
        return Target(Platform.TIKTOK, "profile", f"https://www.tiktok.com/@{h}", handle=h)
    raise UnsupportedLink("不是 TikTok 作品或主页链接：" + path)


def resolve_short(url: str, session=None, timeout: float = 15) -> Target:
    """Follow a share short-link to its final URL, then parse it."""
    import requests
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")
    cur = url if re.match(r"^https?://", url, re.I) else "https://" + url
    for _ in range(8):
        host, path, _ = _split(cur)
        if host not in SHORT_HOSTS and not (host in TT_HOSTS and path.startswith("/t/")):
            break
        r = s.get(cur, allow_redirects=False, timeout=timeout, stream=True)
        r.close()
        loc = r.headers.get("location")
        if not loc:
            # t.co sometimes answers 200 with a meta refresh
            m = re.search(r'URL=([^"]+)"', r.text if r.status_code == 200 else "")
            if not m:
                raise UnsupportedLink(f"短链接无法解析（HTTP {r.status_code}）：{url}")
            loc = m.group(1)
        if loc.startswith("/"):
            loc = f"https://{host}{loc}"
        cur = loc
    try:
        return parse(cur)
    except UnsupportedLink:
        host, path, _ = _split(cur)
        if host in TT_HOSTS | X_HOSTS and path in ("/", "/home", "/explore", "/login"):
            raise UnsupportedLink(f"短链接已失效，或指向的作品已被删除：{url}") from None
        raise UnsupportedLink(f"短链接指向的不是 X / TikTok 作品或主页：{cur}") from None


def recognise(url: str, session=None) -> Target:
    return resolve_short(url, session) if is_short(url) else parse(url)
