"""Program entry point (双击启动的就是它)."""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import traceback

QSS = """
* { font-size: 13px; }
QMainWindow, QWidget { background: #f6f7fb; color: #1f2933; }
QListWidget#nav { background: #1f2a44; color: #dfe6f3; border: none; padding-top: 12px; font-size: 14px; }
QListWidget#nav::item { padding: 12px 14px; }
QListWidget#nav::item:selected { background: #3b6fe0; color: white; border-radius: 6px; margin: 0 6px; }
QPushButton { background: white; border: 1px solid #cfd6e4; border-radius: 6px; padding: 6px 12px; }
QPushButton:hover { border-color: #3b6fe0; }
QPushButton:disabled { color: #a0a8b8; background: #eef0f5; }
QPushButton#primary { background: #3b6fe0; color: white; border: none; font-weight: 600; }
QPushButton#primary:hover { background: #2f5cc4; }
QPushButton#danger { color: #c0392b; border-color: #e6b0aa; }
QPushButton#primary:disabled, QPushButton#danger:disabled { background: #eef0f5; color: #a0a8b8; border: 1px solid #dde2ec; }
QPlainTextEdit, QLineEdit, QComboBox, QSpinBox, QTableView, QTreeWidget, QListWidget {
    background: white; border: 1px solid #d5dbe7; border-radius: 6px; }
QHeaderView::section { background: #eef1f7; border: none; border-bottom: 1px solid #d5dbe7; padding: 5px; }
QTableView { gridline-color: #eef0f5; selection-background-color: #dbe6fd; selection-color: #1f2933; }
QGroupBox { border: 1px solid #d5dbe7; border-radius: 8px; margin-top: 14px; padding: 10px; background: white; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; font-weight: 600; }
QLabel#hint { color: #52607a; }
QLabel#ok { color: #1e8449; font-weight: 600; }
QLabel#warn { color: #b9770e; font-weight: 600; }
QLabel#big { font-size: 20px; font-weight: 600; color: #3b6fe0; min-width: 120px; }
QProgressBar { border: 1px solid #d5dbe7; border-radius: 6px; text-align: center; background: white; height: 18px; }
QProgressBar::chunk { background: #3b6fe0; border-radius: 6px; }
QDockWidget::title { padding: 4px; background: #eef1f7; }
"""


def setup_logging(data_dir):
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(log_dir / "app.log", maxBytes=2_000_000, backupCount=5,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(h)
    root.setLevel(logging.INFO)
    return log_dir


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv)
    if "--selftest" in argv:
        from .selftest import run
        i = argv.index("--selftest")
        return run(argv[i + 1] if len(argv) > i + 1 else "selftest.json",
                   argv[i + 2] if len(argv) > i + 2 else "A")
    from PySide6.QtCore import QLockFile, Qt
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from xttdl import APP_NAME
    from xttdl.engine import Engine, default_data_dir

    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-logging")
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    if sys.platform == "win32":
        app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(QSS)

    data_dir = default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir = setup_logging(data_dir)

    lock = QLockFile(str(data_dir / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, APP_NAME, "软件已经在运行中。")
        return 0

    def excepthook(et, ev, tb):
        text = "".join(traceback.format_exception(et, ev, tb))
        logging.getLogger("crash").error(text)
        QMessageBox.critical(None, "程序出现错误",
                             f"发生了一个未处理的错误，已记录到日志：\n{log_dir / 'app.log'}\n\n{ev}")
    sys.excepthook = excepthook

    from .main_window import MainWindow
    engine = Engine(data_dir)
    win = MainWindow(engine)
    icon = os.path.join(os.path.dirname(__file__), "icon.ico")
    if os.path.exists(icon):
        app.setWindowIcon(QIcon(icon))
    win.show()
    rc = app.exec()
    lock.unlock()
    return rc


if __name__ == "__main__":
    sys.exit(main())
