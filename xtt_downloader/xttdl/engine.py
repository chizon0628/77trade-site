"""Engine: the single object the GUI (phase 3) and the CLI talk to.

* one collection thread + queue PER PLATFORM: a failure, hang or rate limit
  on X never blocks TikTok and vice versa;
* one shared download manager and one shared database;
* crash recovery at start-up.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
from pathlib import Path
from typing import Callable

from .adapters.tiktok import TikTokAdapter
from .adapters.x import XAdapter
from .collector import Collector, Control
from .credentials import CookieStore
from .db import DB
from .downloader import Downloader, DlSettings
from .linkparse import extract_urls, recognise
from .models import Mode, Platform, TaskStatus, XttError


def default_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "XTTDownloader"
    return Path.home() / ".local" / "share" / "xttdl"


DEFAULT_SETTINGS = {
    "download_root": str(Path.home() / "Downloads" / "XTT下载"),
    "workers": 3,
    "prefer_h264": False,
    "dedup_delete": True,
}


class Engine:
    def __init__(self, data_dir: str | Path | None = None, settings: dict | None = None):
        self.data_dir = Path(data_dir or default_data_dir())
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings = self._load_settings()
        if settings:
            self.settings.update(settings)
            self._save_settings()
        self.db = DB(self.data_dir / "xttdl.sqlite3")
        self.cookies = CookieStore(self.data_dir / "credentials")
        self._listeners: list[Callable[[str, dict], None]] = []

        self.adapters = {
            Platform.X: XAdapter(cookie_provider=lambda: self.cookies.as_dict(Platform.X)),
            Platform.TIKTOK: TikTokAdapter(
                cookie_provider=lambda: self.cookies.as_dict(Platform.TIKTOK),
                cookiejar_provider=lambda: self.cookies.as_cookiejar(Platform.TIKTOK)),
        }
        self.collector = Collector(self.db, self.adapters, emit=self._emit)
        self.downloader = Downloader(self.db, self.adapters, self._dl_settings(), emit=self._emit)

        self._controls: dict[int, Control] = {}
        self._queues = {p: queue.Queue() for p in Platform}
        self._workers = {}
        for p in Platform:
            t = threading.Thread(target=self._collect_loop, args=(p,), name=f"collect-{p.value}",
                                 daemon=True)
            t.start()
            self._workers[p] = t

        self.recovered = self.db.recover_after_crash()

    # ---------------------------------------------------------------- settings
    def _settings_file(self):
        return self.data_dir / "settings.json"

    def _load_settings(self):
        s = dict(DEFAULT_SETTINGS)
        try:
            s.update(json.loads(self._settings_file().read_text("utf-8")))
        except (OSError, ValueError):
            pass
        return s

    def _save_settings(self):
        tmp = self._settings_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(self.settings, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, self._settings_file())

    def _dl_settings(self):
        return DlSettings(root=self.settings["download_root"], workers=int(self.settings["workers"]),
                          prefer_h264=bool(self.settings["prefer_h264"]),
                          dedup_delete=bool(self.settings["dedup_delete"]))

    def update_settings(self, **kw):
        self.settings.update(kw)
        self._save_settings()
        self.downloader.s = self._dl_settings()

    # ---------------------------------------------------------------- events
    def subscribe(self, fn: Callable[[str, dict], None]):
        self._listeners.append(fn)

    def _emit(self, event, data):
        for fn in list(self._listeners):
            try:
                fn(event, data)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- tasks
    def add_links(self, text: str, mode: Mode = Mode.ALL, limit: int | None = None,
                  incremental: bool = False, start: bool = True) -> list[dict]:
        """Recognise every link in `text`; create one task per link."""
        out = []
        for url in extract_urls(text):
            try:
                target = recognise(url)
            except XttError as e:
                out.append({"url": url, "error": str(e)})
                continue
            except Exception as e:  # noqa: BLE001 - e.g. short link host unreachable
                out.append({"url": url, "error": f"链接解析失败：{e}"})
                continue
            tid = self.db.create_task(input_url=url, target=target, mode=mode,
                                      limit_n=limit if target.kind == "profile" else None,
                                      incremental=incremental)
            out.append({"url": url, "task_id": tid, "platform": target.platform.value,
                        "kind": target.kind})
            if start:
                self.start_task(tid)
        return out

    def start_task(self, task_id: int):
        """Start, continue (paused / partial / interrupted) or re-run for updates."""
        t = self.db.task(task_id)
        if t is None or task_id in self._controls:
            return False
        ctl = Control()
        self._controls[task_id] = ctl
        self.db.update_task(task_id, status=TaskStatus.PENDING)
        self._queues[Platform(t["platform"])].put(task_id)
        self._emit("task", {"task_id": task_id, "status": "pending"})
        return True

    def refresh_task(self, task_id: int):
        """增量更新: re-list from the newest post, stop when caught up."""
        self.db.update_task(task_id, cursor=None, exhausted=0, incremental=1)
        return self.start_task(task_id)

    def pause_task(self, task_id: int):
        c = self._controls.get(task_id)
        if c:
            c.pause.set()

    def stop_task(self, task_id: int):
        c = self._controls.get(task_id)
        if c:
            c.stop.set()
        elif (t := self.db.task(task_id)) and t["status"] == TaskStatus.PENDING.value:
            self.db.update_task(task_id, status=TaskStatus.PARTIAL)

    def _collect_loop(self, platform: Platform):
        q = self._queues[platform]
        while True:
            tid = q.get()
            ctl = self._controls.get(tid)
            try:
                if ctl is None or ctl.should_stop():
                    if ctl is not None:
                        self.db.update_task(tid, status=TaskStatus.PAUSED if ctl.pause.is_set()
                                            else TaskStatus.PARTIAL)
                    continue
                self.collector.run(tid, ctl)
            except Exception as e:  # noqa: BLE001 - keep the platform thread alive
                self.db.update_task(tid, status=TaskStatus.FAILED, error=f"内部错误：{e}")
            finally:
                self._controls.pop(tid, None)
                self._emit("task_done", {"task_id": tid})

    def wait_task(self, task_id: int, timeout=3600, poll=0.3) -> str:
        import time
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            t = self.db.task(task_id)
            if task_id not in self._controls and t["status"] not in ("pending", "running"):
                return t["status"]
            time.sleep(poll)
        return self.db.task(task_id)["status"]

    # ---------------------------------------------------------------- preview helpers
    def resolve_post(self, platform: Platform, post_id: str):
        """Fetch the full media list (for expanding a carousel in the preview)."""
        row = self.db.post(platform, post_id)
        fresh = self.adapters[platform].resolve(row)
        self.db.save_post(fresh)
        return self.db.media_of(platform, post_id)

    # ---------------------------------------------------------------- downloads
    def download_task(self, task_id: int, post_ids: list[str] | None = None,
                      media_select: dict | None = None):
        t = self.db.task(task_id)
        ids = post_ids or [r["post_id"] for r in self.db.task_posts(task_id)]
        n = self.downloader.enqueue(Platform(t["platform"]), ids, Mode(t["mode"]), media_select)
        self.downloader.start()
        return n

    def download_posts(self, platform, post_ids, mode: Mode = Mode.ALL, media_select=None):
        n = self.downloader.enqueue(platform, post_ids, mode, media_select)
        self.downloader.start()
        return n

    def active_tasks(self) -> list[int]:
        return list(self._controls)

    def shutdown(self):
        for c in list(self._controls.values()):
            c.pause.set()
        self.downloader.pause()
        self.downloader.join(timeout=10)
        self.db.close()
