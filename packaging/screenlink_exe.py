"""Entry point for the PyInstaller build (ScreenLink.exe)."""
import multiprocessing
import sys

from screenlink.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
