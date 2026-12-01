"""Download manager.

A media file is marked DONE only after it is completely on disk at its final
path AND passed `verify.check_file` (full decode).  Unfinished data lives in
<root>/.xttdl_parts/ and is resumed with HTTP Range (direct files) or by
yt-dlp's own .part continuation (TikTok videos).
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import paths, verify
from .adapters.base import UA, classify, map_error
from .db import DB
from .models import (DiskFull, DlStatus, IntegrityError, Mode, NetworkError, Platform,
                     XttError)

PART_DIR = ".xttdl_parts"
CHUNK = 64 * 1024
INTEGRITY_ATTEMPTS = 3
RETRY_DELAYS = (2, 5, 15, 30)
MIN_FREE = 200 * 1024 * 1024


def _hide(path: Path):
    """Windows: mark the partial-download folder hidden so it does not clutter
    the user's download folder."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
        except Exception:  # noqa: BLE001
            pass


class Aborted(Exception):
    """Raised inside a transfer when the user pauses / stops."""


@dataclass
class DlSettings:
    root: str
    workers: int = 3
    prefer_h264: bool = False          # TikTok "兼容模式"
    dedup_delete: bool = True          # identical file already saved elsewhere → keep one copy
    timeout: float = 30


class SpeedMeter:
    def __init__(self, window=5.0):
        self.window = window
        self.samples = deque()
        self.lock = threading.Lock()
        self.total = 0

    def add(self, n):
        now = time.monotonic()
        with self.lock:
            self.samples.append((now, n))
            self.total += n

    def rate(self):
        now = time.monotonic()
        with self.lock:
            while self.samples and now - self.samples[0][0] > self.window:
                self.samples.popleft()
            if not self.samples:
                return 0.0
            span = max(now - self.samples[0][0], 1.0)
            return sum(n for _, n in self.samples) / span


class Downloader:
    def __init__(self, db: DB, adapters: dict, settings: DlSettings,
                 emit: Callable[[str, dict], None] = lambda e, d: None,
                 sleep=time.sleep, retry_delays=RETRY_DELAYS):
        self.db, self.adapters, self.s, self.emit = db, adapters, settings, emit
        self.sleep = sleep
        self.retry_delays = retry_delays
        self.speed = SpeedMeter()
        self._pause = threading.Event()
        self._stop = threading.Event()
        self._claim_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._session_local = threading.local()

    # ================================================================ queue
    def enqueue(self, platform, post_ids, mode: Mode = Mode.ALL, media_select: dict | None = None):
        """Queue posts.  media_select: {post_id: [idx,...]} for per-image choice."""
        pv = platform.value if hasattr(platform, "value") else platform
        n = 0
        with self.db.tx() as c:
            for pid in post_ids:
                row = c.execute("SELECT dl_status FROM posts WHERE platform=? AND post_id=?",
                                (pv, pid)).fetchone()
                if row is None:
                    continue
                for m in c.execute("SELECT idx, type FROM media WHERE platform=? AND post_id=?",
                                   (pv, pid)).fetchall():
                    sel = mode.accepts(m["type"])
                    if media_select and pid in media_select:
                        sel = m["idx"] in media_select[pid]
                    c.execute("UPDATE media SET selected=? WHERE platform=? AND post_id=? AND idx=?",
                              (int(sel), pv, pid, m["idx"]))
                c.execute("UPDATE posts SET dl_status='queued', dl_error=NULL, dl_mode=?"
                          " WHERE platform=? AND post_id=?",
                          (mode.value, pv, pid))
                n += 1
        self.emit("queue", {"queued": n})
        return n

    def retry_failed(self):
        with self.db.tx() as c:
            n = c.execute("UPDATE posts SET dl_status='queued', dl_error=NULL WHERE dl_status='failed'").rowcount
            c.execute("UPDATE media SET attempts=0 WHERE status='failed'")
        self.emit("queue", {"queued": n})
        return n

    def _claim(self):
        with self._claim_lock, self.db.tx() as c:
            row = c.execute("SELECT platform, post_id FROM posts WHERE dl_status='queued'"
                            " ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                return None
            c.execute("UPDATE posts SET dl_status='downloading' WHERE platform=? AND post_id=?",
                      (row["platform"], row["post_id"]))
            return row["platform"], row["post_id"]

    # ================================================================ control
    @property
    def running(self):
        return any(t.is_alive() for t in self._threads)

    def start(self):
        self._pause.clear()
        self._stop.clear()
        self._threads = [t for t in self._threads if t.is_alive()]
        for i in range(max(1, self.s.workers) - len(self._threads)):
            t = threading.Thread(target=self._worker, name=f"dl-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        self.emit("downloader", {"state": "running"})

    def pause(self):
        self._pause.set()
        self.emit("downloader", {"state": "paused"})

    def resume(self):
        self.start()

    def stop(self):
        """Abort transfers, empty the queue (partial data is kept for later)."""
        self._stop.set()
        with self.db.tx() as c:
            c.execute("UPDATE posts SET dl_status='none' WHERE dl_status='queued'")
        self.emit("downloader", {"state": "stopped"})

    def join(self, timeout=None):
        end = time.monotonic() + (timeout or 1e9)
        for t in self._threads:
            t.join(max(0, end - time.monotonic()))

    def wait_idle(self, timeout=600, poll=0.5):
        """Block until nothing is queued/downloading (for CLI / tests)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            r = self.db.q1("SELECT COUNT(*) n FROM posts WHERE dl_status IN ('queued','downloading')")
            if r["n"] == 0:
                return True
            time.sleep(poll)
        return False

    def _check_abort(self):
        if self._stop.is_set() or self._pause.is_set():
            raise Aborted()

    # ================================================================ worker
    def _worker(self):
        while not (self._stop.is_set() or self._pause.is_set()):
            item = self._claim()
            if item is None:
                time.sleep(0.5)
                continue
            pv, pid = item
            try:
                self._do_post(Platform(pv), pid)
            except Aborted:
                back = "none" if self._stop.is_set() else "queued"
                self.db.set_post_dl(pv, pid, DlStatus(back))
                with self.db.tx() as c:
                    c.execute("UPDATE media SET status='queued' WHERE platform=? AND post_id=? AND"
                              " status='downloading'", (pv, pid))
            except Exception as e:  # noqa: BLE001 - one bad post must not kill the worker
                err = map_error(e)
                self.db.set_post_dl(pv, pid, DlStatus.FAILED, str(err))
                self.db.log("error", "download", f"{pv}/{pid}: {err}")
                self.emit("post_dl", {"platform": pv, "post_id": pid, "status": "failed", "error": str(err)})

    def _do_post(self, platform: Platform, post_id: str):
        post = self.db.post(platform, post_id)
        mode = Mode(post["dl_mode"] or "all")
        media = self.db.media_of(platform, post_id)
        need_fresh = (not post["resolved"] or not media
                      or (platform is Platform.TIKTOK and any(
                          m["status"] != "done" and m["selected"] for m in media)))
        if need_fresh:
            self._check_abort()
            adapter = self.adapters[platform]
            fresh = self._with_retry(lambda: adapter.resolve(post), what="解析作品", platform=platform)
            self.db.save_post(fresh)
            post = self.db.post(platform, post_id)
            new_media = self.db.media_of(platform, post_id)
            if not media:   # first resolution: apply the queue's mode filter
                with self.db.tx() as c:
                    for m in new_media:
                        c.execute("UPDATE media SET selected=? WHERE platform=? AND post_id=? AND idx=?",
                                  (int(mode.accepts(m["type"])), platform.value, post_id, m["idx"]))
            media = self.db.media_of(platform, post_id)

        folder = self.db.author_folder(platform, post["author_id"], post["author_handle"],
                                       post["author_name"])
        errors = []
        todo = [m for m in media if m["selected"]]
        if not todo:
            self.db.set_post_dl(platform, post_id, DlStatus.SKIPPED, "没有符合采集模式的媒体")
            return
        for m in todo:
            self._check_abort()
            try:
                self._do_media(platform, post, m, folder)
            except (Aborted, DiskFull):
                raise
            except XttError as e:
                errors.append(str(e))
                self.db.set_media(platform, post_id, m["idx"], status=DlStatus.FAILED, error=str(e),
                                  attempts=m["attempts"] + 1)
        if errors:
            self.db.set_post_dl(platform, post_id, DlStatus.FAILED, errors[0])
            self.emit("post_dl", {"platform": platform.value, "post_id": post_id,
                                  "status": "failed", "error": errors[0]})
        else:
            self.db.set_post_dl(platform, post_id, DlStatus.DONE)
            self.emit("post_dl", {"platform": platform.value, "post_id": post_id, "status": "done"})

    def _with_retry(self, fn, what="", platform=None):
        for attempt in range(len(self.retry_delays) + 1):
            self._check_abort()
            try:
                return fn()
            except Aborted:
                raise
            except Exception as e:  # noqa: BLE001
                err = classify(e, platform) if platform else map_error(e)
                # an unrecognised error (e.g. a CDN refusing an expired video URL)
                # gets ONE more attempt; each attempt resolves a fresh URL
                unknown_once = type(err) is XttError and attempt == 0
                if not (err.retryable or unknown_once) or attempt >= len(self.retry_delays):
                    raise err from e
                d = self.retry_delays[attempt]
                self.db.log("warning", "download", f"{what}失败：{err}；{d} 秒后重试")
                end = time.monotonic() + d
                while time.monotonic() < end:
                    self._check_abort()
                    self.sleep(min(0.5, end - time.monotonic()))

    # ================================================================ one media file
    def _do_media(self, platform: Platform, post, m, folder: str):
        pid, idx, mtype = post["post_id"], m["idx"], m["type"]
        ext = m["ext"] or ("mp4" if mtype in ("video", "gif") else "jpg")
        if ext == "jpeg":
            ext = "jpg"
        final = paths.media_path(self.s.root, platform, folder, mtype, post["created_ts"], pid, idx, ext)

        # ---- media-level dedup: already downloaded and still on disk
        if m["status"] == "done" and m["file_path"] and Path(m["file_path"]).is_file() \
                and Path(m["file_path"]).stat().st_size == (m["bytes"] or -1):
            return
        # ---- file present from an earlier run (e.g. database lost): adopt if valid
        if final.is_file():
            try:
                info = verify.check_file(final, mtype)
                self._mark_done(platform, pid, idx, final, info["bytes"], note="已存在，校验通过")
                return
            except IntegrityError:
                final.unlink()          # broken leftover of ours: re-download

        if verify.disk_free(self.s.root) < MIN_FREE:
            raise DiskFull(f"剩余空间不足 {MIN_FREE // 1024 // 1024} MB")
        self.db.set_media(platform, pid, idx, status=DlStatus.DOWNLOADING, error=None)
        parts = Path(self.s.root) / PART_DIR
        if not parts.exists():
            parts.mkdir(parents=True, exist_ok=True)
            _hide(parts)

        for attempt in range(1, INTEGRITY_ATTEMPTS + 1):
            if platform is Platform.TIKTOK and mtype == "video":
                got, expect_audio = self._with_retry(
                    lambda: self._ytdlp_video(post, parts, f"tiktok_{pid}_{idx:02d}"), what="下载视频", platform=platform)
                size = None
            else:
                part = parts / f"{platform.value}_{pid}_{idx:02d}.{ext}.part"
                headers = {"Referer": "https://www.tiktok.com/"} if platform is Platform.TIKTOK else {}
                size = self._with_retry(lambda: self._http(m["url"], part, headers), what="下载文件", platform=platform)
                got, expect_audio = part, None
            try:
                info = verify.check_file(got, mtype, expected_size=size, expect_audio=expect_audio)
                break
            except IntegrityError as e:
                Path(got).unlink(missing_ok=True)   # corrupted: start this file over
                self.db.log("warning", "download",
                            f"{platform.value}/{pid}#{idx} 校验失败（第 {attempt} 次）：{e}")
                if attempt == INTEGRITY_ATTEMPTS:
                    raise
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(got, final)
        self._mark_done(platform, pid, idx, final, info["bytes"])

    def _mark_done(self, platform, pid, idx, final: Path, nbytes, note=None):
        sha = verify.sha256_file(final)
        dup = self.db.find_by_sha(sha, exclude=(platform.value, pid, idx))
        path = str(final)
        if dup and dup["file_path"] and Path(dup["file_path"]).is_file() \
                and Path(dup["file_path"]) != final and self.s.dedup_delete:
            final.unlink()
            path = dup["file_path"]
            note = f"与已下载文件内容完全相同，未重复保存：{path}"
        self.db.set_media(platform, pid, idx, status=DlStatus.DONE, file_path=path, bytes=nbytes,
                          sha256=sha, error=note)
        self.emit("media_dl", {"platform": platform.value, "post_id": pid, "idx": idx,
                               "path": path, "bytes": nbytes})

    # ---------------------------------------------------------------- direct HTTP
    def _session(self):
        s = getattr(self._session_local, "s", None)
        if s is None:
            import requests
            s = requests.Session()
            s.headers["User-Agent"] = UA
            self._session_local.s = s
        return s

    def _http(self, url: str, part: Path, headers: dict) -> int:
        if not url:
            raise NetworkError("没有下载地址")
        have = part.stat().st_size if part.exists() else 0
        h = dict(headers)
        if have:
            h["Range"] = f"bytes={have}-"
        r = self._session().get(url, headers=h, stream=True, timeout=self.s.timeout)
        try:
            if r.status_code == 416 and have:
                # we may already have everything; confirm total size
                total = int((r.headers.get("Content-Range") or "*/0").split("/")[-1] or 0)
                if total and total == have:
                    return have
                part.unlink()
                raise NetworkError("续传位置无效，已重新开始")
            if r.status_code >= 400:
                r.raise_for_status()
            if r.status_code == 206:
                total = int(r.headers["Content-Range"].split("/")[-1])
                mode = "ab"
            else:
                total = int(r.headers.get("Content-Length") or 0) or None
                mode, have = "wb", 0
            with open(part, mode) as f:
                for chunk in r.iter_content(CHUNK):
                    if self._stop.is_set() or self._pause.is_set():
                        raise Aborted()
                    if chunk:
                        f.write(chunk)
                        have += len(chunk)
                        self.speed.add(len(chunk))
            if total and have != total:
                raise NetworkError(f"下载中断：{have}/{total} 字节")
            return have
        except OSError as e:
            if getattr(e, "errno", None) == 28:
                raise DiskFull(str(e)) from e
            raise
        finally:
            r.close()

    # ---------------------------------------------------------------- TikTok video via yt-dlp
    def _ytdlp_video(self, post, parts: Path, stem: str):
        adapter = self.adapters[Platform.TIKTOK]
        last = {"b": 0}

        def hook(d):
            if self._stop.is_set() or self._pause.is_set():
                raise Aborted()
            if d.get("status") == "downloading":
                b = d.get("downloaded_bytes") or 0
                if b > last["b"]:
                    self.speed.add(b - last["b"])
                last["b"] = b
            elif d.get("status") == "finished":
                last["b"] = 0

        ffdir = os.path.dirname(verify.ffmpeg_bin("ffmpeg") or "") or None
        params = {
            "format": adapter.format_spec(self.s.prefer_h264),
            "outtmpl": str(parts / f"{stem}.%(ext)s"),
            "merge_output_format": "mp4",
            "continuedl": True,
            "progress_hooks": [hook],
            "retries": 3, "fragment_retries": 3,
            "overwrites": False,
        }
        if ffdir:
            params["ffmpeg_location"] = ffdir
        with adapter._ydl(params) as ydl:
            try:
                info = ydl.extract_info(post["post_url"].replace("/photo/", "/video/"), download=True)
            except Exception as e:  # noqa: BLE001
                if isinstance(e, Aborted) or "Aborted" in repr(e):
                    raise Aborted() from e
                raise
            rd = (info.get("requested_downloads") or [{}])[0]
            fp = rd.get("filepath") or rd.get("_filename")
            if not fp or not Path(fp).is_file():
                raise NetworkError("视频下载未生成文件")
            if Path(fp).name != f"{stem}.mp4" and list(parts.glob(f"{stem}.f*")):
                raise IntegrityError("视频与音频未成功合并")
            fmts = info.get("requested_formats") or [info]
            expect_audio = any((f.get("acodec") or "none") != "none" for f in fmts)
            return Path(fp), expect_audio
