"""X (Twitter) adapter — uses gallery-dl's twitter extractor in-process.

* single post: works without login (verified in phase 1)
* profile (/media timeline): requires login cookies; resumable through
  gallery-dl's pagination cursor.  NOT yet verified with a real login.
"""
from __future__ import annotations

import logging
from typing import Iterator

from ..models import MediaRec, Platform, PostRec, Target
from .base import (Adapter, CollectState, LogBridge, _GDL_LOCK, gdl, map_error, ts_from_dt)

TYPE_MAP = {"photo": "image", "video": "video", "animated_gif": "gif"}


class XAdapter(Adapter):
    platform = Platform.X

    def __init__(self, cookie_provider=lambda: {}, request_sleep=(1.0, 2.0)):
        self.cookie_provider = cookie_provider
        self.request_sleep = request_sleep   # polite pacing for timelines

    # ------------------------------------------------------------ helpers
    def _extractor(self, url, cursor=None):
        config = gdl()
        from gallery_dl import extractor
        with _GDL_LOCK:
            cat = ("extractor", "twitter")
            config.set(cat, "cookies", self.cookie_provider() or None)
            config.set(cat, "cursor", cursor if cursor else True)
            config.set(cat, "retweets", False)
            config.set(cat, "quoted", False)
            config.set(cat, "replies", True)
            config.set(cat, "videos", True)
            config.set(cat, "sleep-request", list(self.request_sleep))
            config.set(cat, "size", ["orig", "4096x4096", "large", "medium", "small"])
            ex = extractor.find(url)
        if ex is None:
            raise map_error(ValueError("gallery-dl 无法处理该 X 链接"))
        return ex

    @staticmethod
    def _post_from(kw) -> PostRec:
        a = kw.get("author") or kw.get("user") or {}
        handle = a.get("name") or ""
        tid = str(kw["tweet_id"])
        return PostRec(
            platform=Platform.X, post_id=tid, author_id=str(a.get("id") or handle),
            author_handle=handle, author_name=a.get("nick") or handle,
            created_ts=ts_from_dt(kw.get("date")), caption=kw.get("content") or "",
            post_url=f"https://x.com/{handle or 'i'}/status/{tid}", media=[],
            raw={k: kw.get(k) for k in ("favorite_count", "retweet_count", "reply_count",
                                         "view_count", "lang", "sensitive")})

    @staticmethod
    def _media_from(url, kw) -> MediaRec:
        t = TYPE_MAP.get(kw.get("type"), "image")
        return MediaRec(idx=int(kw.get("num") or 1), type=t, url=url,
                        width=kw.get("width"), height=kw.get("height"),
                        duration=kw.get("duration") or None, ext=kw.get("extension"))

    @staticmethod
    def _finish(p: PostRec) -> PostRec:
        types = {m.type for m in p.media}
        p.kind = (types.pop() if len(types) == 1 else "mixed") if types else "unknown"
        p.image_count = sum(1 for m in p.media if m.type == "image")
        vids = [m for m in p.media if m.type == "video"]
        p.duration = vids[0].duration if vids else None
        imgs = [m for m in p.media if m.type == "image"]
        if imgs:
            p.cover_url = imgs[0].url.replace("name=orig", "name=small")
        return p

    def _iterate(self, ex, state: CollectState | None) -> Iterator[PostRec]:
        from gallery_dl.extractor.message import Message
        cur: PostRec | None = None
        bridge = LogBridge(state.log) if state else None
        lg = logging.getLogger("twitter")
        if bridge:
            lg.addHandler(bridge)
        try:
            for msg in ex:
                kw = msg[-1]
                if msg[0] == Message.Url:
                    tid = str(kw.get("tweet_id"))
                    if cur is None or cur.post_id != tid:
                        if cur is not None:
                            yield self._finish(cur)
                            if state:
                                state.cursor = {"gdl_cursor": getattr(ex, "_cursor", None)}
                        cur = self._post_from(kw)
                    cur.media.append(self._media_from(msg[1], kw))
                if state and state.should_stop():
                    break
            else:
                if state:
                    state.exhausted = True
            if cur is not None and cur.media:
                yield self._finish(cur)
                if state:
                    state.cursor = {"gdl_cursor": getattr(ex, "_cursor", None)}
        except GeneratorExit:
            raise
        except Exception as e:  # noqa: BLE001
            raise self._auth_aware(map_error(e)) from e
        finally:
            if bridge:
                lg.removeHandler(bridge)

    def _auth_aware(self, err):
        """With saved cookies, X answers an expired / revoked login with 403."""
        from ..models import AuthRequired, Forbidden
        if isinstance(err, Forbidden) and self.cookie_provider():
            return AuthRequired("X 拒绝了当前登录凭证（403），登录可能已失效，请重新登录；"
                                "若是受保护账号，需要已关注才能查看")
        return err

    # ------------------------------------------------------------ API
    def iter_posts(self, target: Target, state: CollectState) -> Iterator[PostRec]:
        if target.kind == "post":
            yield self.fetch_post(target)
            state.exhausted = True
            return
        cursor = (state.cursor or {}).get("gdl_cursor")
        ex = self._extractor(f"https://x.com/{target.handle}/media", cursor=cursor)
        yield from self._iterate(ex, state)

    def fetch_post(self, target: Target) -> PostRec:
        ex = self._extractor(f"https://x.com/{target.handle or 'i'}/status/{target.post_id}")
        posts = [p for p in self._iterate(ex, None) if p.post_id == target.post_id]
        if not posts:
            from ..models import NotFound
            raise NotFound("该帖子没有可下载的图片或视频")
        return posts[0]

    def resolve(self, post_row) -> PostRec:
        # X media URLs are stable; re-fetch only when nothing was stored
        return self.fetch_post(Target(Platform.X, "post", post_row["post_url"],
                                      handle=post_row["author_handle"], post_id=post_row["post_id"]))
