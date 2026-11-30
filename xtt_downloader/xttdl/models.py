"""Plain data types shared by adapters, collector, downloader and DB."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Platform(str, Enum):
    X = "x"
    TIKTOK = "tiktok"

    @property
    def folder(self) -> str:
        return {"x": "X", "tiktok": "TikTok"}[self.value]


class Mode(str, Enum):
    """采集模式."""
    ALL = "all"        # 视频＋图片
    VIDEO = "video"    # 仅视频 (GIF counts as video: X serves GIFs as MP4)
    IMAGE = "image"    # 仅图片

    def accepts(self, media_type: str) -> bool:
        if self is Mode.ALL:
            return True
        cat = "video" if media_type in ("video", "gif") else "image"
        return cat == self.value


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"            # user paused, resumable
    INTERRUPTED = "interrupted"  # app exited / crashed while running, resumable
    COMPLETE = "complete"        # 完整采集 (source exhausted or requested count reached)
    PARTIAL = "partial"          # 部分采集 (stopped or error after some posts; resumable)
    FAILED = "failed"            # 采集失败 (nothing usable collected)


class DlStatus(str, Enum):
    NONE = "none"            # not requested
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"      # filtered out / deselected


@dataclass
class MediaRec:
    idx: int                   # 1-based position inside the post
    type: str                  # "video" | "image" | "gif"
    url: str | None = None     # may be None until resolved (TikTok listing)
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    ext: str | None = None
    headers: dict = field(default_factory=dict)


@dataclass
class PostRec:
    platform: Platform
    post_id: str
    author_id: str
    author_handle: str
    author_name: str
    created_ts: int | None          # unix seconds
    caption: str
    post_url: str
    cover_url: str | None = None
    kind: str = "unknown"           # "video" | "image" | "mixed" | "gif" | "unknown"
    image_count: int | None = None
    duration: float | None = None
    media: list[MediaRec] | None = None   # None = not resolved yet
    raw: dict = field(default_factory=dict)


@dataclass
class Target:
    """What a link points at."""
    platform: Platform
    kind: str            # "post" | "profile"
    url: str             # canonical URL
    handle: str | None = None
    post_id: str | None = None


# ---- errors with user-facing (Chinese) reasons --------------------------------

class XttError(Exception):
    reason = "未知错误"
    retryable = False

    def __init__(self, detail: str = ""):
        super().__init__(detail or self.reason)
        self.detail = detail

    def __str__(self):
        return f"{self.reason}（{self.detail}）" if self.detail else self.reason


class AuthRequired(XttError):
    reason = "需要登录：未登录或登录已失效，请在“登录管理”中重新登录"


class VerificationRequired(XttError):
    reason = "平台要求安全验证（验证码），请在登录窗口中手动完成后再继续"


class NotFound(XttError):
    reason = "作品或账号不存在，或已被删除"


class Forbidden(XttError):
    reason = "无权访问：私密内容、地区限制或平台拒绝"


class RateLimited(XttError):
    reason = "请求过于频繁，已被平台限流，请稍后再试"
    retryable = True


class NetworkError(XttError):
    reason = "网络连接失败"
    retryable = True


class IntegrityError(XttError):
    reason = "文件完整性校验失败"
    retryable = True


class DiskFull(XttError):
    reason = "磁盘空间不足"


class UnsupportedLink(XttError):
    reason = "无法识别的链接"
