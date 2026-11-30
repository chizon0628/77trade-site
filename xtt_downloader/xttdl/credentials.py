"""Login state (cookies) storage.

* Cookies come from the built-in login window (phase 3) or an imported
  cookies.txt.  Nothing is hard-coded, logged or sent anywhere except to the
  platform the cookie belongs to.
* On Windows the file is encrypted with DPAPI (CryptProtectData, bound to the
  current Windows user).  On other systems (development / tests only) it is
  stored with 0600 permissions and `encrypted` reports False.
"""
from __future__ import annotations

import ctypes
import http.cookiejar
import json
import os
import sys
import time
from pathlib import Path

from .models import Platform

# cookies that prove a logged-in session
AUTH_COOKIES = {Platform.X: {"auth_token", "ct0"},
                Platform.TIKTOK: {"sessionid", "sessionid_ss", "sid_tt"}}
DOMAINS = {Platform.X: ("x.com", "twitter.com"), Platform.TIKTOK: ("tiktok.com",)}


# ------------------------------------------------------------------ DPAPI
if sys.platform == "win32":
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _protect(data: bytes) -> bytes:
        inp, _keep = _blob(data)
        out = _BLOB()
        if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(inp), "xttdl", None, None,
                                                      None, 0x1, ctypes.byref(out)):
            raise OSError("CryptProtectData failed")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)

    def _unprotect(data: bytes) -> bytes:
        inp, _keep = _blob(data)
        out = _BLOB()
        if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(inp), None, None, None,
                                                        None, 0x1, ctypes.byref(out)):
            raise OSError("CryptUnprotectData failed")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)

    ENCRYPTED = True
else:
    def _protect(data: bytes) -> bytes:
        return data

    def _unprotect(data: bytes) -> bytes:
        return data

    ENCRYPTED = False


class CookieStore:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.encrypted = ENCRYPTED

    def _file(self, platform: Platform) -> Path:
        return self.folder / f"{platform.value}.cookies"

    def save(self, platform: Platform, cookies: list[dict], source: str):
        """cookies: [{name, value, domain, path, expires, secure}]"""
        keep = [c for c in cookies if any(str(c.get("domain", "")).lstrip(".").endswith(d)
                                          for d in DOMAINS[platform])]
        payload = json.dumps({"saved": time.time(), "source": source, "cookies": keep}).encode()
        f = self._file(platform)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(_protect(payload))
        if not ENCRYPTED:
            os.chmod(tmp, 0o600)
        os.replace(tmp, f)
        return len(keep)

    def load(self, platform: Platform) -> list[dict]:
        f = self._file(platform)
        if not f.exists():
            return []
        try:
            data = json.loads(_unprotect(f.read_bytes()))
        except Exception:  # noqa: BLE001 - corrupted / other Windows user
            return []
        now = time.time()
        return [c for c in data.get("cookies", []) if not c.get("expires") or c["expires"] > now]

    def clear(self, platform: Platform):
        self._file(platform).unlink(missing_ok=True)

    def status(self, platform: Platform) -> dict:
        cookies = self.load(platform)
        names = {c["name"] for c in cookies}
        has_auth = bool(AUTH_COOKIES[platform] & names)
        exp = [c["expires"] for c in cookies if c["name"] in AUTH_COOKIES[platform] and c.get("expires")]
        return {"logged_in": has_auth, "count": len(cookies),
                "expires": min(exp) if exp else None, "encrypted": self.encrypted}

    def as_dict(self, platform: Platform) -> dict:
        return {c["name"]: c["value"] for c in self.load(platform)}

    def as_cookiejar(self, platform: Platform) -> http.cookiejar.CookieJar:
        jar = http.cookiejar.CookieJar()
        for c in self.load(platform):
            jar.set_cookie(http.cookiejar.Cookie(
                0, c["name"], c["value"], None, False, c["domain"], True,
                c["domain"].startswith("."), c.get("path", "/"), True, bool(c.get("secure")),
                int(c["expires"]) if c.get("expires") else None, False, None, None, {}))
        return jar

    # ---------------------------------------------------------- cookies.txt
    def import_cookies_txt(self, path: str | Path) -> dict:
        """Import a Netscape cookies.txt (e.g. exported by a browser extension).
        Returns {platform: count} for the platforms found in the file."""
        jar = http.cookiejar.MozillaCookieJar()
        jar.load(str(path), ignore_discard=True, ignore_expires=True)
        allc = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path,
                 "expires": c.expires, "secure": c.secure} for c in jar]
        result = {}
        for pf in Platform:
            mine = [c for c in allc if any(c["domain"].lstrip(".").endswith(d) for d in DOMAINS[pf])]
            if mine:
                result[pf] = self.save(pf, mine, source="cookies.txt")
        return result
