"""Phase 2 live tests: the real core (xttdl.Engine) against real X / TikTok.

Usage: python phase2/live_tests.py <run_label> [case ...]
Writes phase2/logs/live_<run_label>.json.  Each case passes only if the
database state AND the files on disk (independently re-verified here) agree.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from xttdl import verify                       # noqa: E402
from xttdl.engine import Engine                # noqa: E402
from xttdl.models import Mode, Platform        # noqa: E402

SCRATCH = Path(os.environ.get("XTT_SCRATCH", tempfile.gettempdir())) / "xtt_phase2"
CASES = {}


def case(fn):
    CASES[fn.__name__] = fn
    return fn


def new_engine(name, **settings):
    d = SCRATCH / RUN / name
    shutil.rmtree(d, ignore_errors=True)
    return Engine(d / "data", {"download_root": str(d / "dl"), **settings}), d


def disk_files(root):
    return sorted(p for p in Path(root).rglob("*") if p.is_file() and ".xttdl_parts" not in p.parts)


def independent_check(eng, task_ids):
    """Re-verify every DONE media file on disk; return problems."""
    probs, n = [], 0
    for tid in task_ids:
        for p in eng.db.task_posts(tid):
            for m in eng.db.media_of(p["platform"], p["post_id"]):
                if not m["selected"]:
                    continue
                if m["status"] != "done":
                    probs.append(f"{p['post_id']}#{m['idx']} status={m['status']} {m['error']}")
                    continue
                fp = Path(m["file_path"])
                if not fp.is_file():
                    probs.append(f"{fp} missing")
                    continue
                if verify.sha256_file(fp) != m["sha256"]:
                    probs.append(f"{fp} sha mismatch")
                try:
                    verify.check_file(fp, m["type"])
                except Exception as e:  # noqa: BLE001
                    probs.append(f"{fp} {e}")
                n += 1
    return probs, n


def grab(eng, urls, mode=Mode.ALL, limit=None, download=True, timeout=1800):
    res = eng.add_links("\n".join(urls), mode, limit)
    ids = [r["task_id"] for r in res if "task_id" in r]
    errs = [r for r in res if "error" in r]
    for tid in ids:
        eng.wait_task(tid, timeout)
    if download:
        for tid in ids:
            eng.download_task(tid)
        eng.downloader.wait_idle(timeout)
    return ids, errs


def summary(eng, ids):
    out = []
    for tid in ids:
        t = eng.db.task(tid)
        out.append({"task": tid, "url": t["target_url"], "status": t["status"],
                    "collected": t["collected"], "error": t["error"]})
    return out


# ---------------------------------------------------------------- cases
@case
def x_single_posts():
    eng, d = new_engine("x_single")
    urls = ["https://x.com/historyinmemes/status/1790637656616943991",   # video
            "https://x.com/TheEllenShow/status/440322224407314432",      # 1 image
            "https://x.com/SpaceX/status/1928826217853235394",           # 4 images
            "https://x.com/NASA/status/1926003477777457278"]             # GIF
    ids, errs = grab(eng, urls)
    probs, n = independent_check(eng, ids)
    fs = disk_files(d / "dl")
    exp = {"视频": 2, "图片": 5}
    got = {"视频": sum(1 for f in fs if f.parent.name == "视频"),
           "图片": sum(1 for f in fs if f.parent.name == "图片")}
    if got != exp:
        probs.append(f"expected {exp}, got {got}")
    probs += [str(e) for e in errs]
    eng.shutdown()
    return probs, {"tasks": summary(eng, ids), "files": [str(f.relative_to(d / 'dl')) for f in fs]}


@case
def tiktok_single_posts():
    eng, d = new_engine("tt_single")
    urls = ["https://www.tiktok.com/@hankgreen1/video/7047596209028074758",
            "https://www.tiktok.com/@tiktok/photo/7666214645006421278"]   # 12 images
    ids, errs = grab(eng, urls)
    probs, n = independent_check(eng, ids)
    fs = disk_files(d / "dl")
    vids = [f for f in fs if f.suffix == ".mp4"]
    if len(vids) != 1 or len(fs) != 13:
        probs.append(f"expected 1 video + 12 images, got {len(vids)} / {len(fs)}")
    for v in vids:
        info = verify.check_video(v)
        if not info["has_audio"]:
            probs.append(f"{v.name} has no audio")
    eng.shutdown()
    return probs, {"tasks": summary(eng, ids), "files": [str(f.relative_to(d / 'dl')) for f in fs]}


@case
def tiktok_profile_30_download():
    eng, d = new_engine("tt_30")
    ids, errs = grab(eng, ["https://www.tiktok.com/@tiktok"], Mode.ALL, limit=30, timeout=3600)
    t = eng.db.task(ids[0])
    probs, n = independent_check(eng, ids)
    if t["status"] != "complete" or t["collected"] != 30:
        probs.append(f"task {t['status']} collected {t['collected']}")
    posts = eng.db.task_posts(ids[0])
    if len({p["post_id"] for p in posts}) != 30:
        probs.append("duplicate posts")
    done = [p for p in posts if p["dl_status"] == "done"]
    if len(done) != 30:
        probs.append(f"downloaded posts {len(done)}/30: " +
                     "; ".join(f"{p['post_id']}:{p['dl_status']}:{p['dl_error']}" for p in posts if p["dl_status"] != "done"))
    kinds = {}
    for p in posts:
        kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
    eng.shutdown()
    return probs, {"tasks": summary(eng, ids), "media_files_verified": n, "kinds": kinds,
                   "bytes": sum(f.stat().st_size for f in disk_files(d / "dl"))}


@case
def tiktok_profile_image_only_and_video_only():
    eng, d = new_engine("tt_modes")
    ids_i, _ = grab(eng, ["https://www.tiktok.com/@tiktok"], Mode.IMAGE, limit=3, timeout=3600)
    ids_v, _ = grab(eng, ["https://www.tiktok.com/@tiktok"], Mode.VIDEO, limit=3, timeout=3600)
    probs, n = independent_check(eng, ids_i + ids_v)
    fs = disk_files(d / "dl")
    for p in eng.db.task_posts(ids_i[0]):
        if p["kind"] != "image":
            probs.append(f"image-only task got {p['kind']} {p['post_id']}")
    for p in eng.db.task_posts(ids_v[0]):
        if p["kind"] != "video":
            probs.append(f"video-only task got {p['kind']} {p['post_id']}")
    if any(f.suffix == ".mp4" and "图片" in f.parts for f in fs):
        probs.append("mp4 in 图片 folder")
    for tid in ids_i + ids_v:
        if eng.db.task(tid)["collected"] != 3:
            probs.append(f"task {tid} collected {eng.db.task(tid)['collected']}")
    eng.shutdown()
    return probs, {"tasks": summary(eng, ids_i + ids_v), "files": len(fs)}


@case
def tiktok_unlimited_then_stop_resume():
    """Unlimited listing of @tiktok, stopped after ~300 posts, resumed to the end.
    Compared with an uninterrupted full listing done right after."""
    eng, d = new_engine("tt_unlimited")
    tid = eng.add_links("https://www.tiktok.com/@tiktok", Mode.ALL, None, start=False)[0]["task_id"]
    eng.start_task(tid)
    while eng.db.task(tid)["collected"] < 300 and eng.db.task(tid)["status"] in ("pending", "running"):
        time.sleep(0.2)
    eng.stop_task(tid)
    st1 = eng.wait_task(tid)
    at_stop = eng.db.task(tid)["collected"]
    eng.start_task(tid)
    st2 = eng.wait_task(tid, timeout=3600)
    ids_resumed = [p["post_id"] for p in eng.db.task_posts(tid)]
    # independent uninterrupted listing for comparison
    t2 = eng.add_links("https://www.tiktok.com/@tiktok", Mode.ALL, None)[0]["task_id"]
    eng.wait_task(t2, timeout=3600)
    ids_full = [p["post_id"] for p in eng.db.task_posts(t2)]
    probs = []
    if st1 != "partial":
        probs.append(f"after stop status={st1}")
    if st2 != "complete":
        probs.append(f"after resume status={st2} err={eng.db.task(tid)['error']}")
    if len(set(ids_resumed)) != len(ids_resumed):
        probs.append("duplicates in resumed task")
    missing = set(ids_full) - set(ids_resumed)
    extra = set(ids_resumed) - set(ids_full)
    if missing:
        probs.append(f"{len(missing)} posts in full listing missing from stop/resume listing")
    eng.shutdown()
    return probs, {"stopped_at": at_stop, "resumed_total": len(ids_resumed),
                   "full_total": len(ids_full), "extra_in_resumed": len(extra),
                   "full_status": eng.db.task(t2)["status"], "pages": eng.db.task(tid)["pages"]}


@case
def mixed_platform_task():
    eng, d = new_engine("mixed")
    urls = ["https://x.com/SpaceX/status/2053173499984818195",
            "https://www.tiktok.com/@nasa",
            "https://x.com/SpaceX/status/1737864804956844168",
            "https://www.tiktok.com/@tiktok/photo/7704774145829063967"]
    ids, errs = grab(eng, urls, Mode.ALL, limit=5, timeout=3600)
    probs, n = independent_check(eng, ids)
    fs = disk_files(d / "dl")
    plats = {f.relative_to(d / "dl").parts[0] for f in fs}
    if plats != {"X", "TikTok"}:
        probs.append(f"platform folders {plats}")
    for s in summary(eng, ids):
        if s["status"] != "complete":
            probs.append(f"{s}")
    eng.shutdown()
    return probs, {"tasks": summary(eng, ids), "files": len(fs), "verified": n}


@case
def download_pause_resume_live():
    eng, d = new_engine("pause_dl", workers=1)
    ids, _ = grab(eng, ["https://x.com/SpaceX/status/1732824684683784516"], download=False)  # 21 MB video
    eng.download_task(ids[0])
    parts = d / "dl" / ".xttdl_parts"
    t0 = time.time()
    while time.time() - t0 < 60:
        ps = list(parts.glob("*.part")) if parts.exists() else []
        if ps and ps[0].stat().st_size > 2_000_000:
            break
        time.sleep(0.01)
    eng.downloader.pause()
    eng.downloader.join(10)
    ps = list(parts.glob("*.part"))
    have = ps[0].stat().st_size if ps else 0
    probs = []
    if not ps or have <= 0:
        probs.append("no partial file after pause (file may have finished too fast)")
    eng.downloader.resume()
    eng.downloader.wait_idle(600)
    p2, n = independent_check(eng, ids)
    probs += p2
    eng.shutdown()
    return probs, {"partial_bytes_at_pause": have, "verified": n}


@case
def network_outage_and_recovery():
    """Collect with the network cut (dead proxy) → limited retries → PARTIAL/FAILED;
    then with the network back, continue the same task to completion."""
    d = SCRATCH / RUN / "outage"
    shutil.rmtree(d, ignore_errors=True)
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "from xttdl.engine import Engine; from xttdl.models import Mode\n"
        "import xttdl.collector as c; c.RETRY_DELAYS=(1,1)\n"
        "e=Engine(%r, {'download_root': %r}); e.collector.retry_delays=(1,1)\n"
        "r=e.add_links(sys.argv[1], Mode.ALL, 40, start=(sys.argv[2]=='new'))\n"
        "tid=int(sys.argv[3]) if sys.argv[2]!='new' else r[0]['task_id']\n"
        "sys.argv[2]!='new' and e.start_task(tid)\n"
        "print(tid, e.wait_task(tid, 900), e.db.task(tid)['collected'], e.db.task(tid)['error'])\n"
        "e.shutdown()\n") % (str(HERE.parent), str(d / "data"), str(d / "dl"))
    env_down = dict(os.environ, HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")
    a = subprocess.run([sys.executable, "-c", code, "https://www.tiktok.com/@nasa", "new", "0"],
                       env=env_down, capture_output=True, text=True, timeout=900)
    tid, st_down, n_down = a.stdout.split()[:3]
    b = subprocess.run([sys.executable, "-c", code, "https://www.tiktok.com/@nasa", "resume", tid],
                       capture_output=True, text=True, timeout=900)
    _, st_up, n_up = b.stdout.split()[:3]
    probs = []
    if st_down not in ("failed", "partial"):
        probs.append(f"with network down status={st_down}")
    if "网络" not in a.stdout:
        probs.append("no network error reason shown: " + a.stdout[-200:])
    if st_up != "complete" or int(n_up) != 40:
        probs.append(f"after recovery status={st_up} collected={n_up} {b.stdout[-300:]} {b.stderr[-300:]}")
    return probs, {"down": a.stdout.strip()[-300:], "up": b.stdout.strip()[-300:]}


@case
def short_links():
    """Real share short-links: t.co → X post, vt.tiktok.com → TikTok post;
    an expired TikTok short-link must give a clear reason."""
    eng, d = new_engine("short")
    res = eng.add_links("https://t.co/7FnDsSmCb2 https://t.co/PX9ZiJYYro "
                        "https://vt.tiktok.com/ZSh5waekc/ https://vt.tiktok.com/ZSFY1qTcf/", Mode.ALL)
    ids = [r["task_id"] for r in res if "task_id" in r]
    errs = [r for r in res if "error" in r]
    for tid in ids:
        eng.wait_task(tid, 600)
        eng.download_task(tid)
    eng.downloader.wait_idle(900)
    probs, n = independent_check(eng, ids)
    if len(ids) != 3:
        probs.append(f"expected 3 recognised links, got {len(ids)}: {res}")
    if len(errs) != 1 or "失效" not in errs[0]["error"]:
        probs.append(f"expired link not reported clearly: {errs}")
    plats = sorted(eng.db.task(t)["platform"] for t in ids)
    if plats != ["tiktok", "x", "x"]:
        probs.append(f"platforms {plats}")
    eng.shutdown()
    return probs, {"tasks": summary(eng, ids), "errors": errs, "verified_files": n}


class ToggleProxy:
    """Local CONNECT relay in front of the real upstream proxy.  cut() drops
    every open connection and refuses new ones = a real mid-run outage."""

    def __init__(self, upstream: str):
        import socket
        import threading
        from urllib.parse import urlsplit
        u = urlsplit(upstream)
        self.up = (u.hostname, u.port)
        self.alive = True
        self.conns = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        import socket
        import threading
        while True:
            c, _ = self.sock.accept()
            if not self.alive:
                c.close()
                continue
            try:
                u = socket.create_connection(self.up, timeout=30)
            except OSError:
                c.close()
                continue
            self.conns += [c, u]
            for a, b in ((c, u), (u, c)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(a, b):
        try:
            while d := a.recv(65536):
                b.sendall(d)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.close()
                except OSError:
                    pass

    def cut(self):
        self.alive = False
        for s in self.conns:
            try:
                s.close()
            except OSError:
                pass
        self.conns = []

    def restore(self):
        self.alive = True


@case
def network_cut_mid_run():
    """Network drops in the middle of a profile collection and in the middle of
    a download, comes back 25 s later; both must finish with nothing lost."""
    upstream = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not upstream:
        return ["no upstream proxy in this environment; case not applicable"], {}
    tp = ToggleProxy(upstream)
    old = {k: os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy")}
    os.environ["HTTPS_PROXY"] = os.environ["https_proxy"] = f"http://127.0.0.1:{tp.port}"
    probs, info = [], {}
    try:
        eng, d = new_engine("cut", workers=1)
        log = []
        eng.subscribe(lambda e, x: e == "log" and log.append(x["message"]))
        # ---- collection
        tid = eng.add_links("https://www.tiktok.com/@tiktok", Mode.ALL, 200)[0]["task_id"]
        while eng.db.task(tid)["collected"] < 60:
            time.sleep(0.05)
        tp.cut()
        cut_at = eng.db.task(tid)["collected"]
        time.sleep(25)
        during = eng.db.task(tid)["collected"]
        tp.restore()
        st = eng.wait_task(tid, 1800)
        ids = [p["post_id"] for p in eng.db.task_posts(tid)]
        info["collect"] = {"cut_at": cut_at, "during_outage": during, "final": len(ids), "status": st,
                           "retry_logs": [m for m in log if "重试" in m][:5]}
        if st != "complete" or len(ids) != 200 or len(set(ids)) != 200:
            probs.append(f"collection after outage: {info['collect']}")
        if not any("重试" in m for m in log):
            probs.append("no retry was logged during the outage")
        # ---- download of a 21 MB X video
        ids2, _ = grab(eng, ["https://x.com/SpaceX/status/1732824684683784516"], download=False)
        eng.download_task(ids2[0])
        parts = d / "dl" / ".xttdl_parts"
        t0 = time.time()
        while time.time() - t0 < 60:
            ps = list(parts.glob("*.part")) if parts.exists() else []
            if ps and ps[0].stat().st_size > 3_000_000:
                break
            time.sleep(0.01)
        tp.cut()
        have = ps[0].stat().st_size if ps else 0
        time.sleep(8)
        tp.restore()
        eng.downloader.wait_idle(600)
        p2, n = independent_check(eng, ids2)
        info["download"] = {"bytes_before_cut": have, "verified_files": n,
                            "status": eng.db.task_posts(ids2[0])[0]["dl_status"]}
        probs += p2
        if n != 1:
            probs.append(f"download after outage: {info['download']}")
        eng.shutdown()
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return probs, info


def main():
    global RUN
    RUN = sys.argv[1]
    names = sys.argv[2:] or list(CASES)
    results = []
    for name in names:
        t0 = time.time()
        try:
            probs, info = CASES[name]()
        except Exception as e:  # noqa: BLE001
            probs, info = [f"exception: {e!r}"], {"trace": traceback.format_exc()[-2000:]}
        r = {"case": name, "run": RUN, "passed": not probs, "problems": probs,
             "secs": round(time.time() - t0, 1), "info": info}
        results.append(r)
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {name} ({r['secs']}s) {'; '.join(probs)[:500]}",
              flush=True)
    (HERE / "logs").mkdir(exist_ok=True)
    (HERE / "logs" / f"live_{RUN}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
