"""Download manager against a local HTTP server with injected faults."""
import hashlib
import time
from pathlib import Path

import pytest

from conftest import make_jpeg, make_mp4
from xttdl.db import DB
from xttdl.downloader import Downloader, DlSettings, PART_DIR
from xttdl.models import MediaRec, Mode, Platform, PostRec


def sha(b):
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def env(tmp_path, server):
    db = DB(tmp_path / "db.sqlite3")
    root = tmp_path / "dl"
    jpg1, jpg2 = make_jpeg(800, 600, 1), make_jpeg(640, 480, 2)
    mp4 = make_mp4(tmp_path, seconds=4)
    server.files.update({"/a.jpg": jpg1, "/b.jpg": jpg2, "/v.mp4": mp4, "/dup.jpg": jpg1})

    def add_post(pid, media, author=("1", "SpaceX", "SpaceX")):
        p = PostRec(Platform.X, pid, author[0], author[1], author[2], 1_778_349_683, "cap",
                    f"https://x.com/{author[1]}/status/{pid}", kind="mixed",
                    media=[MediaRec(i + 1, t, url=server.base + u, ext=u.rsplit(".", 1)[1])
                           for i, (t, u) in enumerate(media)])
        db.save_post(p)
        return pid

    def dl(**kw):
        return Downloader(db, {}, DlSettings(root=str(root), workers=kw.pop("workers", 2), **kw),
                          sleep=lambda s: None, retry_delays=(0, 0, 0))

    return type("E", (), dict(db=db, root=root, server=server, add_post=staticmethod(add_post),
                              dl=staticmethod(dl), jpg1=jpg1, jpg2=jpg2, mp4=mp4))


def run(d, db, pids, mode=Mode.ALL, timeout=60):
    d.enqueue(Platform.X, pids, mode)
    d.start()
    assert d.wait_idle(timeout)
    d.pause(); d.join(5)


def files(root):
    return sorted(p for p in Path(root).rglob("*") if p.is_file() and PART_DIR not in p.parts)


def test_basic_layout_and_verify(env):
    pid = env.add_post("100", [("image", "/a.jpg"), ("image", "/b.jpg"), ("video", "/v.mp4")])
    run(env.dl(), env.db, [pid])
    fs = files(env.root)
    rel = sorted(p.relative_to(env.root).as_posix() for p in fs)
    assert rel == ["X/SpaceX/图片/" + Path(rel[0]).name, "X/SpaceX/图片/" + Path(rel[1]).name,
                   "X/SpaceX/视频/" + Path(rel[2]).name]
    assert rel[0].endswith("_100_01.jpg") and rel[2].endswith("_100_03.mp4")
    m = env.db.media_of("x", pid)
    assert all(r["status"] == "done" for r in m)
    assert m[0]["sha256"] == sha(env.jpg1) and m[2]["sha256"] == sha(env.mp4)
    assert env.db.post("x", pid)["dl_status"] == "done"


def test_mode_filter_image_only(env):
    pid = env.add_post("101", [("image", "/a.jpg"), ("video", "/v.mp4")])
    run(env.dl(), env.db, [pid], Mode.IMAGE)
    assert [p.suffix for p in files(env.root)] == [".jpg"]


def test_per_media_selection(env):
    pid = env.add_post("102", [("image", "/a.jpg"), ("image", "/b.jpg")])
    d = env.dl()
    d.enqueue(Platform.X, [pid], Mode.ALL, media_select={pid: [2]})
    d.start(); assert d.wait_idle(30); d.pause(); d.join(5)
    fs = files(env.root)
    assert len(fs) == 1 and fs[0].name.endswith("_102_02.jpg")


def test_dropped_connection_resumes_with_range(env):
    env.server.faults["/v.mp4"] = [f"drop:{len(env.mp4) // 3}"]
    pid = env.add_post("103", [("video", "/v.mp4")])
    run(env.dl(), env.db, [pid])
    reqs = [r for r in env.server.requests if r[0] == "/v.mp4"]
    assert reqs[0][1] is None and reqs[1][1] and reqs[1][1].startswith("bytes=")
    resumed_at = int(reqs[1][1][6:-1])
    # resumes at the last complete 64 KB block received before the drop
    assert 0 < resumed_at <= len(env.mp4) // 3
    assert env.db.media_of("x", pid)[0]["sha256"] == sha(env.mp4)


def test_server_errors_retried(env):
    env.server.faults["/a.jpg"] = ["500", "500"]
    pid = env.add_post("104", [("image", "/a.jpg")])
    run(env.dl(), env.db, [pid])
    assert env.db.post("x", pid)["dl_status"] == "done"


def test_404_fails_with_reason_others_continue(env):
    bad = env.add_post("105", [("image", "/missing.jpg")])
    good = env.add_post("106", [("image", "/b.jpg")])
    run(env.dl(), env.db, [bad, good])
    assert env.db.post("x", bad)["dl_status"] == "failed"
    assert "不存在" in env.db.post("x", bad)["dl_error"]
    assert env.db.post("x", good)["dl_status"] == "done"


def test_retry_failed(env):
    env.server.faults["/a.jpg"] = ["404"]
    pid = env.add_post("107", [("image", "/a.jpg")])
    d = env.dl()
    run(d, env.db, [pid])
    assert env.db.post("x", pid)["dl_status"] == "failed"
    d.retry_failed(); d.start(); assert d.wait_idle(30); d.pause(); d.join(5)
    assert env.db.post("x", pid)["dl_status"] == "done"


def test_corrupted_video_rejected_then_redownloaded(env):
    env.server.faults["/v.mp4"] = ["corrupt"]
    pid = env.add_post("108", [("video", "/v.mp4")])
    run(env.dl(), env.db, [pid])
    m = env.db.media_of("x", pid)[0]
    # the corrupted copy must never be marked done; the retry fetches a clean copy
    assert m["status"] == "done" and m["sha256"] == sha(env.mp4)
    assert len([r for r in env.server.requests if r[0] == "/v.mp4"]) >= 2


def test_truncated_image_never_done(env):
    env.server.faults["/a.jpg"] = [f"drop:1000"] * 10   # keeps failing
    pid = env.add_post("109", [("image", "/a.jpg")])
    run(env.dl(), env.db, [pid])
    assert env.db.media_of("x", pid)[0]["status"] == "failed"
    assert files(env.root) == []


def test_pause_keeps_part_and_resume_continues(env):
    big = env.mp4 * 1  # same file, served slowly
    env.server.files["/slow.mp4"] = big
    env.server.faults["/slow.mp4"] = ["slow"]
    pid = env.add_post("110", [("video", "/slow.mp4")])
    d = env.dl(workers=1)
    d.enqueue(Platform.X, [pid]); d.start()
    part = env.root / PART_DIR / "x_110_01.mp4.part"
    t0 = time.time()
    while not (part.exists() and part.stat().st_size > 20000) and time.time() - t0 < 20:
        time.sleep(0.02)
    d.pause(); d.join(10)
    have = part.stat().st_size
    assert 0 < have < len(big)
    assert env.db.post("x", pid)["dl_status"] == "queued"
    d.resume(); assert d.wait_idle(30); d.pause(); d.join(5)
    reqs = [r for r in env.server.requests if r[0] == "/slow.mp4"]
    assert reqs[-1][1] == f"bytes={have}-"
    assert env.db.media_of("x", pid)[0]["sha256"] == sha(big)
    assert not part.exists()


def test_stop_clears_queue_keeps_partial(env):
    env.server.files["/slow.mp4"] = env.mp4
    env.server.faults["/slow.mp4"] = ["slow"]
    pid = env.add_post("111", [("video", "/slow.mp4")])
    other = env.add_post("112", [("image", "/b.jpg")])
    d = env.dl(workers=1)
    d.enqueue(Platform.X, [pid, other]); d.start()
    part = env.root / PART_DIR / "x_111_01.mp4.part"
    t0 = time.time()
    while not (part.exists() and part.stat().st_size > 20000) and time.time() - t0 < 20:
        time.sleep(0.02)
    d.stop(); d.join(10)
    assert env.db.post("x", pid)["dl_status"] == "none"
    assert env.db.post("x", other)["dl_status"] == "none"
    assert part.exists()
    run(d, env.db, [pid, other])
    assert env.db.post("x", pid)["dl_status"] == "done" and env.db.post("x", other)["dl_status"] == "done"


def test_dedup_same_post_twice(env):
    pid = env.add_post("113", [("image", "/a.jpg")])
    d = env.dl()
    run(d, env.db, [pid])
    n = len(env.server.requests)
    run(d, env.db, [pid])
    assert len(env.server.requests) == n          # nothing downloaded again
    assert len(files(env.root)) == 1


def test_dedup_identical_content(env):
    a = env.add_post("114", [("image", "/a.jpg")])
    b = env.add_post("115", [("image", "/dup.jpg")])     # same bytes, other post
    d = env.dl(workers=1)
    run(d, env.db, [a])
    run(d, env.db, [b])
    assert len(files(env.root)) == 1
    mb = env.db.media_of("x", b)[0]
    assert mb["status"] == "done" and Path(mb["file_path"]).is_file()
    assert "未重复保存" in mb["error"]


def test_adopt_existing_file_after_db_loss(env, tmp_path):
    pid = env.add_post("116", [("image", "/a.jpg")])
    run(env.dl(), env.db, [pid])
    n = len(env.server.requests)
    # new empty database, same download folder
    db2 = DB(tmp_path / "db2.sqlite3")
    env.db = db2
    env.add_post.__func__ if hasattr(env.add_post, "__func__") else None
    p = PostRec(Platform.X, "116", "1", "SpaceX", "SpaceX", 1_778_349_683, "cap", "u", kind="image",
                media=[MediaRec(1, "image", url=env.server.base + "/a.jpg", ext="jpg")])
    db2.save_post(p)
    d = Downloader(db2, {}, DlSettings(root=str(env.root)), sleep=lambda s: None)
    run(d, db2, ["116"])
    assert len(env.server.requests) == n
    assert db2.media_of("x", "116")[0]["status"] == "done"


def test_crash_recovery_requeues(env, tmp_path):
    pid = env.add_post("117", [("image", "/a.jpg")])
    env.db.set_post_dl("x", pid, __import__("xttdl.models", fromlist=["DlStatus"]).DlStatus.DOWNLOADING)
    db2 = DB(env.db.path)
    assert db2.recover_after_crash()["posts"] == 1
    assert db2.post("x", pid)["dl_status"] == "queued"


def test_audit_detects_deleted_file_and_redownloads(env):
    pid = env.add_post("118", [("image", "/a.jpg"), ("image", "/b.jpg")])
    d = env.dl()
    run(d, env.db, [pid])
    f = Path(env.db.media_of("x", pid)[1]["file_path"])
    f.unlink()                                   # user deleted one file
    assert env.db.audit_files() == {"checked": 2, "missing": 1}
    assert env.db.post("x", pid)["dl_status"] == "none"
    run(d, env.db, [pid])
    assert f.is_file() and env.db.post("x", pid)["dl_status"] == "done"
    st = env.db.task_stats(0)
    assert st["posts"] == 0
