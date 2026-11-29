#!/usr/bin/env python3
"""Desktop entry point, also used by PyInstaller's native executable."""
from pathlib import Path
import multiprocessing


def main():
    from tomesh.gui import main as desktop_main
    return desktop_main(entry_script=Path(__file__))


if __name__ == '__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
