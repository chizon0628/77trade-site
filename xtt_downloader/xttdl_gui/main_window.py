"""Main window: 采集 / 下载管理 / 历史记录 / 登录管理 / 设置 + 实时运行日志."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QModelIndex, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDockWidget,
                               QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton,
                               QSpinBox, QSplitter, QStackedWidget, QTableView, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from xttdl import APP_NAME, APP_VERSION
from xttdl.linkparse import extract_urls, is_short, parse
from xttdl.models import Mode, Platform, UnsupportedLink

from . import fileops
from .bridge import EngineBridge
from .detail_dialog import DetailDialog
from .models import PLATFORM_LABEL, TASK_LABEL, PostModel, TaskModel
from .thumbs import ThumbLoader


def _btn(text, slot=None, primary=False, name=None):
    b = QPushButton(text)
    if primary:
        b.setObjectName("primary")
    if name:
        b.setObjectName(name)
    if slot:
        b.clicked.connect(slot)
    return b


def _human_bytes(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.1f} {u}" if u != "B" else f"{int(n)} B"
        n /= 1024


# ====================================================================== 采集
class CollectPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        eng = win.engine
        self.batch: list[int] = []

        # ---- 链接输入区 + 平台识别区
        self.links = QPlainTextEdit()
        self.links.setPlaceholderText("粘贴 X 或 TikTok 链接，每行一个，可一次粘贴多条：\n"
                                      "  https://x.com/用户名/status/作品ID\n"
                                      "  https://www.tiktok.com/@用户名\n"
                                      "  https://vm.tiktok.com/短链接/")
        self.links.setMaximumHeight(110)
        self.recog = QLabel("平台识别：等待输入链接")
        self.recog.setObjectName("hint")
        self.recog.setWordWrap(True)
        self._recog_timer = QTimer(self, singleShot=True, interval=300)
        self._recog_timer.timeout.connect(self.update_recognition)
        self.links.textChanged.connect(self._recog_timer.start)

        # ---- 登录状态
        self.login_x = QLabel()
        self.login_tt = QLabel()
        login_btn = _btn("登录管理", lambda: win.go("login"))

        # ---- 采集模式 / 数量
        self.mode_group = QButtonGroup(self)
        modes = QHBoxLayout()
        for i, (m, t) in enumerate([(Mode.ALL, "视频＋图片"), (Mode.VIDEO, "仅视频"), (Mode.IMAGE, "仅图片")]):
            rb = QRadioButton(t)
            rb.setProperty("mode", m.value)
            self.mode_group.addButton(rb, i)
            modes.addWidget(rb)
            rb.setChecked(i == 0)
        self.count = QComboBox()
        self.count.addItems(["最新 30 条", "最新 100 条", "最新 300 条", "自定义数量", "不限数量"])
        self.custom = QSpinBox()
        self.custom.setRange(1, 1_000_000)
        self.custom.setValue(50)
        self.custom.setEnabled(False)
        self.count.currentIndexChanged.connect(lambda i: self.custom.setEnabled(i == 3))
        self.incremental = QCheckBox("增量更新（只采集比上次更新的作品）")

        self.b_start = _btn("开始采集", self.start, primary=True)
        self.b_pause = _btn("暂停采集", self.pause)
        self.b_resume = _btn("继续采集", self.resume)
        self.b_stop = _btn("停止采集", self.stop, name="danger")

        opts = QGridLayout()
        opts.addWidget(QLabel("采集模式"), 0, 0)
        opts.addLayout(modes, 0, 1)
        opts.addWidget(QLabel("采集数量"), 0, 2)
        cnt = QHBoxLayout()
        cnt.addWidget(self.count)
        cnt.addWidget(self.custom)
        opts.addLayout(cnt, 0, 3)
        opts.addWidget(self.incremental, 1, 1, 1, 3)
        opts.setColumnStretch(4, 1)
        btns = QHBoxLayout()
        for b in (self.b_start, self.b_pause, self.b_resume, self.b_stop):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(QLabel("登录状态："))
        btns.addWidget(self.login_x)
        btns.addWidget(self.login_tt)
        btns.addWidget(login_btn)

        # ---- 本批任务
        self.tasks = QTreeWidget()
        self.tasks.setHeaderLabels(["任务", "平台", "链接", "状态", "已采集", "说明"])
        self.tasks.setRootIsDecorated(False)
        self.tasks.setMaximumHeight(130)
        self.tasks.header().setSectionResizeMode(2, QHeaderView.Stretch)

        # ---- 作品预览
        self.model = PostModel(eng.db, win.thumbs, self)
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.view.verticalHeader().setDefaultSectionSize(68)
        self.view.verticalHeader().hide()
        self.view.setWordWrap(False)
        self.view.setIconSize(win.thumbs.size)
        hh = self.view.horizontalHeader()
        for c, w in [(0, 30), (1, 72), (2, 60), (3, 150), (4, 120), (6, 50), (7, 56), (8, 56), (9, 150)]:
            self.view.setColumnWidth(c, w)
        hh.setSectionResizeMode(PostModel.C_CAPTION, QHeaderView.Stretch)
        self.view.setColumnWidth(PostModel.C_URL, 260)
        self.view.doubleClicked.connect(self.open_detail)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.context_menu)
        self.model.checkedChanged.connect(self.update_counts)

        self.sel_label = QLabel()
        pv = QHBoxLayout()
        for b in (_btn("全选", lambda: self.model.set_all(True)),
                  _btn("取消全选", lambda: self.model.set_all(False)),
                  _btn("勾选所选行", lambda: self.model.set_checked_rows(self._sel_rows(), True)),
                  _btn("取消勾选所选行", lambda: self.model.set_checked_rows(self._sel_rows(), False)),
                  _btn("查看详情 / 逐张勾选", lambda: self.open_detail(self.view.currentIndex()))):
            pv.addWidget(b)
        pv.addStretch(1)
        pv.addWidget(self.sel_label)
        pv.addWidget(_btn("下载选中作品", self.download_checked, primary=True))
        pv.addWidget(_btn("下载全部作品", self.download_all))

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>链接输入</b>（无需选择平台，软件自动识别）"))
        lay.addWidget(self.links)
        lay.addWidget(self.recog)
        lay.addLayout(opts)
        lay.addLayout(btns)
        lay.addWidget(self.tasks)
        lay.addWidget(QLabel("<b>作品预览</b>（双击查看详情；多图作品可展开逐张勾选）"))
        lay.addLayout(pv)
        lay.addWidget(self.view, 1)
        self.update_login()
        self.update_buttons()
        self.update_counts()

    # ---------------------------------------------------------------- helpers
    def _sel_rows(self):
        return sorted({i.row() for i in self.view.selectionModel().selectedRows()})

    def mode(self) -> Mode:
        return Mode(self.mode_group.checkedButton().property("mode"))

    def limit(self):
        i = self.count.currentIndex()
        return [30, 100, 300, self.custom.value(), None][i]

    def update_recognition(self):
        urls = extract_urls(self.links.toPlainText())
        if not urls:
            self.recog.setText("平台识别：等待输入链接")
            return
        parts, bad = {}, []
        for u in urls:
            if is_short(u):
                key = "短链接（开始时自动解析）"
            else:
                try:
                    t = parse(u)
                    key = f"{PLATFORM_LABEL[t.platform.value]} {'主页' if t.kind == 'profile' else '作品'}"
                except UnsupportedLink:
                    bad.append(u)
                    continue
            parts[key] = parts.get(key, 0) + 1
        txt = "平台识别：" + "，".join(f"{k} {v} 个" for k, v in parts.items())
        if bad:
            txt += f"；<span style='color:#c0392b'>无法识别 {len(bad)} 个：{bad[0][:60]}</span>"
        self.recog.setText(txt)

    def update_login(self):
        for lab, p in ((self.login_x, Platform.X), (self.login_tt, Platform.TIKTOK)):
            st = self.win.engine.cookies.status(p)
            lab.setText(f"{p.folder}：{'已登录' if st['logged_in'] else '未登录'}")
            lab.setObjectName("ok" if st["logged_in"] else "warn")
            lab.style().unpolish(lab)
            lab.style().polish(lab)

    def update_counts(self):
        self.sel_label.setText(f"已勾选 {len(self.model.checked)} / 共 {len(self.model.rows)} 条")

    def update_buttons(self):
        active = set(self.win.engine.active_tasks()) & set(self.batch)
        resumable = [t for t in self.batch if (self.win.engine.db.task(t) or {"status": ""})["status"]
                     in ("paused", "partial", "interrupted")]
        self.b_pause.setEnabled(bool(active))
        self.b_stop.setEnabled(bool(active))
        self.b_resume.setEnabled(bool(resumable) and not active)

    def refresh_tasks(self):
        db = self.win.engine.db
        self.tasks.clear()
        for tid in self.batch:
            t = db.task(tid)
            if not t:
                continue
            it = QTreeWidgetItem([f"#{tid}", PLATFORM_LABEL.get(t["platform"]), t["target_url"],
                                  TASK_LABEL.get(t["status"], t["status"]), str(t["collected"]),
                                  t["error"] or ""])
            it.setToolTip(5, t["error"] or "")
            self.tasks.addTopLevelItem(it)
        self.update_buttons()

    # ---------------------------------------------------------------- actions
    def start(self):
        text = self.links.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "提示", "请先粘贴 X 或 TikTok 链接")
            return
        self.b_start.setEnabled(False)
        self.b_start.setText("正在识别链接…")
        QTimer.singleShot(0, lambda: self._start(text))

    def _start(self, text):
        try:
            res = self.win.engine.add_links(text, self.mode(), self.limit(), self.incremental.isChecked())
        finally:
            self.b_start.setEnabled(True)
            self.b_start.setText("开始采集")
        ok = [r for r in res if "task_id" in r]
        bad = [r for r in res if "error" in r]
        for r in bad:
            self.win.log("error", f"链接无法使用：{r['url']} — {r['error']}")
        if bad:
            QMessageBox.warning(self, "部分链接无法识别",
                                "\n".join(f"{r['url']}\n  → {r['error']}" for r in bad[:10]))
        if not ok:
            return
        self.batch = [r["task_id"] for r in ok]
        self.model.set_tasks(self.batch)
        self.refresh_tasks()
        self.win.log("info", f"已创建 {len(ok)} 个采集任务")

    def pause(self):
        for t in self.batch:
            self.win.engine.pause_task(t)

    def stop(self):
        for t in self.batch:
            self.win.engine.stop_task(t)

    def resume(self):
        for t in self.batch:
            st = self.win.engine.db.task(t)["status"]
            if st in ("paused", "partial", "interrupted"):
                self.win.engine.start_task(t)
        self.refresh_tasks()

    def show_tasks(self, task_ids):
        """Used by 历史记录 → 查看作品 / 继续采集."""
        self.batch = list(task_ids)
        self.model.set_tasks(self.batch)
        self.refresh_tasks()

    def _download(self, keys):
        if not keys:
            QMessageBox.information(self, "提示", "没有勾选任何作品")
            return
        by = {}
        for plat, pid in keys:
            by.setdefault(plat, []).append(pid)
        n = 0
        for plat, pids in by.items():
            n += self.win.engine.download_posts(Platform(plat), pids, self.mode())
        self.win.log("info", f"已加入下载队列：{n} 条作品（模式：{self.mode_group.checkedButton().text()}）")
        self.model.refresh_all_status()

    def download_checked(self):
        self._download(self.model.checked_keys())

    def download_all(self):
        self._download([(d["platform"], d["post_id"]) for d in self.model.rows])

    def open_detail(self, idx: QModelIndex):
        if not idx or not idx.isValid():
            QMessageBox.information(self, "提示", "请先在列表中选择一条作品")
            return
        d = self.model.rows[idx.row()]
        dlg = DetailDialog(self.win.engine, self.win.thumbs, d["platform"], d["post_id"], self)
        dlg.downloadRequested.connect(
            lambda plat, pid, idx: self.win.log("info", f"已加入下载队列：{plat}/{pid} 的 {len(idx)} 个媒体"))
        dlg.exec()
        self.model.refresh_post(d["platform"], d["post_id"])

    def context_menu(self, pos):
        idx = self.view.indexAt(pos)
        if not idx.isValid():
            return
        d = self.model.rows[idx.row()]
        m = QMenu(self)
        m.addAction("查看详情 / 预览", lambda: self.open_detail(idx))
        m.addAction("打开原始作品", lambda: fileops.open_url(d["post_url"]))
        m.addAction("定位已下载文件", lambda: self.win.reveal_post(d["platform"], d["post_id"]))
        m.addAction("下载此作品", lambda: self._download([(d["platform"], d["post_id"])]))
        m.exec(self.view.viewport().mapToGlobal(pos))


# ====================================================================== 下载管理
class DownloadsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.progress = QProgressBar()
        self.progress.setFormat("%v / %m 条作品")
        self.stats = QLabel()
        self.speed = QLabel()
        self.speed.setObjectName("big")
        btns = QHBoxLayout()
        for b in (_btn("开始 / 继续下载", self.start, primary=True), _btn("暂停下载", self.pause),
                  _btn("停止下载", self.stop, name="danger"), _btn("重试失败项", self.retry),
                  _btn("检查文件是否存在", self.audit),
                  _btn("打开下载目录", lambda: fileops.open_folder(win.engine.settings["download_root"]))):
            btns.addWidget(b)
        btns.addStretch(1)
        self.state = QLabel()

        self.table = QTreeWidget()
        self.table.setHeaderLabels(["平台", "作者", "作品ID", "类型", "状态", "文件", "失败原因"])
        self.table.setRootIsDecorated(False)
        self.table.header().setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.itemDoubleClicked.connect(self._open)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)

        top = QHBoxLayout()
        top.addWidget(self.speed)
        top.addWidget(self.stats, 1)
        lay = QVBoxLayout(self)
        lay.addLayout(btns)
        lay.addWidget(self.state)
        lay.addWidget(self.progress)
        lay.addLayout(top)
        lay.addWidget(QLabel("<b>下载列表</b>（双击查看详情/预览，右键可定位文件）"))
        lay.addWidget(self.table, 1)
        self._sig = None

    def start(self):
        self.win.engine.downloader.start()

    def pause(self):
        self.win.engine.downloader.pause()

    def stop(self):
        if QMessageBox.question(self, "停止下载", "停止后将清空下载队列（已下载的部分会保留，"
                                "下次可继续）。确定停止吗？") == QMessageBox.Yes:
            self.win.engine.downloader.stop()

    def retry(self):
        n = self.win.engine.downloader.retry_failed()
        self.win.engine.downloader.start()
        self.win.log("info", f"重新排队失败项：{n} 条")

    def audit(self):
        r = self.win.engine.db.audit_files()
        QMessageBox.information(self, "检查结果",
                                f"检查了 {r['checked']} 个已下载文件，其中 {r['missing']} 个已被移动或删除。"
                                + ("\n这些作品已标记为“未下载”，可重新下载。" if r["missing"] else ""))
        self.refresh(force=True)

    def refresh(self, force=False):
        db = self.win.engine.db
        dl = self.win.engine.downloader
        c = db.q1("SELECT SUM(dl_status='queued') q, SUM(dl_status='downloading') d,"
                  " SUM(dl_status='done') ok, SUM(dl_status='failed') f FROM posts")
        q, d, ok, f = (c["q"] or 0), (c["d"] or 0), (c["ok"] or 0), (c["f"] or 0)
        total = q + d + ok + f
        self.progress.setMaximum(max(total, 1))
        self.progress.setValue(ok + f)
        st = db.stats()
        self.stats.setText(f"排队 {q}　下载中 {d}　已完成 {ok}　失败 {f}　"
                           f"｜ 已保存文件 {st['done'] or 0} 个，共 {_human_bytes(st['bytes'] or 0)}")
        self.speed.setText(f"{_human_bytes(dl.speed.rate())}/s")
        state = ("空闲（队列为空）" if dl.running and not dl._pause.is_set() and q + d == 0 else
                 "下载中" if dl.running and not dl._pause.is_set() else
                 "已暂停" if dl._pause.is_set() else "已停止" if dl._stop.is_set() else "空闲")
        self.state.setText(f"下载状态：{state}　并发数：{dl.s.workers}　保存到：{dl.s.root}")
        sig = (q, d, ok, f, st["done"])
        if not force and sig == self._sig:
            return
        self._sig = sig
        rows = db.q("SELECT p.platform, p.post_id, p.author_name, p.author_handle, p.kind,"
                    " p.image_count, p.dl_status, p.dl_error,"
                    " (SELECT COUNT(*) FROM media m WHERE m.platform=p.platform AND m.post_id=p.post_id"
                    "   AND m.status='done') nfiles"
                    " FROM posts p WHERE p.dl_status NOT IN ('none') ORDER BY"
                    " CASE p.dl_status WHEN 'downloading' THEN 0 WHEN 'failed' THEN 1 WHEN 'queued' THEN 2"
                    " ELSE 3 END, p.rowid DESC LIMIT 1000")
        from .models import DL_LABEL, kind_label
        self.table.clear()
        for r in rows:
            it = QTreeWidgetItem([PLATFORM_LABEL.get(r["platform"]), f"{r['author_name']} @{r['author_handle']}",
                                  r["post_id"], kind_label(r["kind"], r["image_count"]),
                                  DL_LABEL.get(r["dl_status"], r["dl_status"]), str(r["nfiles"]),
                                  r["dl_error"] or ""])
            it.setData(0, Qt.UserRole, (r["platform"], r["post_id"]))
            it.setToolTip(6, r["dl_error"] or "")
            self.table.addTopLevelItem(it)

    def _open(self, it):
        plat, pid = it.data(0, Qt.UserRole)
        DetailDialog(self.win.engine, self.win.thumbs, plat, pid, self).exec()

    def _menu(self, pos):
        it = self.table.itemAt(pos)
        if not it:
            return
        plat, pid = it.data(0, Qt.UserRole)
        m = QMenu(self)
        m.addAction("查看详情 / 预览", lambda: self._open(it))
        m.addAction("定位文件", lambda: self.win.reveal_post(plat, pid))
        m.addAction("打开原始作品", lambda: fileops.open_url(self.win.engine.db.post(plat, pid)["post_url"]))
        m.exec(self.table.viewport().mapToGlobal(pos))


# ====================================================================== 历史记录
class HistoryPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.model = TaskModel(win.engine.db, self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索账号或链接…")
        self.search.textChanged.connect(lambda: self.model.reload(self.search.text()))
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.view.verticalHeader().hide()
        self.view.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.view.doubleClicked.connect(lambda i: self.show_posts())
        btns = QHBoxLayout()
        btns.addWidget(self.search, 1)
        for b in (_btn("查看作品", self.show_posts, primary=True), _btn("继续采集", self.resume),
                  _btn("增量更新", self.refresh_task), _btn("下载该任务", self.download),
                  _btn("检查文件", self.audit), _btn("刷新", lambda: self.model.reload(self.search.text()))):
            btns.addWidget(b)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>历史记录</b>：所有采集任务。“部分采集”和“已中断”的任务可以继续采集；"
                             "“增量更新”只采集该账号的新作品。"))
        lay.addLayout(btns)
        lay.addWidget(self.view, 1)
        self.model.reload()

    def _current(self):
        i = self.view.currentIndex()
        if not i.isValid():
            QMessageBox.information(self, "提示", "请先选择一条记录")
            return None
        return self.model.rows[i.row()]

    def show_posts(self):
        t = self._current()
        if t:
            self.win.collect.show_tasks([t["id"]])
            self.win.go("collect")

    def resume(self):
        t = self._current()
        if not t:
            return
        if t["status"] in ("running", "pending"):
            QMessageBox.information(self, "提示", "该任务正在进行中")
            return
        if t["status"] == "complete":
            QMessageBox.information(self, "提示", "该任务已完整采集。如需获取新作品，请使用“增量更新”。")
            return
        self.win.engine.start_task(t["id"])
        self.win.collect.show_tasks([t["id"]])
        self.win.go("collect")

    def refresh_task(self):
        t = self._current()
        if not t:
            return
        if t["kind"] != "profile":
            QMessageBox.information(self, "提示", "增量更新只适用于主页采集任务")
            return
        self.win.engine.refresh_task(t["id"])
        self.win.collect.show_tasks([t["id"]])
        self.win.go("collect")

    def download(self):
        t = self._current()
        if t:
            n = self.win.engine.download_task(t["id"])
            self.win.log("info", f"任务 #{t['id']}：{n} 条作品加入下载队列")
            self.win.go("downloads")

    def audit(self):
        t = self._current()
        if t:
            r = self.win.engine.db.audit_files(t["id"])
            QMessageBox.information(self, "检查结果", f"任务 #{t['id']}：检查 {r['checked']} 个文件，"
                                    f"{r['missing']} 个已被移动或删除。")
            self.model.reload(self.search.text())


# ====================================================================== 登录管理
class LoginPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        note = QLabel(
            "<b>关于登录</b><br>"
            "• 出于安全原因，软件<b>不会读取你日常使用的 Chrome 的登录状态</b>（Chrome 对 Cookie 做了应用绑定加密，"
            "强行读取等于绕过安全保护）。<br>"
            "• 推荐：点击“打开登录窗口”，在软件自带的独立浏览器窗口中登录一次。它与你的 Chrome 完全隔离，互不影响。<br>"
            "• 备用：用浏览器扩展导出 cookies.txt 后导入（约两周需要重新导出一次）。<br>"
            "• 登录信息只保存在本机，并用 Windows 账户加密；不会上传，也不会写进日志。<br>"
            "• TikTok 不登录也能采集公开内容；X 的主页批量采集必须登录。")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.boxes = {}
        for p in Platform:
            g = QGroupBox(p.folder)
            st = QLabel()
            row = QHBoxLayout(g)
            row.addWidget(st, 1)
            row.addWidget(_btn("打开登录窗口", lambda _=False, p=p: self.login(p), primary=True))
            row.addWidget(_btn("导入 cookies.txt", lambda _=False: self.import_txt()))
            row.addWidget(_btn("退出登录（清除本机凭证）", lambda _=False, p=p: self.logout(p)))
            self.boxes[p] = st
            lay.addWidget(g)
        lay.addStretch(1)
        self.refresh()

    def refresh(self):
        for p, lab in self.boxes.items():
            s = self.win.engine.cookies.status(p)
            exp = time.strftime("%Y-%m-%d", time.localtime(s["expires"])) if s["expires"] else "未知"
            lab.setText(("✅ 已登录" if s["logged_in"] else "❌ 未登录") +
                        (f"　凭证有效期至 {exp}" if s["logged_in"] else "") +
                        ("　（已加密保存）" if s["encrypted"] else "　（非 Windows 环境：未加密）"))
        self.win.collect.update_login()

    def login(self, p):
        from .login_window import LoginWindow
        dlg = LoginWindow(p, self.win.engine.data_dir / "webprofile", self.win.engine.cookies, self)
        if dlg.exec():
            self.win.log("info", f"{p.folder} 登录状态已保存")
        self.refresh()

    def import_txt(self):
        f, _ = QFileDialog.getOpenFileName(self, "选择 cookies.txt", "", "Cookie 文件 (*.txt);;所有文件 (*)")
        if not f:
            return
        try:
            res = self.win.engine.cookies.import_cookies_txt(f)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", f"不是有效的 cookies.txt 文件：{e}")
            return
        if not res:
            QMessageBox.warning(self, "导入结果", "文件中没有 X 或 TikTok 的 Cookie")
        else:
            QMessageBox.information(self, "导入结果", "\n".join(
                f"{p.folder}：{n} 个 Cookie，"
                f"{'已检测到登录' if self.win.engine.cookies.status(p)['logged_in'] else '未发现登录凭证'}"
                for p, n in res.items()))
        self.refresh()

    def logout(self, p):
        if QMessageBox.question(self, "退出登录", f"清除本机保存的 {p.folder} 登录凭证？") == QMessageBox.Yes:
            self.win.engine.cookies.clear(p)
            import shutil
            shutil.rmtree(self.win.engine.data_dir / "webprofile" / p.value, ignore_errors=True)
            self.refresh()


# ====================================================================== 设置
class SettingsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        s = win.engine.settings
        self.root = QLineEdit(s["download_root"])
        browse = _btn("选择…", self.browse)
        self.workers = QSpinBox()
        self.workers.setRange(1, 8)
        self.workers.setValue(int(s["workers"]))
        self.h264 = QCheckBox("TikTok 兼容模式：优先下载 H.264 编码（画质可能较低，但任何播放器都能播放）")
        self.h264.setChecked(bool(s["prefer_h264"]))
        self.dedup = QCheckBox("内容完全相同的文件只保存一份（推荐）")
        self.dedup.setChecked(bool(s["dedup_delete"]))
        form = QFormLayout()
        r = QHBoxLayout()
        r.addWidget(self.root, 1)
        r.addWidget(browse)
        r.addWidget(_btn("打开", lambda: fileops.open_folder(self.root.text())))
        form.addRow("下载目录", r)
        form.addRow("", QLabel("文件结构：平台 / 作者 / 视频或图片 / 发布时间_作品ID_序号.扩展名"))
        form.addRow("同时下载数", self.workers)
        form.addRow("", self.h264)
        form.addRow("", self.dedup)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(_btn("保存设置", self.save, primary=True))
        row.addWidget(_btn("打开软件数据目录", lambda: fileops.open_folder(win.engine.data_dir)))
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        lay.addWidget(QLabel(f"{APP_NAME} V{APP_VERSION}　仅可下载你拥有权利、获得授权或平台允许保存的内容。"))

    def browse(self):
        d = QFileDialog.getExistingDirectory(self, "选择下载目录", self.root.text())
        if d:
            self.root.setText(d)

    def save(self):
        root = self.root.text().strip()
        try:
            Path(root).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "无法使用该目录", str(e))
            return
        self.win.engine.update_settings(download_root=root, workers=self.workers.value(),
                                        prefer_h264=self.h264.isChecked(),
                                        dedup_delete=self.dedup.isChecked())
        self.win.log("info", "设置已保存（同时下载数在下次开始下载时生效）")
        QMessageBox.information(self, "设置", "设置已保存")


# ====================================================================== 主窗口
class MainWindow(QMainWindow):
    PAGES = [("collect", "采集"), ("downloads", "下载管理"), ("history", "历史记录"),
             ("login", "登录管理"), ("settings", "软件设置")]

    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.setWindowTitle(f"{APP_NAME}  V{APP_VERSION}")
        self.resize(1360, 860)
        self.thumbs = ThumbLoader(engine.data_dir / "thumbs", parent=self)
        self.bridge = EngineBridge(engine)

        self.logbox = QPlainTextEdit(readOnly=True)
        self.logbox.setMaximumBlockCount(5000)
        dock = QDockWidget("实时运行日志", self)
        dock.setObjectName("logdock")
        dock.setWidget(self.logbox)
        dock.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable)
        self.addDockWidget(Qt.BottomDockWidgetArea, dock)
        self.resizeDocks([dock], [150], Qt.Vertical)

        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(130)
        self.stack = QStackedWidget()
        self.collect = CollectPage(self)
        self.downloads = DownloadsPage(self)
        self.history = HistoryPage(self)
        self.login = LoginPage(self)
        self.settings = SettingsPage(self)
        self.pages = {"collect": self.collect, "downloads": self.downloads, "history": self.history,
                      "login": self.login, "settings": self.settings}
        for key, label in self.PAGES:
            self.nav.addItem(label)
            self.stack.addWidget(self.pages[key])
        self.nav.currentRowChanged.connect(self._nav_changed)
        central = QWidget()
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.nav)
        h.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.nav.setCurrentRow(0)

        self.bridge.event.connect(self.on_event)
        self.timer = QTimer(self, interval=700)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

        rec = engine.recovered
        if any(rec.values()):
            self.log("warning", f"检测到上次异常退出：{rec['tasks']} 个采集任务已标记为“已中断（可继续）”，"
                                f"{rec['posts']} 条下载已放回队列。可在“历史记录”中继续。")
        self.log("info", f"{APP_NAME} V{APP_VERSION} 已启动；数据目录：{engine.data_dir}")

    # ---------------------------------------------------------------- nav
    def go(self, key):
        self.nav.setCurrentRow([k for k, _ in self.PAGES].index(key))

    def _nav_changed(self, i):
        self.stack.setCurrentIndex(i)
        key = self.PAGES[i][0]
        if key == "history":
            self.history.model.reload(self.history.search.text())
        elif key == "downloads":
            self.downloads.refresh(force=True)
        elif key == "login":
            self.login.refresh()

    # ---------------------------------------------------------------- events
    def log(self, level, msg):
        color = {"error": "#c0392b", "warning": "#b9770e"}.get(level, "#2c3e50")
        self.logbox.appendHtml(f"<span style='color:#7f8c8d'>{time.strftime('%H:%M:%S')}</span> "
                               f"<span style='color:{color}'>{msg.replace('<', '&lt;')}</span>")

    def on_event(self, name, d):
        if name == "log":
            self.log(d.get("level", "info"), f"[任务#{d.get('task_id')}] {d.get('message')}")
        elif name in ("task", "task_done"):
            self.collect.refresh_tasks()
        elif name == "post_dl":
            self.collect.model.refresh_post(d["platform"], d["post_id"])
            if d["status"] == "failed":
                self.log("error", f"下载失败 {d['platform']}/{d['post_id']}：{d.get('error')}")

    def tick(self):
        self.collect.model.load_new()
        if self.stack.currentWidget() is self.downloads:
            self.downloads.refresh()
        self.collect.update_buttons()

    def reveal_post(self, platform, post_id):
        files = [m["file_path"] for m in self.engine.db.media_of(platform, post_id)
                 if m["status"] == "done" and m["file_path"] and Path(m["file_path"]).is_file()]
        if not files:
            QMessageBox.information(self, "定位文件", "该作品还没有已下载的文件，或文件已被移动/删除")
            return
        fileops.reveal_file(files[0])

    def closeEvent(self, e):
        busy = self.engine.active_tasks() or self.engine.downloader.running
        if busy and QMessageBox.question(
                self, "确认退出", "还有采集或下载正在进行。退出后进度会保存，下次启动可继续。确定退出吗？"
        ) != QMessageBox.Yes:
            e.ignore()
            return
        self.timer.stop()
        self.engine.shutdown()
        e.accept()
