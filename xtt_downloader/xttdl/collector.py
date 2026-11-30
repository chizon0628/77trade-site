"""Collection (采集) of posts for one task, with pause / stop / resume.

Rules (from the requirements):
* every post is saved the moment it arrives (DB commit) — a later page failing
  never removes what was already collected;
* the adapter's cursor is saved after every post, so a stopped / paused /
  interrupted / failed task continues where it left off;
* network errors are retried a limited number of times with back-off, then the
  task becomes PARTIAL (resumable) or FAILED (nothing collected);
* "complete" means the source said there is no more, or the requested count
  was reached.  The profile's displayed post count is NOT used for this.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Callable

from .adapters.base import CollectState, classify
from .db import DB
from .models import (AuthRequired, Mode, NetworkError, Platform, RateLimited, TaskStatus,
                     Target, VerificationRequired, XttError)

INCREMENTAL_STOP_AFTER = 30   # consecutive already-known posts → caught up
RETRY_DELAYS = (3, 10, 30, 60, 120)


_LIB_ROOTS = ("yt_dlp", "gallery_dl", "requests", "urllib3", "http", "socket", "ssl")


def _from_platform_side(e: BaseException) -> bool:
    """True for errors raised by the network / platform libraries (or already
    translated by an adapter); False for plain bugs (KeyError in our code...)."""
    return isinstance(e, (XttError, OSError)) or type(e).__module__.split(".")[0] in _LIB_ROOTS


class Control:
    """Pause / stop flags for one running task."""

    def __init__(self):
        self.stop = threading.Event()
        self.pause = threading.Event()

    def should_stop(self):
        return self.stop.is_set() or self.pause.is_set()


class Collector:
    def __init__(self, db: DB, adapters: dict, emit: Callable[[str, dict], None] = lambda e, d: None,
                 sleep=time.sleep, retry_delays=RETRY_DELAYS):
        self.db = db
        self.adapters = adapters
        self.emit = emit
        self.sleep = sleep
        self.retry_delays = retry_delays

    def _log(self, task_id, level, msg):
        self.db.log(level, f"task{task_id}", msg)
        self.emit("log", {"task_id": task_id, "level": level, "message": msg})

    def run(self, task_id: int, ctl: Control) -> TaskStatus:
        t = self.db.task(task_id)
        platform = Platform(t["platform"])
        adapter = self.adapters[platform]
        mode = Mode(t["mode"])
        limit = t["limit_n"]
        target = Target(platform, t["kind"], t["target_url"], handle=t["handle"], post_id=t["post_id"])
        collected = t["collected"]
        cursor = json.loads(t["cursor"]) if t["cursor"] else None
        known_streak = 0

        state = CollectState(cursor=cursor, should_stop=ctl.should_stop,
                             log=lambda lv, m: self._log(task_id, lv if lv in ("info", "warning", "error") else "info", m))
        self.db.update_task(task_id, status=TaskStatus.RUNNING, error=None)
        self.emit("task", {"task_id": task_id, "status": "running"})
        self._log(task_id, "info", f"开始采集：{t['target_url']}（已有 {collected} 条）")

        attempt = 0
        committed_cursor = cursor   # cursor that matches what is saved in the DB
        while True:
            state.cursor = committed_cursor   # never resume past an unsaved post
            if limit and collected >= limit:
                return self._finish(task_id, TaskStatus.COMPLETE, f"已达到设定数量 {limit} 条")
            try:
                for post in adapter.iter_posts(target, state):
                    attempt = 0     # progress made → reset retry budget
                    accepted = self._accept(post, mode)
                    if accepted:
                        is_new, seq = self.db.save_post(post, task_id)
                        if seq is not None:
                            collected += 1
                        known_streak = 0 if is_new else known_streak + 1
                    committed_cursor = state.cursor
                    self.db.update_task(task_id, cursor=committed_cursor, collected=collected,
                                        pages=state.pages)
                    if accepted:
                        self.emit("post", {"task_id": task_id, "post_id": post.post_id,
                                           "platform": platform.value, "collected": collected})
                    if limit and collected >= limit:
                        return self._finish(task_id, TaskStatus.COMPLETE, f"已达到设定数量 {limit} 条")
                    if t["incremental"] and known_streak >= INCREMENTAL_STOP_AFTER:
                        return self._finish(task_id, TaskStatus.COMPLETE,
                                            "增量更新完成：已接上之前采集过的作品")
                    if ctl.stop.is_set():
                        return self._finish(task_id, TaskStatus.PARTIAL, "已手动停止，已采集的作品已保留")
                    if ctl.pause.is_set():
                        return self._finish(task_id, TaskStatus.PAUSED, "已暂停，可继续采集")
                # iterator ended
                if ctl.stop.is_set():
                    return self._finish(task_id, TaskStatus.PARTIAL, "已手动停止，已采集的作品已保留")
                if ctl.pause.is_set():
                    return self._finish(task_id, TaskStatus.PAUSED, "已暂停，可继续采集")
                self.db.update_task(task_id, exhausted=1)
                if collected == 0:
                    return self._finish(task_id, TaskStatus.COMPLETE,
                                        "采集完成：没有符合条件的作品")
                return self._finish(task_id, TaskStatus.COMPLETE, f"完整采集：共 {collected} 条")
            except (AuthRequired, VerificationRequired) as e:
                # needs the user: do not retry automatically
                return self._finish(task_id, TaskStatus.PARTIAL if collected else TaskStatus.FAILED,
                                    str(e), error=True)
            except Exception as e0:  # noqa: BLE001
                e = classify(e0, platform)
                if isinstance(e, (AuthRequired, VerificationRequired)):
                    return self._finish(task_id, TaskStatus.PARTIAL if collected else TaskStatus.FAILED,
                                        str(e), error=True)
                if not _from_platform_side(e0):
                    # a bug in our code, not a platform / network problem: no retry
                    return self._finish(task_id, TaskStatus.PARTIAL if collected else TaskStatus.FAILED,
                                        f"内部错误：{type(e0).__name__}: {e0}", error=True)
                if e.retryable and attempt < len(self.retry_delays) and not ctl.should_stop():
                    delay = self.retry_delays[attempt]
                    if isinstance(e, RateLimited):
                        delay *= 2
                    attempt += 1
                    self._log(task_id, "warning",
                              f"{e}；{delay} 秒后第 {attempt}/{len(self.retry_delays)} 次重试（从断点继续）")
                    if self._wait(ctl, delay):
                        continue
                    status = TaskStatus.PAUSED if ctl.pause.is_set() else TaskStatus.PARTIAL
                    return self._finish(task_id, status, "已停止重试，已采集的作品已保留")
                return self._finish(task_id, TaskStatus.PARTIAL if collected else TaskStatus.FAILED,
                                    str(e), error=True)

    def _wait(self, ctl: Control, seconds) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if ctl.should_stop():
                return False
            self.sleep(min(0.5, end - time.monotonic()))
        return True

    @staticmethod
    def _accept(post, mode: Mode) -> bool:
        if mode is Mode.ALL:
            return True
        if post.media is not None and post.media:
            return any(mode.accepts(m.type) for m in post.media)
        # unresolved (TikTok listing): decide by post kind
        return mode.accepts("image" if post.kind == "image" else "video")

    def _finish(self, task_id, status: TaskStatus, message: str, error=False) -> TaskStatus:
        self.db.update_task(task_id, status=status, error=message if error else None)
        self._log(task_id, "error" if error else "info", message)
        self.emit("task", {"task_id": task_id, "status": status.value, "message": message})
        return status
