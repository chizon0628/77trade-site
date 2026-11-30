"""Post detail: expand a carousel, tick individual images (逐张勾选), view
images, play videos, locate files, open the original post."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QScrollArea, QSlider, QStackedWidget,
                               QVBoxLayout, QWidget)

from . import fileops
from .models import DL_LABEL, fmt_dur, fmt_ts, kind_label


class _Sig(QObject):
    done = Signal(object)
    error = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn, self.sig = fn, _Sig()

    def run(self):
        try:
            self.sig.done.emit(self.fn())
        except Exception as e:  # noqa: BLE001
            self.sig.error.emit(str(e))


class ImageView(QScrollArea):
    def __init__(self):
        super().__init__()
        self.label = QLabel(alignment=Qt.AlignCenter)
        self.setWidget(self.label)
        self.setWidgetResizable(True)
        self.pix = None

    def show_file(self, path):
        self.pix = QPixmap(str(path))
        self._fit()
        return not self.pix.isNull()

    def _fit(self):
        if self.pix and not self.pix.isNull():
            self.label.setPixmap(self.pix.scaled(self.viewport().size(), Qt.KeepAspectRatio,
                                                 Qt.SmoothTransformation))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()


class VideoView(QWidget):
    """Built-in player (Qt Multimedia, FFmpeg backend: plays H.264 and H.265)."""

    def __init__(self):
        super().__init__()
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PySide6.QtMultimediaWidgets import QVideoWidget
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget(self)
        self.player.setVideoOutput(self.video)
        self.btn = QPushButton("播放")
        self.btn.clicked.connect(self.toggle)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.time = QLabel("0:00 / 0:00")
        self.player.durationChanged.connect(lambda d: (self.slider.setRange(0, d), self._t()))
        self.player.positionChanged.connect(lambda p: (self.slider.setValue(p), self._t()))
        self.player.playbackStateChanged.connect(
            lambda s: self.btn.setText("暂停" if s == QMediaPlayer.PlayingState else "播放"))
        self.player.errorOccurred.connect(lambda e, msg: self.time.setText("无法播放：" + msg))
        bar = QHBoxLayout()
        bar.addWidget(self.btn)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.time)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.video, 1)
        lay.addLayout(bar)

    def _t(self):
        self.time.setText(f"{fmt_dur(self.player.position() / 1000) or '0:00'} / "
                          f"{fmt_dur(self.player.duration() / 1000) or '0:00'}")

    def load(self, path):
        self.player.setSource(QUrl.fromLocalFile(str(path)))

    def toggle(self):
        from PySide6.QtMultimedia import QMediaPlayer
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def stop(self):
        self.player.stop()
        self.player.setSource(QUrl())


class DetailDialog(QDialog):
    downloadRequested = Signal(str, str, list)     # platform, post_id, [idx]

    def __init__(self, engine, thumbs, platform, post_id, parent=None):
        super().__init__(parent)
        self.engine, self.thumbs = engine, thumbs
        self.platform, self.post_id = platform, post_id
        self.setWindowTitle("作品详情")
        self.resize(1000, 700)

        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.list = QListWidget()
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setIconSize(QSize(120, 120))
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMinimumWidth(300)
        self.list.currentItemChanged.connect(self._preview)
        self.list.itemDoubleClicked.connect(lambda it: self._open_system())
        thumbs.ready.connect(self._thumb_ready)

        self.viewer = QStackedWidget()
        self.empty = QLabel("选择左侧媒体进行预览\n（已下载的文件可在此查看或播放）", alignment=Qt.AlignCenter)
        self.image = ImageView()
        self.videov = None          # created lazily (multimedia backend start-up cost)
        self.viewer.addWidget(self.empty)
        self.viewer.addWidget(self.image)

        self.b_resolve = QPushButton("解析媒体列表")
        self.b_all = QPushButton("全选")
        self.b_none = QPushButton("取消全选")
        self.b_dl = QPushButton("下载勾选的媒体")
        self.b_dl.setObjectName("primary")
        self.b_locate = QPushButton("定位文件")
        self.b_sys = QPushButton("用系统程序打开")
        self.b_web = QPushButton("打开原始作品")
        self.b_resolve.clicked.connect(self.resolve)
        self.b_all.clicked.connect(lambda: self._check_all(True))
        self.b_none.clicked.connect(lambda: self._check_all(False))
        self.b_dl.clicked.connect(self._download)
        self.b_locate.clicked.connect(self._locate)
        self.b_sys.clicked.connect(self._open_system)
        self.b_web.clicked.connect(lambda: fileops.open_url(self.post["post_url"]))

        left = QVBoxLayout()
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        for b in (self.b_resolve, self.b_all, self.b_none):
            row.addWidget(b)
        left.addLayout(row)
        left.addWidget(self.b_dl)
        right = QVBoxLayout()
        right.addWidget(self.viewer, 1)
        row2 = QHBoxLayout()
        for b in (self.b_locate, self.b_sys, self.b_web):
            row2.addWidget(b)
        right.addLayout(row2)
        body = QHBoxLayout()
        body.addLayout(left, 2)
        body.addLayout(right, 3)
        lay = QVBoxLayout(self)
        lay.addWidget(self.info)
        lay.addLayout(body, 1)
        self.reload()
        if not self.post["resolved"]:
            self.resolve()
        # follow download progress live (status labels / previews)
        from PySide6.QtCore import QTimer
        self._sig = self._state_sig()
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    def _state_sig(self):
        rows = self.engine.db.media_of(self.platform, self.post_id)
        p = self.engine.db.post(self.platform, self.post_id)
        return (p["dl_status"], tuple((m["idx"], m["status"]) for m in rows))

    def _poll(self):
        sig = self._state_sig()
        if sig != self._sig:
            self._sig = sig
            cur = self.list.currentRow()
            self.reload()
            if 0 <= cur < self.list.count():
                self.list.setCurrentRow(cur)

    # ---------------------------------------------------------------- data
    def reload(self):
        self.post = dict(self.engine.db.post(self.platform, self.post_id))
        p = self.post
        self.info.setText(
            f"<b>{p['author_name']}</b> @{p['author_handle']} · {fmt_ts(p['created_ts'])} · "
            f"{kind_label(p['kind'], p['image_count'])} · 下载状态：{DL_LABEL.get(p['dl_status'])}"
            f"{('（' + p['dl_error'] + '）') if p.get('dl_error') else ''}<br>"
            f"{(p['caption'] or '').replace(chr(10), '<br>')}<br>"
            f"<a href='{p['post_url']}'>{p['post_url']}</a>")
        self.info.setOpenExternalLinks(True)
        checked = {self.list.item(i).data(Qt.UserRole)["idx"]: self.list.item(i).checkState()
                   for i in range(self.list.count())}
        self.list.clear()
        for m in self.engine.db.media_of(self.platform, self.post_id):
            m = dict(m)
            exists = bool(m["file_path"]) and Path(m["file_path"]).is_file()
            label = f"#{m['idx']} {'视频' if m['type'] == 'video' else 'GIF' if m['type'] == 'gif' else '图片'}"
            label += "\n" + ("已下载" if m["status"] == "done" and exists else
                             "文件已丢失" if m["status"] == "done" else DL_LABEL.get(m["status"], m["status"]))
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, m)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(checked.get(m["idx"], Qt.Checked if m["selected"] else Qt.Unchecked))
            key = f"m:{self.platform}:{self.post_id}:{m['idx']}"
            pix = self.thumbs.get(key, m["url"] if m["type"] == "image" else self.post.get("cover_url"),
                                  m["file_path"] if exists else None)
            if pix:
                it.setIcon(QIcon(pix))
            self.list.addItem(it)
        self.b_resolve.setText("重新解析" if self.post["resolved"] else "解析媒体列表")

    def resolve(self):
        self.b_resolve.setEnabled(False)
        self.b_resolve.setText("解析中…")
        job = _Job(lambda: self.engine.resolve_post(
            __import__("xttdl.models", fromlist=["Platform"]).Platform(self.platform), self.post_id))
        job.sig.done.connect(lambda _: (self.b_resolve.setEnabled(True), self.reload()))
        job.sig.error.connect(lambda e: (self.b_resolve.setEnabled(True),
                                         self.b_resolve.setText("重新解析"),
                                         QMessageBox.warning(self, "解析失败", e)))
        self._job = job
        QThreadPool.globalInstance().start(job)

    def _thumb_ready(self, key):
        if not key.startswith(f"m:{self.platform}:{self.post_id}:"):
            return
        idx = int(key.rsplit(":", 1)[1])
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.UserRole)["idx"] == idx:
                pix = self.thumbs.get(key)
                if pix:
                    it.setIcon(QIcon(pix))

    # ---------------------------------------------------------------- actions
    def _check_all(self, on):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def checked_indexes(self):
        return [self.list.item(i).data(Qt.UserRole)["idx"] for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]

    def _download(self):
        idx = self.checked_indexes()
        if not idx:
            QMessageBox.information(self, "提示", "请至少勾选一个媒体")
            return
        from xttdl.models import Mode, Platform
        self.engine.download_posts(Platform(self.platform), [self.post_id], Mode.ALL,
                                   {self.post_id: idx})
        self.downloadRequested.emit(self.platform, self.post_id, idx)
        self.b_dl.setText(f"已加入下载队列（{len(idx)} 个）")

    def _current_file(self):
        it = self.list.currentItem()
        if not it:
            return None, None
        m = it.data(Qt.UserRole)
        fp = m.get("file_path")
        return (fp if fp and Path(fp).is_file() else None), m

    def _preview(self, *_):
        fp, m = self._current_file()
        if self.videov:
            self.videov.stop()
        if not fp:
            self.empty.setText("该媒体尚未下载，或文件已被移动/删除" if m else "选择左侧媒体进行预览")
            self.viewer.setCurrentWidget(self.empty)
            return
        if m["type"] in ("video", "gif"):
            if self.videov is None:
                self.videov = VideoView()
                self.viewer.addWidget(self.videov)
            self.videov.load(fp)
            self.viewer.setCurrentWidget(self.videov)
            self.videov.player.play()
        else:
            self.image.show_file(fp)
            self.viewer.setCurrentWidget(self.image)

    def _locate(self):
        fp, m = self._current_file()
        if not fp:
            QMessageBox.information(self, "提示", "请先选择一个已下载的媒体（文件不存在时无法定位）")
            return
        fileops.reveal_file(fp)

    def _open_system(self):
        fp, m = self._current_file()
        if fp:
            fileops.open_with_system(fp)

    def done(self, r):
        if getattr(self, "_timer", None):
            self._timer.stop()
        if self.videov:
            self.videov.stop()
        super().done(r)
