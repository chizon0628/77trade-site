"""TikTok adapter.

* profile listing: yt-dlp's TikTokUser extractor (all network requests are
  yt-dlp's own).  We only make the start cursor configurable so an
  interrupted listing can continue from the oldest post already collected
  instead of starting over.
* single post / photo carousel metadata: gallery-dl's tiktok extractor.
* video download URL & format choice: yt-dlp at download time (URLs expire).
"""
from __future__ import annotations

import logging
from typing import Iterator

from ..models import MediaRec, NotFound, Platform, PostRec, Target
from .base import (Adapter, CollectState, LogBridge, _GDL_LOCK, gdl, map_error, ts_from_dt)


def _resumable_user_ie():
    from yt_dlp.extractor.tiktok import TikTokUserIE

    class ResumableTikTokUserIE(TikTokUserIE):
        """Same extractor; the first page request may start at a saved cursor."""
        start_cursor: int | None = None
        on_page = None

        def _build_web_query(self, sec_uid, cursor):
            if self.start_cursor:
                cursor, self.start_cursor = self.start_cursor, None
            if self.on_page:
                self.on_page(cursor)
            return super()._build_web_query(sec_uid, cursor)

    return ResumableTikTokUserIE


class TikTokAdapter(Adapter):
    platform = Platform.TIKTOK

    def __init__(self, cookie_provider=lambda: {}, cookiejar_provider=lambda: None):
        self.cookie_provider = cookie_provider
        self.cookiejar_provider = cookiejar_provider

    # ------------------------------------------------------------ yt-dlp
    def ydl_params(self, extra=None) -> dict:
        p = {"quiet": True, "no_warnings": True, "noprogress": True,
             "socket_timeout": 30, "retries": 3, "extractor_retries": 3}
        if extra:
            p.update(extra)
        return p

    def _ydl(self, extra=None):
        import yt_dlp
        y = yt_dlp.YoutubeDL(self.ydl_params(extra))
        jar = self.cookiejar_provider()
        if jar is not None:
            for c in jar:
                y.cookiejar.set_cookie(c)
        return y

    @staticmethod
    def _is_photo(entry) -> bool:
        thumbs = entry.get("thumbnails") or []
        return any("photomode" in (t.get("url") or "") for t in thumbs) or (
            not entry.get("duration") and not thumbs)

    def _post_from_flat(self, e, handle) -> PostRec:
        photo = self._is_photo(e)
        thumbs = e.get("thumbnails") or []
        cover = next((t["url"] for t in thumbs if t.get("id") == "cover"), None) or \
            (thumbs[0]["url"] if thumbs else None)
        h = e.get("uploader") or handle
        return PostRec(
            platform=Platform.TIKTOK, post_id=str(e["id"]),
            author_id=str(e.get("uploader_id") or e.get("channel_id") or h),
            author_handle=h, author_name=e.get("channel") or h,
            created_ts=e.get("timestamp"), caption=e.get("description") or e.get("title") or "",
            post_url=f"https://www.tiktok.com/@{h}/{'photo' if photo else 'video'}/{e['id']}",
            cover_url=cover, kind="image" if photo else "video",
            duration=None if photo else e.get("duration"), media=None,
            raw={k: e.get(k) for k in ("view_count", "like_count", "comment_count", "repost_count")})

    # ------------------------------------------------------------ listing
    MAX_PASSES = 50          # safety cap on confirmation passes per run

    def iter_posts(self, target: Target, state: CollectState) -> Iterator[PostRec]:
        """Newest → oldest.  TikTok sometimes says "no more" too early, so a
        natural end is only accepted after a confirmation pass (fresh session,
        same position) finds no older post."""
        if target.kind == "post":
            yield self.fetch_post(target)
            state.exhausted = True
            return
        bridge = LogBridge(state.log)
        lg = logging.getLogger("yt_dlp")
        lg.addHandler(bridge)
        min_ts = (state.cursor or {}).get("min_ts")
        seen: set[str] = set()
        try:
            for n_pass in range(self.MAX_PASSES):
                new_in_pass = 0
                finished = True
                for e in self._list_once(target, min_ts, state):
                    if not e or not e.get("id") or e["id"] in seen:
                        continue
                    seen.add(e["id"])
                    p = self._post_from_flat(e, target.handle)
                    if min_ts is not None and p.created_ts and p.created_ts > min_ts + 1:
                        continue          # newer than our position (re-listed page)
                    new_in_pass += 1
                    if p.created_ts and (min_ts is None or p.created_ts < min_ts):
                        min_ts = p.created_ts
                    state.cursor = {"min_ts": min_ts}
                    yield p
                    if state.should_stop():
                        finished = False
                        break
                if not finished:
                    return
                if n_pass > 0 and new_in_pass == 0:
                    state.exhausted = True      # confirmed: nothing older exists
                    return
                if n_pass > 0:
                    state.log("warning", f"TikTok 曾提前返回“没有更多”，复核后又找到 {new_in_pass} 条，继续采集")
                elif min_ts is None:
                    state.exhausted = True      # profile has no posts at all
                    return
            state.log("warning", "复核次数达到上限，结果可能不完整")
        except GeneratorExit:
            raise
        except Exception as e:  # noqa: BLE001
            raise map_error(e) from e
        finally:
            lg.removeHandler(bridge)

    def _list_once(self, target: Target, min_ts, state: CollectState):
        """One yt-dlp listing run starting just above min_ts (or at the newest)."""
        IE = _resumable_user_ie()
        with self._ydl({"extract_flat": "in_playlist"}) as ydl:
            ie = IE(ydl)
            if min_ts:
                # API returns posts created before `cursor` (ms); +1 s so posts
                # sharing the boundary second are re-listed (dedup drops them)
                ie.start_cursor = (int(min_ts) + 1) * 1000

            def _page(c):
                state.pages += 1
            ie.on_page = _page
            res = ie.extract(target.url)
            yield from (res.get("entries") or [])

    # ------------------------------------------------------------ single post
    def fetch_post(self, target: Target) -> PostRec:
        config = gdl()
        from gallery_dl import extractor
        from gallery_dl.extractor.message import Message
        url = target.url
        with _GDL_LOCK:
            cat = ("extractor", "tiktok")
            config.set(cat, "cookies", self.cookie_provider() or None)
            config.set(cat, "audio", False)
            config.set(cat, "videos", True)
            config.set(cat, "photos", True)
            ex = extractor.find(url)
        if ex is None:
            raise NotFound("gallery-dl 无法处理该 TikTok 链接")
        post = None
        try:
            for msg in ex:
                kw = msg[-1]
                if post is None and isinstance(kw, dict) and kw.get("id"):
                    post = self._post_from_detail(kw)
                if msg[0] == Message.Url and post is not None:
                    if kw.get("post_type") == "image" or "imagePost" in kw:
                        post.media.append(MediaRec(
                            idx=int(kw.get("num") or len(post.media) + 1), type="image",
                            url=msg[1], width=kw.get("width"), height=kw.get("height"),
                            ext=kw.get("extension") or "jpg",
                            headers={"Referer": "https://www.tiktok.com/"}))
        except Exception as e:  # noqa: BLE001
            raise map_error(e) from e
        if post is None:
            raise NotFound("没有获取到作品信息")
        if post.kind == "video":
            # actual format chosen by yt-dlp at download time
            post.media = [MediaRec(idx=1, type="video", url=None, duration=post.duration,
                                   ext="mp4")]
        post.image_count = sum(1 for m in post.media if m.type == "image")
        return post

    def _post_from_detail(self, kw) -> PostRec:
        a = kw.get("author") or {}
        is_photo = "imagePost" in kw or kw.get("post_type") == "image"
        v = kw.get("video") or {}
        h = a.get("uniqueId") or ""
        pid = str(kw["id"])
        cover = None
        if is_photo:
            imgs = (kw.get("imagePost") or {}).get("images") or []
            if imgs:
                cover = ((imgs[0].get("imageURL") or {}).get("urlList") or [None])[0]
        else:
            cover = v.get("cover") or v.get("originCover")
        return PostRec(
            platform=Platform.TIKTOK, post_id=pid, author_id=str(a.get("id") or h),
            author_handle=h, author_name=a.get("nickname") or h,
            created_ts=int(kw["createTime"]) if kw.get("createTime") else ts_from_dt(kw.get("date")),
            caption=kw.get("desc") or "",
            post_url=f"https://www.tiktok.com/@{h}/{'photo' if is_photo else 'video'}/{pid}",
            cover_url=cover, kind="image" if is_photo else "video",
            duration=None if is_photo else (v.get("duration") or None), media=[],
            raw={k: (kw.get("stats") or {}).get(k) for k in ("playCount", "diggCount", "commentCount")})

    def resolve(self, post_row) -> PostRec:
        t = Target(Platform.TIKTOK, "post", post_row["post_url"],
                   handle=post_row["author_handle"], post_id=post_row["post_id"])
        return self.fetch_post(t)

    # ------------------------------------------------------------ video formats
    @staticmethod
    def format_spec(prefer_h264: bool) -> str:
        # "download" is the watermarked rendition: never pick it
        nowm = "[format_id!=download]"
        if prefer_h264:
            return (f"b{nowm}[vcodec^=h264]/bv{nowm}[vcodec^=h264]+ba/"
                    f"bv*{nowm}+ba/b{nowm}")
        return f"bv*{nowm}+ba/b{nowm}"
