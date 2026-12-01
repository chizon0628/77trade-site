"""Self-test of an installed / packaged build (run on real Windows by CI).

    XTTDownloader.exe --selftest result.json

Checks the things that can only be verified on Windows with the packaged
files: bundled ffmpeg, DPAPI encryption, Qt GUI start-up, WebEngine login page,
real downloads from X and TikTok, and decoding of TikTok H.265 video in the
built-in player.  Writes JSON (+ screenshots next to it).  Never fakes a pass.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path


def run(out_path: str, variant: str = "A") -> int:
    out = Path(out_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    res = {"platform": platform.platform(), "python": sys.version, "frozen": bool(getattr(sys, "frozen", False)),
           "checks": {}}
    work = Path(tempfile.mkdtemp(prefix="xttdl_selftest_"))

    def check(name, fn):
        t0 = time.time()
        try:
            info = fn()
            res["checks"][name] = {"ok": True, "info": info, "secs": round(time.time() - t0, 1)}
        except Exception as e:  # noqa: BLE001
            res["checks"][name] = {"ok": False, "error": f"{type(e).__name__}: {e}",
                                   "trace": traceback.format_exc()[-1500:], "secs": round(time.time() - t0, 1)}
        print(name, "OK" if res["checks"][name]["ok"] else "FAIL", flush=True)

    from xttdl import APP_VERSION, verify
    res["version"] = APP_VERSION

    def ffmpeg():
        info = {}
        for b in ("ffmpeg", "ffprobe"):
            p = verify.ffmpeg_bin(b)
            assert p, f"{b} not found"
            if getattr(sys, "frozen", False):
                app_dir = Path(sys.executable).resolve().parent
                assert app_dir in Path(p).resolve().parents, f"{b} is not the bundled copy: {p}"
            v = subprocess.run([p, "-version"], capture_output=True, text=True,
                               creationflags=0x08000000 if os.name == "nt" else 0).stdout.splitlines()[0]
            info[b] = {"path": p, "version": v}
        return info
    check("bundled_ffmpeg", ffmpeg)

    def dpapi():
        from xttdl.credentials import CookieStore
        from xttdl.models import Platform
        cs = CookieStore(work / "cred")
        cs.save(Platform.X, [{"name": "auth_token", "value": "SELFTEST_SECRET_123", "domain": ".x.com",
                              "path": "/", "expires": None, "secure": True}], "selftest")
        raw = (work / "cred" / "x.cookies").read_bytes()
        assert cs.encrypted, "not encrypted on this platform"
        assert b"SELFTEST_SECRET_123" not in raw, "secret visible in file"
        assert cs.as_dict(Platform.X) == {"auth_token": "SELFTEST_SECRET_123"}, "round trip failed"
        return {"encrypted": True, "file_bytes": len(raw)}
    check("dpapi_cookie_encryption", dpapi)

    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    from .app import QSS
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)

    def pump(ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def wait(cond, timeout):
        end = time.time() + timeout
        while time.time() < end and not cond():
            pump(100)
        return cond()

    from xttdl.engine import Engine
    eng = Engine(work / "data", {"download_root": str(work / "dl")})
    state = {}

    def gui():
        from .main_window import MainWindow
        win = MainWindow(eng)
        win.resize(1366, 820)
        win.show()
        pump(800)
        win.grab().save(str(out.with_name("selftest_main_window.png")))
        state["win"] = win
        return {"window": win.windowTitle(), "font": app.font().family()}
    check("gui_start", gui)

    def downloads():
        from xttdl.models import Mode
        # two sample sets, so two self-tests in a row do not re-fetch the same posts
        urls = ({"A": ["https://x.com/SpaceX/status/2053173499984818195",          # 3 images
                       "https://x.com/historyinmemes/status/1790637656616943991",  # video
                       "https://www.tiktok.com/@tiktok/photo/7704774145829063967",  # 7 images
                       "https://www.tiktok.com/@hankgreen1/video/7047596209028074758"],  # HEVC video
                 "B": ["https://x.com/SpaceX/status/1928826217853235394",          # 4 images
                       "https://x.com/SpaceX/status/1732824684683784516",          # 1080p video
                       "https://www.tiktok.com/@tiktok/photo/7666214645006421278",  # 12 images
                       "https://www.tiktok.com/@nasa/video/7710449624397450509"]}  # HEVC video
                [variant])
        res["sample_set"] = variant
        r = eng.add_links("\n".join(urls), Mode.ALL)
        ids = [x["task_id"] for x in r if "task_id" in x]
        for t in ids:
            eng.wait_task(t, 300)
            eng.download_task(t)
        eng.downloader.wait_idle(900)
        info, bad = {}, []
        for t in ids:
            tk = eng.db.task(t)
            for p in eng.db.task_posts(t):
                files = [m for m in eng.db.media_of(p["platform"], p["post_id"]) if m["status"] == "done"]
                for m in files:
                    verify.check_file(m["file_path"], m["type"])
                info[tk["target_url"]] = {"task": tk["status"], "dl": p["dl_status"], "files": len(files),
                                          "error": p["dl_error"] or tk["error"]}
                if p["dl_status"] != "done":
                    bad.append(tk["target_url"])
            if not eng.db.task_posts(t):
                info[tk["target_url"]] = {"task": tk["status"], "error": tk["error"]}
                bad.append(tk["target_url"])
        state["dl"] = info
        assert not bad, "failed: " + " | ".join(f"{u} → {info[u].get('error')}" for u in bad)
        return info
    check("real_downloads", downloads)

    def player():
        from PySide6.QtCore import QUrl
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
        row = eng.db.q1("SELECT file_path FROM media WHERE platform='tiktok' AND type='video' AND status='done'")
        assert row, "no downloaded TikTok video to play"
        codec = verify.check_video(row["file_path"], full_decode=False)["codec"]
        pl = QMediaPlayer()
        ao = QAudioOutput()
        ao.setVolume(0)
        pl.setAudioOutput(ao)
        sink = QVideoSink()
        frames = []
        sink.videoFrameChanged.connect(lambda f: frames.append((f.isValid(), f.width(), f.height())))
        pl.setVideoSink(sink)
        pl.setSource(QUrl.fromLocalFile(row["file_path"]))
        pl.play()
        wait(lambda: len(frames) > 30 or pl.error() != QMediaPlayer.NoError, 30)
        pl.stop()
        valid = [f for f in frames if f[0]]
        assert pl.error() == QMediaPlayer.NoError, pl.errorString()
        assert len(valid) > 10, f"only {len(valid)} decoded frames"
        return {"codec": codec, "decoded_frames": len(valid), "size": valid[0][1:]}
    check("player_decodes_tiktok_video", player)

    def detail_window():
        from .detail_dialog import DetailDialog
        row = eng.db.q1("SELECT platform, post_id FROM posts WHERE platform='tiktok' AND kind='image'")
        dlg = DetailDialog(eng, state["win"].thumbs, row["platform"], row["post_id"], state["win"])
        dlg.resize(1000, 700)
        dlg.show()
        wait(lambda: dlg.list.count() > 0, 30)
        dlg.list.setCurrentRow(0)
        pump(1500)
        dlg.grab().save(str(out.with_name("selftest_detail.png")))
        shown = dlg.viewer.currentWidget() is dlg.image and dlg.image.pix is not None and not dlg.image.pix.isNull()
        dlg.done(0)
        assert shown, "image viewer did not show the downloaded image"
        return {"items": dlg.list.count()}
    check("detail_image_viewer", detail_window)

    def webengine():
        from xttdl.models import Platform
        from .login_window import LoginWindow
        dlg = LoginWindow(Platform.TIKTOK, work / "webprofile", eng.cookies)
        loaded = []
        dlg.view.loadFinished.connect(loaded.append)
        dlg.show()
        wait(lambda: loaded, 60)
        pump(2000)
        dlg.grab().save(str(out.with_name("selftest_login_window.png")))
        ok = bool(loaded and loaded[-1])
        n = len(dlg.cookies)
        dlg.reject()
        assert ok, f"login page did not load: {loaded}"
        return {"page_loaded": ok, "site_cookies_seen": n, "logged_in": False}
    check("webengine_login_page", webengine)

    eng.shutdown()
    res["passed"] = all(c["ok"] for c in res["checks"].values())
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), "utf-8")
    return 0 if res["passed"] else 1
