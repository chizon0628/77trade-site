"""TikTok listing logic with a fake yt-dlp extractor (no network):
premature "no more" from the API must not be reported as complete."""
import contextlib

import pytest

import xttdl.adapters.tiktok as tk
from xttdl.adapters.base import CollectState
from xttdl.linkparse import parse

TOTAL = 100          # posts with ts 10000, 9990, ... (newest first)


def entry(i):
    return {"id": str(5000 - i), "timestamp": 10000 - 10 * i, "duration": 5,
            "thumbnails": [{"id": "cover", "url": "https://p16/x.jpeg"}],
            "uploader": "u", "uploader_id": "1", "channel": "U", "description": f"p{i}"}


def make_fake_ie(behaviour):
    """behaviour(start_cursor_ms, run_no) -> number of posts this run returns
    before the fake API claims "no more" (None = until the real end)."""
    runs = {"n": 0, "starts": []}

    class FakeIE:
        start_cursor = None
        on_page = None

        def __init__(self, ydl):
            pass

        def extract(self, url):
            runs["n"] += 1
            sc = self.start_cursor
            runs["starts"].append(sc)
            first = 0 if sc is None else next((i for i in range(TOTAL) if (10000 - 10 * i) * 1000 < sc), TOTAL)
            limit = behaviour(sc, runs["n"])

            def gen():
                k = 0
                for i in range(first, TOTAL):
                    if limit is not None and k >= limit:
                        return
                    if k % 15 == 0 and self.on_page:
                        self.on_page(None)
                    k += 1
                    yield entry(i)
            return {"entries": gen()}
    return FakeIE, runs


@pytest.fixture
def adapter(monkeypatch):
    a = tk.TikTokAdapter()
    monkeypatch.setattr(a, "_ydl", lambda extra=None: contextlib.nullcontext(None))
    return a


def listing(adapter, monkeypatch, behaviour, cursor=None):
    IE, runs = make_fake_ie(behaviour)
    monkeypatch.setattr(tk, "_resumable_user_ie", lambda: IE)
    st = CollectState(cursor=cursor)
    posts = list(adapter.iter_posts(parse("https://www.tiktok.com/@u"), st))
    return posts, st, runs


def test_normal_end_confirmed_with_one_extra_run(adapter, monkeypatch):
    posts, st, runs = listing(adapter, monkeypatch, lambda sc, n: None)
    assert len(posts) == TOTAL and st.exhausted
    assert runs["n"] == 2                       # 1 listing + 1 confirmation


def test_premature_end_is_detected_and_continued(adapter, monkeypatch):
    # first run stops after 43 posts claiming "no more" (what happened live)
    posts, st, runs = listing(adapter, monkeypatch, lambda sc, n: 43 if n == 1 else None)
    assert len(posts) == TOTAL and len({p.post_id for p in posts}) == TOTAL
    assert st.exhausted and runs["n"] == 3


def test_repeated_premature_ends(adapter, monkeypatch):
    posts, st, runs = listing(adapter, monkeypatch, lambda sc, n: 20)
    assert len(posts) == TOTAL and st.exhausted


def test_resume_from_cursor(adapter, monkeypatch):
    posts, st, runs = listing(adapter, monkeypatch, lambda sc, n: None,
                              cursor={"min_ts": 10000 - 10 * 59})          # 60 already collected
    assert runs["starts"][0] == (10000 - 10 * 59 + 1) * 1000
    ids = [p.post_id for p in posts]
    assert ids[0] == str(5000 - 59)                                          # boundary re-listed once
    assert len(ids) == TOTAL - 59 and st.exhausted


def test_stop_keeps_cursor(adapter, monkeypatch):
    IE, runs = make_fake_ie(lambda sc, n: None)
    monkeypatch.setattr(tk, "_resumable_user_ie", lambda: IE)
    got = []
    st = CollectState(should_stop=lambda: len(got) >= 30)
    for p in adapter.iter_posts(parse("https://www.tiktok.com/@u"), st):
        got.append(p)
    assert len(got) == 30 and not st.exhausted
    assert st.cursor == {"min_ts": 10000 - 10 * 29}
