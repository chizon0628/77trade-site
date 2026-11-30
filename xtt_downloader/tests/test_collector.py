"""Collector behaviour with a fake platform: pagination, pause/stop/resume,
failures in later pages, retries, incremental update, mode filter."""
import threading

import pytest

from xttdl.adapters.base import Adapter
from xttdl.collector import Collector, Control
from xttdl.db import DB
from xttdl.models import (AuthRequired, MediaRec, Mode, NetworkError, Platform, PostRec,
                          TaskStatus, Target)


def mkpost(i, kind="video"):
    media = [MediaRec(1, "video", url=f"u{i}")] if kind == "video" else \
        [MediaRec(k, "image", url=f"u{i}_{k}") for k in (1, 2)]
    return PostRec(Platform.TIKTOK, str(1000 - i), "a1", "h", "H", 1_700_000_000 - i * 60,
                   f"cap{i}", f"https://www.tiktok.com/@h/video/{1000 - i}", kind=kind, media=media)


class FakeAdapter(Adapter):
    """Newest-first list of N posts, pages of 10, cursor = index of next post.
    fail_at: {index: exception} raised once when reaching that index."""
    platform = Platform.TIKTOK

    def __init__(self, n=55, kinds=None, fail_at=None, on_post=None):
        self.posts = [mkpost(i, (kinds or {}).get(i, "video")) for i in range(n)]
        self.fail_at = dict(fail_at or {})
        self.on_post = on_post
        self.calls = []

    def iter_posts(self, target, state):
        start = (state.cursor or {}).get("i", 0)
        self.calls.append(start)
        for i in range(start, len(self.posts)):
            if i % 10 == 0:
                state.pages += 1
            if i in self.fail_at:
                raise self.fail_at.pop(i)
            state.cursor = {"i": i + 1}
            if self.on_post:
                self.on_post(i)
            yield self.posts[i]
            if state.should_stop():
                return
        state.exhausted = True


@pytest.fixture
def db(tmp_path):
    return DB(tmp_path / "t.sqlite3")


def task(db, mode=Mode.ALL, limit=None, incremental=False):
    return db.create_task(input_url="x", target=Target(Platform.TIKTOK, "profile", "https://www.tiktok.com/@h", handle="h"),
                          mode=mode, limit_n=limit, incremental=incremental)


def col(db, ad):
    return Collector(db, {Platform.TIKTOK: ad}, sleep=lambda s: None, retry_delays=(0, 0, 0))


def ids(db, tid):
    return [r["post_id"] for r in db.task_posts(tid)]


def test_unlimited_complete(db):
    ad = FakeAdapter(55)
    tid = task(db)
    assert col(db, ad).run(tid, Control()) == TaskStatus.COMPLETE
    assert len(ids(db, tid)) == 55 and len(set(ids(db, tid))) == 55
    assert db.task(tid)["exhausted"] == 1


@pytest.mark.parametrize("limit", [1, 30])
def test_limit(db, limit):
    tid = task(db, limit=limit)
    assert col(db, FakeAdapter(55)).run(tid, Control()) == TaskStatus.COMPLETE
    assert len(ids(db, tid)) == limit


def test_later_page_fails_keeps_data_then_resume(db):
    ad = FakeAdapter(55, fail_at={33: RuntimeError("boom page 4")})
    tid = task(db)
    st = col(db, ad).run(tid, Control())
    assert st == TaskStatus.PARTIAL
    assert len(ids(db, tid)) == 33          # nothing lost
    assert "boom" in db.task(tid)["error"]
    # continue: starts at the saved cursor, not from the beginning
    assert col(db, ad).run(tid, Control()) == TaskStatus.COMPLETE
    assert ad.calls[-1] == 33
    assert len(ids(db, tid)) == 55 and len(set(ids(db, tid))) == 55


def test_network_error_retried_from_cursor(db):
    ad = FakeAdapter(40, fail_at={25: NetworkError("reset")})
    tid = task(db)
    assert col(db, ad).run(tid, Control()) == TaskStatus.COMPLETE
    assert ad.calls == [0, 25]
    assert len(ids(db, tid)) == 40


def test_network_down_too_long_becomes_partial(db):
    class Down(FakeAdapter):
        """Network stays down from post 12 on: every attempt fails there."""
        def iter_posts(self, target, state):
            for p in super().iter_posts(target, state):
                if (state.cursor or {}).get("i", 0) > 12:
                    raise NetworkError("offline")
                yield p
    ad = Down(40)
    tid = task(db)
    st = col(db, ad).run(tid, Control())
    assert st == TaskStatus.PARTIAL and len(ids(db, tid)) == 12
    assert ad.calls == [0, 12, 12, 12]          # 1 run + 3 limited retries, all from the cursor
    assert "网络" in db.task(tid)["error"]


def test_auth_error_no_retry(db):
    ad = FakeAdapter(40, fail_at={0: AuthRequired("cookie expired")})
    tid = task(db)
    assert col(db, ad).run(tid, Control()) == TaskStatus.FAILED
    assert ad.calls == [0]
    assert "需要登录" in db.task(tid)["error"]


def test_pause_and_continue(db):
    ctl = Control()
    ad = FakeAdapter(50, on_post=lambda i: i == 17 and ctl.pause.set())
    tid = task(db)
    assert col(db, ad).run(tid, ctl) == TaskStatus.PAUSED
    n = len(ids(db, tid))
    assert 17 <= n <= 18
    ad.on_post = None
    assert col(db, ad).run(tid, Control()) == TaskStatus.COMPLETE
    assert len(ids(db, tid)) == 50 and len(set(ids(db, tid))) == 50


def test_stop_then_resume(db):
    ctl = Control()
    ad = FakeAdapter(50, on_post=lambda i: i == 9 and ctl.stop.set())
    tid = task(db)
    assert col(db, ad).run(tid, ctl) == TaskStatus.PARTIAL
    assert len(ids(db, tid)) == 10
    ad.on_post = None
    assert col(db, ad).run(tid, Control()) == TaskStatus.COMPLETE
    assert len(ids(db, tid)) == 50


def test_crash_recovery_marks_interrupted(db, tmp_path):
    tid = task(db)
    db.update_task(tid, status=TaskStatus.RUNNING, cursor={"i": 20}, collected=20)
    db2 = DB(tmp_path / "t.sqlite3")
    assert db2.recover_after_crash()["tasks"] == 1
    assert db2.task(tid)["status"] == "interrupted"


def test_mode_filter(db):
    kinds = {i: "image" for i in range(0, 30, 3)}       # 10 image posts
    tid_i = task(db, mode=Mode.IMAGE)
    col(db, FakeAdapter(30, kinds)).run(tid_i, Control())
    assert len(ids(db, tid_i)) == 10
    tid_v = task(db, mode=Mode.VIDEO, limit=5)
    col(db, FakeAdapter(30, kinds)).run(tid_v, Control())
    got = ids(db, tid_v)
    assert len(got) == 5 and all(db.post("tiktok", p)["kind"] == "video" for p in got)


def test_incremental_update(db):
    tid = task(db)
    col(db, FakeAdapter(100)).run(tid, Control())
    # 5 new posts appear on top; incremental run stops once it is caught up
    ad = FakeAdapter(105)
    ad.posts = [mkpost(-k) for k in range(5, 0, -1)] + ad.posts[:100]
    tid2 = task(db, incremental=True)
    assert col(db, ad).run(tid2, Control()) == TaskStatus.COMPLETE
    assert ad.calls == [0]
    assert len(ids(db, tid2)) < 100              # did not re-list everything
    new = {p.post_id for p in ad.posts[:5]}
    assert new <= set(ids(db, tid2))
    assert db.q1("SELECT COUNT(*) n FROM posts")["n"] == 105   # post-level dedup


def test_posts_shared_between_tasks_not_duplicated(db):
    t1, t2 = task(db), task(db)
    col(db, FakeAdapter(20)).run(t1, Control())
    col(db, FakeAdapter(20)).run(t2, Control())
    assert db.q1("SELECT COUNT(*) n FROM posts")["n"] == 20
    assert len(ids(db, t2)) == 20
