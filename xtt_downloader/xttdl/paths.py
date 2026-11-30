"""Download folder layout:  <root>/<平台>/<作者>/<视频|图片>/<file>

File name: <发布时间>_<作品ID>_<媒体序号>.<ext>, e.g. 2026-05-09_180123_2053173499984818195_01.jpg
All names are made safe for Windows (reserved names, illegal chars, length).
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .models import Platform

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str, max_len: int = 60, fallback: str = "_") -> str:
    name = _ILLEGAL.sub("_", name or "")
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ")
    if len(name) > max_len:
        name = name[:max_len].rstrip(". ")
    if not name or name.upper().split(".")[0] in _RESERVED:
        name = (name + "_") if name else fallback
    return name


def author_folder_name(name: str | None, handle: str | None) -> str:
    handle = (handle or "").strip()
    name = (name or "").strip()
    if name and handle and name != handle:
        return safe_name(f"{name} (@{handle})")
    return safe_name(name or handle or "unknown")


def type_folder(media_type: str) -> str:
    return "视频" if media_type in ("video", "gif") else "图片"


def file_name(created_ts: int | None, post_id: str, idx: int, ext: str) -> str:
    t = time.strftime("%Y-%m-%d_%H%M%S", time.localtime(created_ts)) if created_ts else "unknown-date"
    ext = re.sub(r"[^A-Za-z0-9]", "", (ext or "bin"))[:5].lower() or "bin"
    return f"{t}_{post_id}_{idx:02d}.{ext}"


def media_path(root: str | Path, platform: Platform, author_folder: str, media_type: str,
               created_ts: int | None, post_id: str, idx: int, ext: str) -> Path:
    return (Path(root) / platform.folder / author_folder / type_folder(media_type)
            / file_name(created_ts, post_id, idx, ext))
