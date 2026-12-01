# PyInstaller spec — one-folder build (fast start, required for QtWebEngine).
# Run from xtt_downloader/:  pyinstaller packaging/XTTDownloader.spec
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
R = lambda *p: os.path.join(ROOT, *p)

block_cipher = None
hidden = (collect_submodules("yt_dlp.extractor") + collect_submodules("gallery_dl.extractor")
          + collect_submodules("gallery_dl.postprocessor") + ["xttdl_gui.selftest"])

a = Analysis(
    [R("main.py")],
    pathex=[ROOT],
    binaries=[(R("build_ffmpeg", "ffmpeg.exe"), "ffmpeg"), (R("build_ffmpeg", "ffprobe.exe"), "ffmpeg")],
    datas=[(R("xttdl_gui", "icon.ico"), "xttdl_gui"), (R("build_ffmpeg", "LICENSE.txt"), "ffmpeg")]
          + collect_data_files("certifi"),
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtDataVisualization",
              "PySide6.QtQuick3D", "PySide6.QtBluetooth", "PySide6.QtSensors", "PySide6.QtSerialPort"],
    noarchive=False,
)
# --- trim parts of Qt the program never uses (size) -------------------------
def _keep(dest):
    d = dest.replace("\\", "/")
    if d.startswith("PySide6/qml/"):
        return False                       # QML modules: the UI is pure widgets
    if d.startswith("PySide6/translations/"):
        name = d.rsplit("/", 1)[-1]
        if name.endswith(".qm"):
            return "zh_CN" in name
        if d.startswith("PySide6/translations/qtwebengine_locales/"):
            return name in ("zh-CN.pak", "en-US.pak")
    return True


a.datas = [x for x in a.datas if _keep(x[0])]
a.binaries = [x for x in a.binaries if _keep(x[0]) and not any(
    n in x[0] for n in ("Qt6Designer", "Qt6Quick3D", "Qt63D", "Qt6Charts", "Qt6DataVisualization",
                        "Qt6Bluetooth", "Qt6Sensors", "Qt6SerialPort", "opengl32sw"))]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="XTTDownloader", console=False,
          icon=R("xttdl_gui", "icon.ico"), version=R("packaging", "version_info.txt"))
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, strip=False, upx=False, name="XTTDownloader")
