"""Phase 3: drive the REAL GUI (offscreen) against REAL X / TikTok.

Every check goes through the widgets the user would click (buttons are found
by their visible Chinese text and clicked), then the result is verified in
the database AND on disk.  Writes phase3/logs/gui_<run>.json and screenshots.

Usage: QT_QPA_PLATFORM=offscreen python phase3/gui_live_test.py <run>
"""
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from PySide6.QtCore import QEventLoop, Qt, QTimer          # noqa: E402
from PySide6.QtWidgets import (QApplication, QFileDialog, QMessageBox,   # noqa: E402
                               QPushButton)

from xttdl import verify                                 # noqa: E402
from xttdl.engine import Engine                          # noqa: E402
from xttdl_gui import fileops                            # noqa: E402
from xttdl_gui.app import QSS                            # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "x"
SCRATCH = Path(os.environ.get("XTT_SCRATCH", tempfile.gettempdir())) / "xtt_phase3" / RUN
SHOTS = HERE / "screenshots" / RUN
results = []
msgs = []           # every message box the GUI showed
opened = []         # every open-folder / reveal / url call


# ---- non-blocking stand-ins for modal dialogs & OS integration ---------------
def _mb(kind, ret):
    def f(parent, title, text, *a, **k):
        msgs.append((kind, title, text))
        return ret
    return f


QMessageBox.information = staticmethod(_mb("info", QMessageBox.Ok))
QMessageBox.warning = staticmethod(_mb("warn", QMessageBox.Ok))
QMessageBox.question = staticmethod(_mb("question", QMessageBox.Yes))
fileops.reveal_file = lambda p: opened.append(("reveal", str(p))) or True
fileops.open_folder = lambda p: opened.append(("folder", str(p))) or True
fileops.open_url = lambda u: opened.append(("url", u)) or True
fileops.open_with_system = lambda p: opened.append(("system", str(p))) or True


def pump(ms=50):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait(cond, timeout=600, step=100):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        pump(step)
    return False


def button(widget, text) -> QPushButton:
    for b in widget.findChildren(QPushButton):
        if b.text() == text and b.isVisible():
            return b
    raise LookupError(f"button '{text}' not found")


def click(widget, text):
    b = button(widget, text)
    if not b.isEnabled():
        raise AssertionError(f"button '{text}' is disabled")
    b.click()
    pump(50)


def shot(w, name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    w.grab().save(str(SHOTS / f"{name}.png"))


def case(name):
    def deco(fn):
        t0 = time.time()
        try:
            probs, info = fn()
        except Exception as e:  # noqa: BLE001
            probs, info = [f"exception: {e!r}"], {"trace": traceback.format_exc()[-2500:]}
        r = {"case": name, "run": RUN, "passed": not probs, "problems": probs,
             "secs": round(time.time() - t0, 1), "info": info}
        results.append(r)
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {name} ({r['secs']}s) {'; '.join(probs)[:400]}",
              flush=True)
        return fn
    return deco


# ============================================================================ setup
shutil.rmtree(SCRATCH, ignore_errors=True)
app = QApplication.instance() or QApplication([])
app.setStyle("Fusion")
app.setStyleSheet(QSS)
from xttdl_gui.main_window import MainWindow            # noqa: E402

engine = Engine(SCRATCH / "data", {"download_root": str(SCRATCH / "dl"), "workers": 3})
win = MainWindow(engine)
win.resize(1400, 900)
win.show()
pump(200)
C = win.collect


@case("recognition_area")
def _():
    C.links.setPlainText("https://x.com/SpaceX/status/2053173499984818195\n"
                         "https://www.tiktok.com/@nasa\nhttps://vt.tiktok.com/ZSh5waekc/\n"
                         "https://youtube.com/watch?v=1")
    pump(500)
    t = C.recog.text()
    probs = []
    for part in ("X 作品 1 个", "TikTok 主页 1 个", "短链接", "无法识别 1 个"):
        if part not in t:
            probs.append(f"'{part}' missing in: {t}")
    return probs, {"label": t}


@case("collect_mixed_batch_and_preview")
def _():
    C.links.setPlainText("https://x.com/SpaceX/status/2053173499984818195\n"
                         "https://www.tiktok.com/@tiktok\n"
                         "https://www.tiktok.com/@tiktok/photo/7666214645006421278\n"
                         "https://x.com/historyinmemes/status/1790637656616943991")
    C.count.setCurrentIndex(0)           # 最新 30 条
    C.mode_group.button(0).setChecked(True)
    pump(100)
    click(C, "开始采集")
    ok = wait(lambda: len(C.batch) == 4 and all(
        engine.db.task(t)["status"] not in ("pending", "running") for t in C.batch), 600)
    probs = [] if ok else ["tasks did not finish"]
    wait(lambda: len(C.model.rows) >= 33, 30)
    st = {t: engine.db.task(t)["status"] for t in C.batch}
    if list(st.values()) != ["complete"] * 4:
        probs.append(f"task statuses {st}")
    if len(C.model.rows) != 33:
        probs.append(f"preview rows {len(C.model.rows)} != 33 (1+30+1+1)")
    # covers: scroll through so every row is painted, then wait for thumbnails
    # scroll row by row like a user would, so every row is painted once
    for i in range(len(C.model.rows)):
        C.view.scrollTo(C.model.index(i, 1))
        pump(40)
    # every post with a network cover must show it (X videos have none until downloaded)
    need = [d for d in C.model.rows if d.get("cover_url")]
    wait(lambda: all(f"{d['platform']}:{d['post_id']}" in win.thumbs.mem for d in need), 120)
    covers = sum(1 for d in need if f"{d['platform']}:{d['post_id']}" in win.thumbs.mem)
    if covers != len(need):
        probs.append(f"only {covers}/{len(need)} covers loaded; failed={dict(list(win.thumbs.failed.items())[:3])}")
    # columns the spec asks for
    row = [C.model.data(C.model.index(0, c)) for c in range(len(C.model.COLS))]
    C.view.scrollToTop()
    pump(300)
    shot(win, "01_collect_preview")
    return probs, {"statuses": st, "rows": len(C.model.rows), "covers": covers, "first_row": row}


@case("select_and_download_checked")
def _():
    click(C, "取消全选")
    if C.model.checked:
        return ["取消全选 did not clear"], {}
    # tick X 4-image post, TikTok carousel, X video, and 2 TikTok profile posts
    want = []
    for i, d in enumerate(C.model.rows):
        if d["post_id"] in ("2053173499984818195", "7666214645006421278", "1790637589910654976",
                            "1790637656616943991") or (d["platform"] == "tiktok" and d["seq"] in (1, 2)
                                                       and d["task_id"] == C.batch[1]):
            want.append(i)
    for i in want:
        C.model.setData(C.model.index(i, 0), Qt.Checked.value, Qt.CheckStateRole)
    pump(50)
    label = C.sel_label.text()
    click(C, "下载选中作品")
    keys = C.model.checked_keys()
    ok = wait(lambda: all(engine.db.post(p, i)["dl_status"] in ("done", "failed", "skipped")
                          for p, i in keys), 900)
    probs = [] if ok else ["downloads did not finish"]
    st = {i: engine.db.post(p, i)["dl_status"] for p, i in keys}
    if any(v != "done" for v in st.values()):
        probs.append(f"statuses {st}")
    others = [d for d in C.model.rows if (d["platform"], d["post_id"]) not in keys
              and engine.db.post(d["platform"], d["post_id"])["dl_status"] != "none"]
    if others:
        probs.append(f"{len(others)} unchecked posts were downloaded")
    # files verified on disk
    nfiles = 0
    for p, i in keys:
        for m in engine.db.media_of(p, i):
            if m["selected"] and m["status"] == "done":
                verify.check_file(m["file_path"], m["type"])
                nfiles += 1
    pump(800)
    # the X video had no cover: after download a frame of the video becomes its cover
    vi = C.model.index_of[("x", "1790637656616943991")]
    C.view.scrollTo(C.model.index(vi, 1))
    wait(lambda: "x:1790637656616943991" in win.thumbs.mem, 30)
    if "x:1790637656616943991" not in win.thumbs.mem:
        probs.append("downloaded X video got no frame cover")
    status_texts = [C.model.data(C.model.index(i, C.model.C_STATUS)) for i in want]
    if any(s != "已完成" for s in status_texts):
        probs.append(f"preview status column not updated: {status_texts}")
    shot(win, "02_after_download")
    return probs, {"label_before": label, "posts": len(keys), "files_verified": nfiles}


@case("detail_per_image_selection_viewer_player")
def _():
    from xttdl_gui.detail_dialog import DetailDialog
    probs, info = [], {}
    # an image post from the TikTok profile that has not been downloaded yet,
    # or the X 3-image post (already downloaded) → use the 12-image carousel from another account
    C.links.setPlainText("https://www.tiktok.com/@tiktok/photo/7704774145829063967")
    click(C, "开始采集")
    wait(lambda: C.batch and engine.db.task(C.batch[0])["status"] == "complete", 120)
    wait(lambda: len(C.model.rows) == 1, 10)
    d = C.model.rows[0]
    dlg = DetailDialog(engine, win.thumbs, d["platform"], d["post_id"], win)
    dlg.show()
    wait(lambda: dlg.list.count() == 7, 60)
    if dlg.list.count() != 7:
        return [f"carousel items {dlg.list.count()}"], {}
    click(dlg, "取消全选")
    for i in (1, 4):                       # pick image #2 and #5
        dlg.list.item(i).setCheckState(Qt.Checked)
    click(dlg, "下载勾选的媒体")
    ok = wait(lambda: engine.db.post(d["platform"], d["post_id"])["dl_status"] == "done", 300)
    media = engine.db.media_of(d["platform"], d["post_id"])
    done = [m["idx"] for m in media if m["status"] == "done"]
    info["downloaded_idx"] = done
    if done != [2, 5]:
        probs.append(f"expected only #2 and #5 downloaded, got {done}")
    files = sorted(Path(m["file_path"]).name for m in media if m["status"] == "done")
    info["files"] = files
    # image viewer
    dlg.reload()
    pump(200)
    dlg.list.setCurrentRow(1)
    pump(300)
    if dlg.viewer.currentWidget() is not dlg.image or dlg.image.pix is None or dlg.image.pix.isNull():
        probs.append("image viewer did not show the downloaded image")
    click(dlg, "定位文件")
    if not opened or not Path(opened[-1][1]).is_file():
        probs.append(f"定位文件 did not point at an existing file: {opened[-1:]}")
    click(dlg, "打开原始作品")
    if opened[-1] != ("url", engine.db.post(d["platform"], d["post_id"])["post_url"]):
        probs.append("打开原始作品 wrong url")
    shot(dlg, "03_detail_carousel")
    dlg.done(0)
    # video player on the downloaded X video
    vid = engine.db.q1("SELECT * FROM media WHERE type='video' AND status='done' LIMIT 1")
    dlg2 = DetailDialog(engine, win.thumbs, vid["platform"], vid["post_id"], win)
    dlg2.show()
    pump(300)
    dlg2.list.setCurrentRow(0)
    pump(100)
    from PySide6.QtMultimedia import QMediaPlayer
    player = dlg2.videov.player if dlg2.videov else None
    ok = player is not None and wait(lambda: player.duration() > 0 and player.mediaStatus() in (
        QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia, QMediaPlayer.BufferingMedia,
        QMediaPlayer.EndOfMedia), 20)
    if ok:
        wait(lambda: player.position() > 500, 10)
    info["video"] = {"duration_ms": player.duration() if player else None,
                     "position_ms": player.position() if player else None,
                     "status": str(player.mediaStatus()) if player else None,
                     "error": player.errorString() if player else None}
    if not ok or player.position() <= 0:
        probs.append(f"video did not load/play: {info['video']}")
    shot(dlg2, "04_detail_video")
    dlg2.done(0)
    return probs, info


@case("collect_pause_resume_stop_buttons")
def _():
    C.links.setPlainText("https://www.tiktok.com/@hankgreen1")
    C.count.setCurrentIndex(4)          # 不限数量
    pump(50)
    click(C, "开始采集")
    tid = C.batch[0]
    wait(lambda: engine.db.task(tid)["collected"] >= 40, 300)
    pump(800)                           # let the 700 ms UI timer enable the buttons
    click(C, "暂停采集")
    ok1 = wait(lambda: engine.db.task(tid)["status"] == "paused", 120)
    n_paused = engine.db.task(tid)["collected"]
    pump(800)
    resume_enabled = button(C, "继续采集").isEnabled()
    click(C, "继续采集")
    ok2 = wait(lambda: engine.db.task(tid)["collected"] >= n_paused + 30, 300)
    pump(800)
    click(C, "停止采集")
    ok3 = wait(lambda: engine.db.task(tid)["status"] == "partial", 120)
    n_stop = engine.db.task(tid)["collected"]
    ids = [r["post_id"] for r in engine.db.task_posts(tid)]
    probs = []
    if not ok1:
        probs.append("pause did not pause")
    if not resume_enabled:
        probs.append("继续采集 not enabled after pause")
    if not ok2:
        probs.append("resume did not continue")
    if not ok3:
        probs.append(f"stop did not give partial: {engine.db.task(tid)['status']}")
    if len(ids) != len(set(ids)):
        probs.append("duplicates")
    wait(lambda: len(C.model.rows) == n_stop, 10)
    if len(C.model.rows) != n_stop:
        probs.append(f"preview rows {len(C.model.rows)} != collected {n_stop}")
    shot(win, "05_partial_task")
    return probs, {"paused_at": n_paused, "stopped_at": n_stop}


@case("history_continue_and_view")
def _():
    win.go("history")
    pump(200)
    H = win.history
    tid = C.batch[0]
    row = next(i for i, d in enumerate(H.model.rows) if d["id"] == tid)
    H.view.selectRow(row)
    status_text = H.model.data(H.model.index(row, 6))
    shot(win, "06_history")
    click(H, "继续采集")
    probs = []
    if status_text != "部分采集":
        probs.append(f"history shows '{status_text}'")
    if win.stack.currentWidget() is not C:
        probs.append("did not switch to 采集 page")
    ok = wait(lambda: engine.db.task(tid)["status"] == "complete", 1200)
    if not ok:
        probs.append(f"continue did not complete: {engine.db.task(tid)['status']} {engine.db.task(tid)['error']}")
    ids = [r["post_id"] for r in engine.db.task_posts(tid)]
    if len(ids) != len(set(ids)):
        probs.append("duplicates after continue")
    return probs, {"final_collected": len(ids), "status_text_before": status_text}


@case("large_list_responsiveness")
def _():
    """The hankgreen1 task has ~3000 posts: load it into the preview and
    measure how long the GUI event loop is blocked."""
    tid = C.batch[0]
    gaps = []
    last = [time.perf_counter()]

    def beat():
        now = time.perf_counter()
        gaps.append(now - last[0])
        last[0] = now
    hb = QTimer(interval=20)
    hb.timeout.connect(beat)
    hb.start()
    t0 = time.perf_counter()
    win.history.view.selectRow(next(i for i, d in enumerate(win.history.model.rows) if d["id"] == tid))
    win.go("history")
    pump(100)
    click(win.history, "查看作品")
    pump(300)
    load = time.perf_counter() - t0
    for i in range(0, len(C.model.rows), 60):
        C.view.scrollTo(C.model.index(i, 0))
        pump(10)
    pump(500)
    hb.stop()
    worst = max(gaps) if gaps else 0
    probs = []
    if len(C.model.rows) < 1000:
        probs.append(f"only {len(C.model.rows)} rows")
    if worst > 0.5:
        probs.append(f"UI blocked for {worst:.2f}s")
    return probs, {"rows": len(C.model.rows), "load_s": round(load, 2), "worst_block_s": round(worst, 3)}


@case("downloads_page_controls")
def _():
    win.go("downloads")
    D = win.downloads
    pump(300)
    # queue 4 posts from the big task, pause, check, resume
    pids = [d["post_id"] for d in C.model.rows[:4]]
    from xttdl.models import Mode, Platform
    engine.download_posts(Platform.TIKTOK, pids, Mode.ALL)
    pump(300)
    click(D, "暂停下载")
    pump(1500)
    paused_state = D.state.text()
    click(D, "开始 / 继续下载")
    ok = wait(lambda: all(engine.db.post("tiktok", p)["dl_status"] == "done" for p in pids), 900)
    D.refresh(force=True)
    pump(200)
    probs = [] if ok else ["queued downloads did not finish"]
    if "已暂停" not in paused_state:
        probs.append(f"state after pause: {paused_state}")
    if D.table.topLevelItemCount() == 0:
        probs.append("download list empty")
    stats = D.stats.text()
    # delete one file, then 检查文件是否存在 must detect it
    m = engine.db.q1("SELECT * FROM media WHERE status='done' AND type='image' LIMIT 1")
    Path(m["file_path"]).unlink()
    msgs.clear()
    click(D, "检查文件是否存在")
    if not msgs or "1 个已被移动或删除" not in msgs[-1][2]:
        probs.append(f"audit message: {msgs[-1:]}")
    click(D, "打开下载目录")
    if opened[-1] != ("folder", engine.settings["download_root"]):
        probs.append("打开下载目录 wrong path")
    shot(win, "07_downloads")
    return probs, {"paused_state": paused_state, "stats": stats}


@case("login_page_cookies_import_and_logout")
def _():
    win.go("login")
    L = win.login
    f = SCRATCH / "cookies.txt"
    f.write_text("# Netscape HTTP Cookie File\n"
                 ".tiktok.com\tTRUE\t/\tTRUE\t4102444800\tsessionid\tTESTVALUE\n")
    QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(f), ""))
    click(L, "导入 cookies.txt")
    probs = []
    txt = L.boxes[__import__("xttdl.models", fromlist=["Platform"]).Platform.TIKTOK].text()
    if "已登录" not in txt:
        probs.append(f"tiktok status after import: {txt}")
    if "TikTok：已登录" not in C.login_tt.text():
        probs.append(f"collect page login badge: {C.login_tt.text()}")
    shot(win, "08_login")
    # log out (2nd button row = TikTok)
    btns = [b for b in L.findChildren(QPushButton) if b.text().startswith("退出登录")]
    btns[1].click()
    pump(100)
    txt2 = L.boxes[__import__("xttdl.models", fromlist=["Platform"]).Platform.TIKTOK].text()
    if "未登录" not in txt2:
        probs.append(f"after logout: {txt2}")
    return probs, {"after_import": txt, "after_logout": txt2}


@case("login_window_opens_and_captures_cookies")
def _():
    from xttdl.models import Platform
    from xttdl_gui.login_window import LoginWindow
    dlg = LoginWindow(Platform.TIKTOK, engine.data_dir / "webprofile", engine.cookies, win)
    loaded = []
    dlg.view.loadFinished.connect(lambda ok: loaded.append(ok))
    dlg.show()
    wait(lambda: loaded, 60)
    wait(lambda: len(dlg.cookies) > 0, 20)
    title = dlg.view.title()
    shot(dlg, "09_login_window")
    probs = []
    if not loaded or not loaded[-1]:
        probs.append(f"login page did not load: {loaded}")
    if not dlg.cookies:
        probs.append("no tiktok.com cookies captured from the page")
    if dlg.logged_in():
        probs.append("reported logged-in without a login")
    state = dlg.state.text()
    dlg.reject()
    return probs, {"title": title, "cookies_seen": sorted({c['name'] for c in dlg.cookies.values()})[:10],
                   "state": state}


@case("settings_save")
def _():
    win.go("settings")
    S = win.settings
    new_root = str(SCRATCH / "dl2")
    S.root.setText(new_root)
    S.workers.setValue(2)
    S.h264.setChecked(True)
    click(S, "保存设置")
    saved = json.loads((engine.data_dir / "settings.json").read_text("utf-8"))
    probs = []
    if saved["download_root"] != new_root or saved["workers"] != 2 or not saved["prefer_h264"]:
        probs.append(f"settings.json {saved}")
    if engine.downloader.s.root != new_root or not engine.downloader.s.prefer_h264:
        probs.append("downloader did not pick up settings")
    shot(win, "10_settings")
    # put back
    S.root.setText(str(SCRATCH / "dl"))
    S.h264.setChecked(False)
    S.workers.setValue(3)
    click(S, "保存设置")
    return probs, {"saved": saved}


@case("context_menu_and_log")
def _():
    win.go("collect")
    pump(100)
    probs = []
    log = win.logbox.toPlainText()
    for must in ("已创建", "开始采集", "完整采集"):
        if must not in log:
            probs.append(f"log lacks '{must}'")
    # 定位已下载文件 via main window helper on a downloaded post
    r = engine.db.q1("SELECT platform, post_id FROM posts WHERE dl_status='done' LIMIT 1")
    opened.clear()
    win.reveal_post(r["platform"], r["post_id"])
    if not opened or not Path(opened[-1][1]).is_file():
        probs.append("reveal_post did not reveal an existing file")
    return probs, {"log_lines": len(log.splitlines())}


# ============================================================================ end
(HERE / "logs").mkdir(exist_ok=True)
(HERE / "logs" / f"gui_{RUN}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str))
engine.shutdown()
print("message boxes shown:", len(msgs))
os._exit(0 if all(r["passed"] for r in results) else 1)
