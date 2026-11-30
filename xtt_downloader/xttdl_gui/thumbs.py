"""Asynchronous cover thumbnails with a disk cache.

Uses QNetworkAccessManager (non-blocking, GUI thread) so scrolling through
thousands of posts never freezes the window; only visible rows request covers.
A downloaded local image is preferred over the network cover.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest

VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
RETRY_AFTER = 30
MAX_TRIES = 3


class _FrameJob(QRunnable):
    """Grab one frame of a downloaded video as its cover (ffmpeg)."""

    def __init__(self, loader, key, video, out):
        super().__init__()
        self.loader, self.key, self.video, self.out = loader, key, video, out

    def run(self):
        from xttdl.verify import ffmpeg_bin
        ff = ffmpeg_bin("ffmpeg")
        if ff:
            subprocess.run([ff, "-v", "error", "-y", "-ss", "0.5", "-i", str(self.video), "-frames:v", "1",
                            "-vf", "scale=240:-2", str(self.out)], capture_output=True,
                           creationflags=0x08000000 if sys.platform == "win32" else 0)
        self.loader._frame_done.emit(self.key)


UA = b"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"


class ThumbLoader(QObject):
    ready = Signal(str)          # key
    _frame_done = Signal(str)

    def __init__(self, cache_dir: Path, size=QSize(96, 96), parent=None):
        super().__init__(parent)
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.size = size
        self.mem: dict[str, QPixmap] = {}
        self.pending: set[str] = set()
        self.failed: dict[str, tuple[int, float]] = {}     # key -> (tries, last time)
        self.nam = QNetworkAccessManager(self)
        self.nam.finished.connect(self._done)
        self._frame_done.connect(self._frame_ready)
        self._placeholders: dict[str, QPixmap] = {}

    def placeholder(self, text: str) -> QPixmap:
        if text not in self._placeholders:
            pm = QPixmap(self.size)
            pm.fill(QColor("#e4e8f0"))
            p = QPainter(pm)
            p.setPen(QColor("#7b8598"))
            p.drawText(pm.rect(), Qt.AlignCenter, text)
            p.end()
            self._placeholders[text] = pm
        return self._placeholders[text]

    def _frame_ready(self, key):
        self.pending.discard(key)
        f = self._file(key)
        img = QImage(str(f)) if f.is_file() else QImage()
        if not img.isNull():
            self.mem[key] = self._scaled(img)
            self.ready.emit(key)

    def _file(self, key):
        return self.cache_dir / (hashlib.sha1(key.encode()).hexdigest() + ".jpg")

    def _scaled(self, img: QImage) -> QPixmap:
        return QPixmap.fromImage(img.scaled(self.size, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def get(self, key: str, url: str | None = None, local: str | None = None) -> QPixmap | None:
        """Return the pixmap if available now, else start loading and return None."""
        if key in self.mem:
            return self.mem[key]
        f = self._file(key)
        if local and Path(local).is_file():
            if Path(local).suffix.lower() in VIDEO_EXT:
                if not f.is_file() and key not in self.pending:
                    self.pending.add(key)
                    QThreadPool.globalInstance().start(_FrameJob(self, key, local, f))
                    return None
            else:
                img = QImage(local)
                if not img.isNull():
                    self.mem[key] = self._scaled(img)
                    return self.mem[key]
        if f.is_file():
            img = QImage(str(f))
            if not img.isNull():
                self.mem[key] = self._scaled(img)
                return self.mem[key]
        tries, last = self.failed.get(key, (0, 0.0))
        if url and key not in self.pending and tries < MAX_TRIES and time.time() - last > RETRY_AFTER * tries:
            self.pending.add(key)
            req = QNetworkRequest(QUrl(url))
            req.setRawHeader(b"User-Agent", UA)
            if "tiktok" in url:
                req.setRawHeader(b"Referer", b"https://www.tiktok.com/")
            req.setAttribute(QNetworkRequest.Attribute.User, key)
            req.setTransferTimeout(20000)
            self.nam.get(req)
        return None

    def _done(self, reply):
        key = reply.request().attribute(QNetworkRequest.Attribute.User)
        self.pending.discard(key)
        data = bytes(reply.readAll())
        reply.deleteLater()
        img = QImage.fromData(data)
        if img.isNull():
            tries, _ = self.failed.get(key, (0, 0.0))
            self.failed[key] = (tries + 1, time.time())
            return
        self.failed.pop(key, None)
        small = img.scaled(QSize(240, 240), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        small.save(str(self._file(key)), "JPG", 85)
        self.mem[key] = self._scaled(img)
        self.ready.emit(key)
