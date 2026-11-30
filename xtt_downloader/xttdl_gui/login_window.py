"""Built-in login window (内置独立登录窗口).

* Own browser profile directory per platform, completely separate from the
  user's Chrome — nothing of the user's everyday browser is read or changed.
* The user types the password / solves captchas *in the page*; this program
  never sees the password, only the resulting cookies of that platform's
  domain, which are stored encrypted (DPAPI) by CookieStore.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QVBoxLayout)

from xttdl.credentials import AUTH_COOKIES, DOMAINS
from xttdl.models import Platform

LOGIN_URLS = {Platform.X: "https://x.com/i/flow/login",
              Platform.TIKTOK: "https://www.tiktok.com/login"}


class LoginWindow(QDialog):
    def __init__(self, platform: Platform, profile_dir: Path, cookie_store, parent=None):
        super().__init__(parent)
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
        from PySide6.QtWebEngineWidgets import QWebEngineView

        self.platform = platform
        self.store = cookie_store
        self.cookies: dict[tuple, dict] = {}
        self.setWindowTitle(f"登录 {platform.folder}（独立浏览器窗口，与你的 Chrome 互不影响）")
        self.resize(1100, 800)

        profile_dir = Path(profile_dir) / platform.value
        profile_dir.mkdir(parents=True, exist_ok=True)
        self.profile = QWebEngineProfile(f"xttdl_{platform.value}", self)
        self.profile.setPersistentStoragePath(str(profile_dir))
        self.profile.setCachePath(str(profile_dir / "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
        store = self.profile.cookieStore()
        store.cookieAdded.connect(self._added)
        store.cookieRemoved.connect(self._removed)
        store.loadAllCookies()

        self.view = QWebEngineView(self)
        self.view.setPage(QWebEnginePage(self.profile, self.view))

        tip = QLabel("请在下方页面中自行输入账号密码登录。遇到验证码或安全验证，请在页面中手动完成。"
                     "登录成功后点击“完成登录”。软件不会读取或保存你的密码。")
        tip.setWordWrap(True)
        self.state = QLabel()
        done = QPushButton("完成登录")
        done.setObjectName("primary")
        done.clicked.connect(self.finish)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        top = QHBoxLayout()
        top.addWidget(tip, 1)
        top.addWidget(self.state)
        top.addWidget(done)
        top.addWidget(cancel)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.view, 1)
        self.view.load(QUrl(LOGIN_URLS[platform]))
        self._update_state()

    @staticmethod
    def _key(c):
        return (bytes(c.name()).decode(errors="ignore"), c.domain(), c.path())

    def _mine(self, domain):
        return any(domain.lstrip(".").endswith(d) for d in DOMAINS[self.platform])

    def _added(self, c):
        if not self._mine(c.domain()):
            return
        exp = c.expirationDate()
        self.cookies[self._key(c)] = {
            "name": bytes(c.name()).decode(errors="ignore"),
            "value": bytes(c.value()).decode(errors="ignore"),
            "domain": c.domain(), "path": c.path(), "secure": c.isSecure(),
            "expires": exp.toSecsSinceEpoch() if exp.isValid() else None}
        self._update_state()

    def _removed(self, c):
        self.cookies.pop(self._key(c), None)
        self._update_state()

    def logged_in(self):
        names = {c["name"] for c in self.cookies.values()}
        return bool(AUTH_COOKIES[self.platform] & names)

    def _update_state(self):
        self.state.setText("✅ 已检测到登录" if self.logged_in() else "⏳ 尚未登录")

    def finish(self):
        if not self.logged_in():
            r = QMessageBox.question(self, "尚未检测到登录",
                                     "还没有检测到登录状态。仍然保存当前状态并关闭吗？")
            if r != QMessageBox.Yes:
                return
        n = self.store.save(self.platform, list(self.cookies.values()), source="login_window")
        self.saved_count = n
        self.accept()

    def closeEvent(self, e):
        self.view.setPage(None)
        super().closeEvent(e)
