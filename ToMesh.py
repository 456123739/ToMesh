#!/usr/bin/env python3
"""Drop this folder into the Minecraft `tacz` directory and run:
    python3 ToMesh.py audit  <pack.zip|dir>
    python3 ToMesh.py convert <pack.zip|dir> --gun <gun> --visual
No third-party packages are needed for audit/convert. --visual needs numpy+Pillow.
"""
import sys
import multiprocessing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tomesh.cli import main

if __name__ == '__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
