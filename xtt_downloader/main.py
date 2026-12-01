"""Entry point used by PyInstaller (XTTDownloader.exe)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from xttdl_gui.app import main
    sys.exit(main())
