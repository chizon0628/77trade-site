"""Phase 4: remaining full live tests (real network, real files).

Usage: python phase4/live_tests.py <run> [case ...]   → phase4/logs/live_<run>.json
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "phase2"))

from xttdl import verify                       # noqa: E402
from xttdl.engine import Engine                # noqa: E402
from xttdl.models import Mode, Platform        # noqa: E402

RUN = sys.argv[1]
SCRATCH = Path(os.environ.get("XTT_SCRATCH", tempfile.gettempdir())) / "xtt_phase4" / RUN
CASES = {}


def case(fn):
    CASES[fn.__name__] = fn
    return fn


def new_engine(name, **kw):
    d = SCRATCH / name
    shutil.rmtree(d, ignore_errors=True)
    return Engine(d / "data", {"download_root": str(d / "dl"), **kw}), d


def check_done(eng, tid):
    probs, n = [], 0
    for p in eng.db.task_posts(tid):
        if p["dl_status"] != "done":
            probs.append(f"{p['post_id']} {p['dl_status']} {p['dl_error']}")
            continue
        for m in eng.db.media_of(p["platform"], p["post_id"]):
            if m["selected"] and m["status"] == "done":
                if verify.sha256_file(m["file_path"]) != m["sha256"]:
                    probs.append(f"sha {m['file_path']}")
                verify.check_file(m["file_path"], m["type"])
                n += 1
    return probs, n


@case
def limit_100_collect_and_download():
    eng, d = new_engine("l100")
    tid = eng.add_links("https://www.tiktok.com/@hankgreen1", Mode.ALL, 100)[0]["task_id"]
    st = eng.wait_task(tid, 1800)
    t = eng.db.task(tid)
    ids = [p["post_id"] for p in eng.db.task_posts(tid)]
    probs = []
    if st != "complete" or t["collected"] != 100 or len(set(ids)) != 100:
        probs.append(f"collect: {st} {t['collected']} unique={len(set(ids))}")
    # must be the NEWEST 100: compare with an independent flat listing
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
                           "playlist_items": "1-100"}) as y:
        ref = [e["id"] for e in y.extract_info("https://www.tiktok.com/@hankgreen1", download=False)["entries"]]
    if ids != ref:
        probs.append(f"not the newest 100 in order (overlap {len(set(ids) & set(ref))})")
    eng.download_task(tid)
    eng.downloader.wait_idle(5400)
    p2, n = check_done(eng, tid)
    probs += p2[:10]
    size = sum(f.stat().st_size for f in (d / "dl").rglob("*") if f.is_file())
    # duplicate filtering: download the same task again → nothing new fetched
    before = eng.downloader.speed.total
    eng.download_task(tid)
    eng.downloader.wait_idle(600)
    refetched = eng.downloader.speed.total - before
    if refetched:
        probs.append(f"re-download fetched {refetched} bytes again")
    eng.shutdown()
    shutil.rmtree(d / "dl", ignore_errors=True)
    return probs, {"collected": t["collected"], "files_verified": n, "bytes": size,
                   "refetched_bytes": refetched}


@case
def limit_300_collect():
    eng, d = new_engine("l300")
    tid = eng.add_links("https://www.tiktok.com/@hankgreen1", Mode.ALL, 300)[0]["task_id"]
    st = eng.wait_task(tid, 1800)
    t = eng.db.task(tid)
    ids = [p["post_id"] for p in eng.db.task_posts(tid)]
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
                           "playlist_items": "1-300"}) as y:
        ref = [e["id"] for e in y.extract_info("https://www.tiktok.com/@hankgreen1", download=False)["entries"]]
    probs = []
    if st != "complete" or t["collected"] != 300 or len(set(ids)) != 300:
        probs.append(f"{st} {t['collected']} unique={len(set(ids))}")
    if ids != ref:
        probs.append(f"not the newest 300 in order (overlap {len(set(ids) & set(ref))})")
    eng.shutdown()
    return probs, {"collected": t["collected"], "pages": t["pages"]}


@case
def incremental_update():
    """Collect @nasa fully; then forget its 5 newest posts (as if they were
    published after the first run) and run 增量更新: it must pick up exactly
    those 5 and stop early instead of re-listing everything."""
    eng, d = new_engine("incr")
    tid = eng.add_links("https://www.tiktok.com/@nasa", Mode.ALL, None)[0]["task_id"]
    eng.wait_task(tid, 900)
    full = [p["post_id"] for p in eng.db.task_posts(tid)]
    newest5 = full[:5]
    with eng.db.tx() as c:
        for pid in newest5:
            c.execute("DELETE FROM task_posts WHERE post_id=?", (pid,))
            c.execute("DELETE FROM posts WHERE post_id=?", (pid,))
        c.execute("UPDATE tasks SET collected=collected-5 WHERE id=?", (tid,))
    pages_before = eng.db.task(tid)["pages"]
    eng.refresh_task(tid)
    st = eng.wait_task(tid, 900)
    t = eng.db.task(tid)
    after = [p["post_id"] for p in eng.db.task_posts(tid)]
    probs = []
    if st != "complete":
        probs.append(f"status {st} {t['error']}")
    if not set(newest5) <= set(after):
        probs.append("new posts not collected")
    if len(after) != len(full) or len(set(after)) != len(after):
        probs.append(f"count {len(after)} vs {len(full)} (dups?)")
    if "增量更新完成" not in (eng.db.q1("SELECT message FROM logs WHERE message LIKE '%增量%'"
                                        " ORDER BY id DESC LIMIT 1") or {"message": ""})["message"]:
        probs.append("did not stop early via incremental rule (listed to the end)")
    eng.shutdown()
    return probs, {"total": len(full), "pages_first_run": pages_before,
                   "pages_incremental_run": t["pages"] - pages_before}


WORKER = r"""
import sys, time; sys.path.insert(0, {root!r})
from xttdl.engine import Engine; from xttdl.models import Mode
e = Engine({data!r}, {{'download_root': {dl!r}, 'workers': 1}})
mode = sys.argv[1]
if mode == 'collect':
    tid = e.add_links('https://www.tiktok.com/@tiktok', Mode.ALL, None)[0]['task_id']
    print('TASK', tid, flush=True)
    while True: time.sleep(1)
elif mode == 'download':
    tid = int(sys.argv[2]); e.download_task(tid); print('DL', flush=True)
    while True: time.sleep(1)
"""


@case
def crash_recovery():
    """kill -9 the program during collection and during a download, restart,
    continue: nothing collected / downloaded is lost or duplicated."""
    d = SCRATCH / "crash"
    shutil.rmtree(d, ignore_errors=True)
    data, dl = str(d / "data"), str(d / "dl")
    code = WORKER.format(root=str(ROOT), data=data, dl=dl)
    probs, info = [], {}
    # ---- crash during collection
    p = subprocess.Popen([sys.executable, "-c", code, "collect"], stdout=subprocess.PIPE, text=True)
    tid = int(p.stdout.readline().split()[1])
    import sqlite3
    db = lambda: sqlite3.connect(d / "data" / "xttdl.sqlite3")
    t0 = time.time()
    while time.time() - t0 < 300:
        n = db().execute("SELECT collected FROM tasks WHERE id=?", (tid,)).fetchone()[0]
        if n >= 200:
            break
        time.sleep(0.2)
    p.send_signal(signal.SIGKILL)
    p.wait()
    killed_at = db().execute("SELECT collected FROM tasks WHERE id=?", (tid,)).fetchone()[0]
    in_db = db().execute("SELECT COUNT(*) FROM task_posts WHERE task_id=?", (tid,)).fetchone()[0]
    eng = Engine(data, {"download_root": dl, "workers": 1})
    info["recovered"] = eng.recovered
    if eng.db.task(tid)["status"] != "interrupted":
        probs.append(f"after restart status {eng.db.task(tid)['status']}")
    if in_db < killed_at:
        probs.append("posts lost by the crash")
    eng.start_task(tid)
    st = eng.wait_task(tid, 1800)
    ids = [r["post_id"] for r in eng.db.task_posts(tid)]
    info["collect"] = {"killed_at": killed_at, "final": len(ids), "status": st}
    if st != "complete" or len(ids) != len(set(ids)) or len(ids) < 1400:
        probs.append(f"collect after crash: {info['collect']}")
    # ---- crash during download (big TikTok video)
    big = eng.db.q1("SELECT p.post_id FROM task_posts tp JOIN posts p USING(platform, post_id)"
                    " WHERE tp.task_id=? AND p.kind='video' ORDER BY p.duration DESC LIMIT 1", (tid,))["post_id"]
    t2 = eng.add_links(f"https://www.tiktok.com/@tiktok/video/{big}", Mode.ALL)[0]["task_id"]
    eng.wait_task(t2, 300)
    eng.shutdown()
    p = subprocess.Popen([sys.executable, "-c", code, "download", str(t2)], stdout=subprocess.PIPE, text=True)
    p.stdout.readline()
    parts = Path(dl) / ".xttdl_parts"
    t0 = time.time()
    while time.time() - t0 < 120:
        ps = [x for x in parts.glob("*.part")] if parts.exists() else []
        if ps and ps[0].stat().st_size > 1_000_000:
            break
        time.sleep(0.02)
    p.send_signal(signal.SIGKILL)
    p.wait()
    have = sum(x.stat().st_size for x in parts.glob("*.part")) if parts.exists() else 0
    eng = Engine(data, {"download_root": dl, "workers": 1})
    info["recovered_2"] = eng.recovered
    if eng.db.post("tiktok", big)["dl_status"] != "queued":
        probs.append(f"download not re-queued after crash: {eng.db.post('tiktok', big)['dl_status']}")
    eng.downloader.start()
    eng.downloader.wait_idle(900)
    p2, n = check_done(eng, t2)
    probs += p2
    info["download"] = {"partial_bytes_at_kill": have, "verified": n}
    if n != 1:
        probs.append(f"download after crash: {info['download']}")
    eng.shutdown()
    return probs, info


@case
def login_invalid_handling():
    """Expired / invalid X login → clear '需要登录' reason, task not hanging,
    TikTok unaffected in the same batch."""
    eng, d = new_engine("authfail")
    eng.cookies.save(Platform.X, [
        {"name": "auth_token", "value": "0" * 40, "domain": ".x.com", "path": "/", "expires": None, "secure": True},
        {"name": "ct0", "value": "0" * 32, "domain": ".x.com", "path": "/", "expires": None, "secure": True}],
        source="test-invalid")
    res = eng.add_links("https://x.com/NASA https://www.tiktok.com/@nasa", Mode.ALL, 10)
    x_id, tt_id = res[0]["task_id"], res[1]["task_id"]
    sx = eng.wait_task(x_id, 600)
    stt = eng.wait_task(tt_id, 600)
    ex = eng.db.task(x_id)["error"] or ""
    probs = []
    if sx not in ("failed", "partial") or "登录" not in ex:
        probs.append(f"X: {sx} {ex}")
    if stt != "complete" or eng.db.task(tt_id)["collected"] != 10:
        probs.append(f"TikTok affected: {stt}")
    eng.shutdown()
    return probs, {"x_status": sx, "x_error": ex[:200], "tiktok": stt}


def main():
    names = sys.argv[2:] or list(CASES)
    out = []
    for n in names:
        t0 = time.time()
        try:
            probs, info = CASES[n]()
        except Exception as e:  # noqa: BLE001
            probs, info = [f"exception {e!r}"], {"trace": traceback.format_exc()[-2000:]}
        r = {"case": n, "run": RUN, "passed": not probs, "problems": probs,
             "secs": round(time.time() - t0, 1), "info": info}
        out.append(r)
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {n} ({r['secs']}s) {'; '.join(probs)[:400]}", flush=True)
    (HERE / "logs").mkdir(exist_ok=True)
    (HERE / "logs" / f"live_{RUN}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
