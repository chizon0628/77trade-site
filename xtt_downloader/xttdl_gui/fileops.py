"""打开目录 / 定位文件 / 播放 / 打开原始作品 — OS integration."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def open_folder(path: str | Path) -> bool:
    p = Path(path)
    if not p.exists():
        return False
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(p if p.is_dir() else p.parent)))


def reveal_file(path: str | Path) -> bool:
    """定位文件: select the file in Explorer (Windows) / open its folder elsewhere."""
    p = Path(path)
    if not p.exists():
        return False
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(p)])
        return True
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(p)])
        return True
    return open_folder(p.parent)


def open_with_system(path: str | Path) -> bool:
    p = Path(path)
    return p.exists() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))


def open_url(url: str) -> bool:
    return bool(url) and QDesktopServices.openUrl(QUrl(url))
