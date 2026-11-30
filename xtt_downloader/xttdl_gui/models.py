"""Qt table models backed by the SQLite database.

Rows are plain dicts cached in memory; only new / changed rows are re-read,
so a task with thousands of posts stays responsive.  Covers are loaded lazily
by ThumbLoader only for rows that are actually painted.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSize, Qt, Signal

PLATFORM_LABEL = {"x": "X", "tiktok": "TikTok"}
DL_LABEL = {"none": "未下载", "queued": "排队中", "downloading": "下载中", "done": "已完成",
            "failed": "失败", "skipped": "无符合模式的媒体"}
TASK_LABEL = {"pending": "等待中", "running": "采集中", "paused": "已暂停",
              "interrupted": "已中断（可继续）", "complete": "完整采集", "partial": "部分采集",
              "failed": "采集失败"}
MODE_LABEL = {"all": "视频＋图片", "video": "仅视频", "image": "仅图片"}


def kind_label(kind, image_count):
    if kind == "video":
        return "视频"
    if kind == "gif":
        return "GIF"
    if kind == "mixed":
        return "混合"
    if kind == "image":
        return "图集" if (image_count or 0) > 1 else "图片"
    return "未知"


def fmt_ts(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else ""


def fmt_dur(d):
    if not d:
        return ""
    d = int(round(d))
    return f"{d // 60}:{d % 60:02d}"


class PostModel(QAbstractTableModel):
    COLS = ["", "封面", "平台", "作者", "发布时间", "文案", "类型", "图片数", "时长", "下载状态", "原始链接"]
    C_CHECK, C_COVER, C_PLAT, C_AUTHOR, C_TIME, C_CAPTION, C_KIND, C_IMGS, C_DUR, C_STATUS, C_URL = range(11)
    checkedChanged = Signal()

    def __init__(self, db, thumbs, parent=None):
        super().__init__(parent)
        self.db = db
        self.thumbs = thumbs
        self.rows: list[dict] = []
        self.index_of: dict[tuple, int] = {}
        self.checked: set[tuple] = set()
        self.task_ids: list[int] = []
        self._last_seq: dict[int, int] = {}
        thumbs.ready.connect(self._thumb_ready)

    # ---------------------------------------------------------------- loading
    def set_tasks(self, task_ids):
        self.beginResetModel()
        self.task_ids = list(task_ids)
        self.rows, self.index_of, self.checked = [], {}, set()
        self._last_seq = {}
        self.endResetModel()
        self.load_new()
        self.checkedChanged.emit()

    def add_task(self, task_id):
        if task_id not in self.task_ids:
            self.task_ids.append(task_id)
        self.load_new()

    def load_new(self):
        """Append posts collected since the last call (cheap; called on a timer)."""
        new = []
        for tid in self.task_ids:
            last = self._last_seq.get(tid, 0)
            rows = self.db.q("SELECT p.*, tp.seq, tp.task_id FROM task_posts tp JOIN posts p ON"
                             " p.platform=tp.platform AND p.post_id=tp.post_id WHERE tp.task_id=?"
                             " AND tp.seq>? ORDER BY tp.seq", (tid, last))
            for r in rows:
                self._last_seq[tid] = r["seq"]
                key = (r["platform"], r["post_id"])
                if key in self.index_of:
                    continue
                d = dict(r)
                d["_local_cover"] = self._local_cover(key)
                new.append(d)
        if not new:
            return 0
        start = len(self.rows)
        self.beginInsertRows(QModelIndex(), start, start + len(new) - 1)
        for i, d in enumerate(new):
            key = (d["platform"], d["post_id"])
            self.rows.append(d)
            self.index_of[key] = start + i
            self.checked.add(key)          # new posts are selected by default
        self.endInsertRows()
        self.checkedChanged.emit()
        return len(new)

    def _local_cover(self, key):
        """A downloaded image, else a downloaded video (a frame becomes the cover)."""
        m = self.db.q1("SELECT file_path FROM media WHERE platform=? AND post_id=? AND status='done'"
                       " ORDER BY type!='image', idx LIMIT 1", key)
        return m["file_path"] if m else None

    def refresh_post(self, platform, post_id):
        key = (platform, post_id)
        i = self.index_of.get(key)
        if i is None:
            return
        r = self.db.post(platform, post_id)
        if r is None:
            return
        d = dict(r)
        d["seq"] = self.rows[i].get("seq")
        d["task_id"] = self.rows[i].get("task_id")
        d["_local_cover"] = self._local_cover(key)
        self.rows[i] = d
        self.dataChanged.emit(self.index(i, 0), self.index(i, len(self.COLS) - 1))

    def refresh_all_status(self):
        for d in self.rows:
            self.refresh_post(d["platform"], d["post_id"])

    # ---------------------------------------------------------------- checks
    def set_all(self, on: bool):
        self.checked = {(d["platform"], d["post_id"]) for d in self.rows} if on else set()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0))
        self.checkedChanged.emit()

    def set_checked_rows(self, rows, on: bool):
        for i in rows:
            key = (self.rows[i]["platform"], self.rows[i]["post_id"])
            (self.checked.add if on else self.checked.discard)(key)
            self.dataChanged.emit(self.index(i, 0), self.index(i, 0))
        self.checkedChanged.emit()

    def checked_keys(self):
        return [(d["platform"], d["post_id"]) for d in self.rows
                if (d["platform"], d["post_id"]) in self.checked]

    # ---------------------------------------------------------------- Qt API
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if o == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLS[s]
        return None

    def flags(self, idx):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if idx.column() == self.C_CHECK:
            f |= Qt.ItemIsUserCheckable
        return f

    def data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid():
            return None
        d = self.rows[idx.row()]
        c = idx.column()
        key = (d["platform"], d["post_id"])
        if role == Qt.CheckStateRole and c == self.C_CHECK:
            return Qt.Checked if key in self.checked else Qt.Unchecked
        if role == Qt.DecorationRole and c == self.C_COVER:
            pix = self.thumbs.get(f"{key[0]}:{key[1]}", d.get("cover_url"), d.get("_local_cover"))
            return pix or self.thumbs.placeholder(kind_label(d.get("kind"), d.get("image_count")))
        if role == Qt.SizeHintRole and c == self.C_COVER:
            return QSize(64, 64)
        if role == Qt.ToolTipRole:
            if c == self.C_CAPTION:
                return d.get("caption")
            if c == self.C_STATUS and d.get("dl_error"):
                return d["dl_error"]
            if c == self.C_URL:
                return d.get("post_url")
        if role == Qt.UserRole:
            return d
        if role != Qt.DisplayRole:
            return None
        if c == self.C_PLAT:
            return PLATFORM_LABEL.get(d["platform"], d["platform"])
        if c == self.C_AUTHOR:
            h, n = d.get("author_handle") or "", d.get("author_name") or ""
            return f"{n}\n@{h}" if h and n and n != h else (n or h)
        if c == self.C_TIME:
            return fmt_ts(d.get("created_ts"))
        if c == self.C_CAPTION:
            cap = (d.get("caption") or "").replace("\n", " ")
            return cap[:80] + ("…" if len(cap) > 80 else "")
        if c == self.C_KIND:
            return kind_label(d.get("kind"), d.get("image_count"))
        if c == self.C_IMGS:
            if d.get("kind") in ("image", "mixed"):
                return str(d["image_count"]) if d.get("resolved") else "待解析"
            return ""
        if c == self.C_DUR:
            return fmt_dur(d.get("duration"))
        if c == self.C_STATUS:
            s = DL_LABEL.get(d.get("dl_status"), d.get("dl_status"))
            if d.get("dl_status") == "failed" and d.get("dl_error"):
                s += "：" + d["dl_error"][:40]
            return s
        if c == self.C_URL:
            return d.get("post_url")
        return None

    def setData(self, idx, value, role=Qt.EditRole):
        if role == Qt.CheckStateRole and idx.column() == self.C_CHECK:
            d = self.rows[idx.row()]
            key = (d["platform"], d["post_id"])
            on = Qt.CheckState(value) == Qt.Checked
            (self.checked.add if on else self.checked.discard)(key)
            self.dataChanged.emit(idx, idx)
            self.checkedChanged.emit()
            return True
        return False

    def _thumb_ready(self, key):
        plat, pid = key.split(":", 1)
        i = self.index_of.get((plat, pid))
        if i is not None:
            ix = self.index(i, self.C_COVER)
            self.dataChanged.emit(ix, ix)


class TaskModel(QAbstractTableModel):
    COLS = ["编号", "平台", "类型", "链接", "模式", "数量", "状态", "已采集", "已下载/失败", "更新时间", "说明"]

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.rows: list[dict] = []

    def reload(self, query: str = ""):
        self.beginResetModel()
        rows = []
        for t in self.db.tasks(5000):
            d = dict(t)
            if query and query.lower() not in (d["target_url"] + " " + (d["handle"] or "")).lower():
                continue
            d.update({f"s_{k}": v for k, v in self.db.task_stats(d["id"]).items()})
            rows.append(d)
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if o == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLS[s]
        return None

    def data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid():
            return None
        d = self.rows[idx.row()]
        if role == Qt.UserRole:
            return d
        if role == Qt.ToolTipRole:
            return d.get("error") or d.get("target_url")
        if role != Qt.DisplayRole:
            return None
        c = idx.column()
        return [
            str(d["id"]),
            PLATFORM_LABEL.get(d["platform"], d["platform"]),
            "主页" if d["kind"] == "profile" else "单条作品",
            d["target_url"],
            MODE_LABEL.get(d["mode"], d["mode"]),
            ("不限" if d["limit_n"] is None else f"最新 {d['limit_n']}") if d["kind"] == "profile" else "—",
            TASK_LABEL.get(d["status"], d["status"]),
            str(d["collected"]),
            f"{d['s_done']}/{d['s_failed']}",
            fmt_ts(d["updated_at"]),
            (d.get("error") or "")[:60],
        ][c]
