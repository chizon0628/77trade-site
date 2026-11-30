"""File integrity checks: a download only counts as successful if this passes."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .models import IntegrityError

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW


def ffmpeg_bin(name: str = "ffmpeg") -> str | None:
    """Bundled ffmpeg (next to the exe, in ./ffmpeg/) first, then PATH."""
    exe = name + (".exe" if sys.platform == "win32" else "")
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    for cand in (base / "ffmpeg" / exe, Path(sys.executable).parent / "ffmpeg" / exe):
        if cand.is_file():
            return str(cand)
    return shutil.which(name)


def sha256_file(p, bufsize=1 << 20) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(bufsize):
            h.update(chunk)
    return h.hexdigest()


def check_image(p) -> dict:
    from PIL import Image
    try:
        with Image.open(p) as im:
            fmt, size = im.format, im.size
            im.load()
    except Exception as e:  # noqa: BLE001
        raise IntegrityError(f"图片无法完整解码：{e}") from e
    if size[0] <= 0 or size[1] <= 0:
        raise IntegrityError("图片尺寸为 0")
    return {"format": fmt, "width": size[0], "height": size[1]}


def check_video(p, expect_audio: bool | None = None, full_decode: bool = True) -> dict:
    probe = ffmpeg_bin("ffprobe")
    if not probe:
        raise IntegrityError("找不到 ffprobe，无法校验视频")
    r = subprocess.run([probe, "-v", "error", "-show_entries",
                        "format=duration:stream=codec_type,codec_name,width,height",
                        "-of", "json", str(p)], capture_output=True, text=True,
                       creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise IntegrityError("视频文件无法解析：" + r.stderr.strip()[:200])
    j = json.loads(r.stdout or "{}")
    streams = j.get("streams", [])
    v = [s for s in streams if s.get("codec_type") == "video"]
    a = [s for s in streams if s.get("codec_type") == "audio"]
    dur = float(j.get("format", {}).get("duration") or 0)
    if not v:
        raise IntegrityError("视频文件中没有视频轨")
    if dur <= 0:
        raise IntegrityError("视频时长为 0")
    if expect_audio and not a:
        raise IntegrityError("视频缺少音轨")
    if full_decode:
        ff = ffmpeg_bin("ffmpeg")
        d = subprocess.run([ff, "-v", "error", "-xerror", "-i", str(p), "-map", "0:v:0",
                            "-f", "null", "-"], capture_output=True, text=True,
                           creationflags=_NO_WINDOW)
        if d.returncode != 0 or d.stderr.strip():
            raise IntegrityError("视频解码出错（文件可能不完整）：" + d.stderr.strip()[:200])
    return {"codec": v[0].get("codec_name"), "width": v[0].get("width"),
            "height": v[0].get("height"), "duration": dur, "has_audio": bool(a)}


def check_file(p, media_type: str, expected_size: int | None = None,
               expect_audio: bool | None = None) -> dict:
    p = Path(p)
    if not p.is_file():
        raise IntegrityError("文件不存在")
    size = p.stat().st_size
    if size == 0:
        raise IntegrityError("文件大小为 0")
    if expected_size and size != expected_size:
        raise IntegrityError(f"文件大小不符：{size} / 预期 {expected_size}")
    info = check_video(p, expect_audio) if media_type in ("video", "gif") else check_image(p)
    info["bytes"] = size
    return info


def disk_free(path) -> int:
    path = Path(path)
    while not path.exists() and path.parent != path:
        path = path.parent
    return shutil.disk_usage(path).free
