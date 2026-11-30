"""Command-line front end (for testing the core without the GUI).

  python -m xttdl.cli [--data DIR] [--root DIR] grab URL... [--mode all|video|image] [--limit N] [--no-download]
  python -m xttdl.cli [--data DIR] tasks
  python -m xttdl.cli [--data DIR] resume TASK_ID
  python -m xttdl.cli [--data DIR] import-cookies FILE
"""
from __future__ import annotations

import argparse
import sys
import time

from .engine import Engine
from .models import Mode, Platform


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xttdl")
    ap.add_argument("--data")
    ap.add_argument("--root")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("grab")
    g.add_argument("urls", nargs="+")
    g.add_argument("--mode", default="all", choices=[m.value for m in Mode])
    g.add_argument("--limit", type=int)
    g.add_argument("--no-download", action="store_true")
    sub.add_parser("tasks")
    r = sub.add_parser("resume")
    r.add_argument("task_id", type=int)
    r.add_argument("--no-download", action="store_true")
    ic = sub.add_parser("import-cookies")
    ic.add_argument("file")
    a = ap.parse_args(argv)

    eng = Engine(a.data, {"download_root": a.root} if a.root else None)
    eng.subscribe(lambda e, d: e == "log" and print(f"  [{d['level']}] {d['message']}", flush=True))
    if any(eng.recovered.values()):
        print("异常退出恢复：", eng.recovered)

    if a.cmd == "tasks":
        for t in eng.db.tasks():
            print(f"#{t['id']:<4} {t['platform']:<7} {t['kind']:<8} {t['status']:<12} "
                  f"{t['collected']:>6} 条  {t['target_url']}  {t['error'] or ''}")
        return 0
    if a.cmd == "import-cookies":
        res = eng.cookies.import_cookies_txt(a.file)
        for p, n in res.items():
            st = eng.cookies.status(p)
            print(f"{p.value}: {n} 个 Cookie，{'已登录' if st['logged_in'] else '未发现登录凭证'}，"
                  f"{'已加密保存' if st['encrypted'] else '未加密（非 Windows 环境）'}")
        return 0

    if a.cmd == "grab":
        res = eng.add_links("\n".join(a.urls), Mode(a.mode), a.limit)
        ids = [r["task_id"] for r in res if "task_id" in r]
        for r in res:
            if "error" in r:
                print("✗", r["url"], r["error"])
    else:
        eng.start_task(a.task_id)
        ids = [a.task_id]

    for tid in ids:
        st = eng.wait_task(tid)
        t = eng.db.task(tid)
        print(f"任务 #{tid}: {st}，采集 {t['collected']} 条 {t['error'] or ''}")
        if not a.no_download and t["collected"]:
            eng.download_task(tid)
    if not a.no_download:
        t0 = time.time()
        while not eng.downloader.wait_idle(timeout=2):
            s = eng.db.stats()
            print(f"  下载中… 完成 {s['done']}  失败 {s['failed']}  "
                  f"速度 {eng.downloader.speed.rate() / 1e6:.1f} MB/s", flush=True)
        s = eng.db.stats()
        print(f"下载结束：完成 {s['done']} 个文件，失败 {s['failed']}，用时 {time.time() - t0:.0f}s")
        for r in eng.db.q("SELECT platform, post_id, dl_error FROM posts WHERE dl_status='failed'"):
            print("  失败：", r["platform"], r["post_id"], r["dl_error"])
    eng.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
