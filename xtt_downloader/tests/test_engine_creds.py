import threading
import time

from test_collector import FakeAdapter
from xttdl.credentials import CookieStore
from xttdl.engine import Engine
from xttdl.models import Mode, Platform, TaskStatus


class HangingX(FakeAdapter):
    platform = Platform.X

    def __init__(self):
        super().__init__(5)
        self.release = threading.Event()

    def iter_posts(self, target, state):
        self.release.wait(30)          # X is stuck (e.g. rate limited)
        yield from ()


class CrashingX(FakeAdapter):
    platform = Platform.X

    def iter_posts(self, target, state):
        raise ZeroDivisionError("bug in X adapter")
        yield


def make_engine(tmp_path, x_adapter):
    eng = Engine(tmp_path / "data", {"download_root": str(tmp_path / "dl")})
    tt = FakeAdapter(25)
    for d in (eng.adapters, eng.collector.adapters):
        d[Platform.X] = x_adapter
        d[Platform.TIKTOK] = tt
    return eng


def test_hanging_platform_does_not_block_other(tmp_path):
    hx = HangingX()
    eng = make_engine(tmp_path, hx)
    res = eng.add_links("https://x.com/NASA https://www.tiktok.com/@nasa", Mode.ALL)
    x_id, tt_id = res[0]["task_id"], res[1]["task_id"]
    assert eng.wait_task(tt_id, timeout=10) == "complete"       # TikTok done while X hangs
    assert eng.db.task(x_id)["status"] == "running"
    hx.release.set()
    assert eng.wait_task(x_id, timeout=10) == "complete"
    eng.shutdown()


def test_crashing_platform_isolated(tmp_path):
    eng = make_engine(tmp_path, CrashingX())
    res = eng.add_links("https://x.com/NASA\nhttps://www.tiktok.com/@nasa", Mode.ALL)
    x_id, tt_id = res[0]["task_id"], res[1]["task_id"]
    assert eng.wait_task(x_id, timeout=10) == "failed"
    assert "内部错误" in eng.db.task(x_id)["error"]
    assert eng.wait_task(tt_id, timeout=10) == "complete"
    # the X worker thread is still alive and accepts new work
    eng.adapters[Platform.X] = eng.collector.adapters[Platform.X] = FakeAdapter(3)
    eng.collector.adapters[Platform.X].platform = Platform.X
    r = eng.add_links("https://x.com/SpaceX")
    assert eng.wait_task(r[0]["task_id"], timeout=10) == "complete"
    eng.shutdown()


def test_bad_links_reported(tmp_path):
    eng = make_engine(tmp_path, FakeAdapter(1))
    res = eng.add_links("https://youtube.com/watch?v=1 https://x.com/home", start=False)
    assert all("error" in r for r in res)
    eng.shutdown()


def test_pause_then_continue_via_engine(tmp_path):
    eng = make_engine(tmp_path, FakeAdapter(1))
    tt = eng.collector.adapters[Platform.TIKTOK]
    tid = eng.add_links("https://www.tiktok.com/@nasa", start=False)[0]["task_id"]
    tt.on_post = lambda i: i == 7 and eng.pause_task(tid)
    eng.start_task(tid)
    assert eng.wait_task(tid, timeout=10) == "paused"
    tt.on_post = None
    eng.start_task(tid)
    assert eng.wait_task(tid, timeout=10) == "complete"
    assert eng.db.task(tid)["collected"] == 25
    eng.shutdown()


def test_restart_after_crash_resumes(tmp_path):
    eng = make_engine(tmp_path, FakeAdapter(1))
    tid = eng.add_links("https://www.tiktok.com/@nasa", start=False)[0]["task_id"]
    # simulate: app died mid-collection after 10 posts
    eng.db.update_task(tid, status=TaskStatus.RUNNING, cursor={"i": 10}, collected=0)
    eng.shutdown()
    eng2 = make_engine(tmp_path, FakeAdapter(1))
    assert eng2.recovered["tasks"] == 1 and eng2.db.task(tid)["status"] == "interrupted"
    eng2.start_task(tid)
    assert eng2.wait_task(tid, timeout=10) == "complete"
    assert eng2.collector.adapters[Platform.TIKTOK].calls == [10]
    eng2.shutdown()


COOKIES_TXT = """# Netscape HTTP Cookie File
.x.com\tTRUE\t/\tTRUE\t4102444800\tauth_token\tAAA
.x.com\tTRUE\t/\tTRUE\t4102444800\tct0\tBBB
.tiktok.com\tTRUE\t/\tTRUE\t4102444800\tsessionid\tCCC
.example.com\tTRUE\t/\tFALSE\t4102444800\tother\tDDD
.tiktok.com\tTRUE\t/\tTRUE\t1000\texpired\tEEE
"""


def test_cookies_txt_import(tmp_path):
    f = tmp_path / "c.txt"
    f.write_text(COOKIES_TXT)
    cs = CookieStore(tmp_path / "cred")
    res = cs.import_cookies_txt(f)
    assert res == {Platform.X: 2, Platform.TIKTOK: 2}
    assert cs.status(Platform.X)["logged_in"] and cs.status(Platform.TIKTOK)["logged_in"]
    assert cs.as_dict(Platform.X) == {"auth_token": "AAA", "ct0": "BBB"}
    assert cs.as_dict(Platform.TIKTOK) == {"sessionid": "CCC"}       # expired dropped
    assert "DDD" not in (tmp_path / "cred" / "x.cookies").read_text(errors="ignore")
    assert len(list(cs.as_cookiejar(Platform.TIKTOK))) == 1
    cs.clear(Platform.X)
    assert not cs.status(Platform.X)["logged_in"]
