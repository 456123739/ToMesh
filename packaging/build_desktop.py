#!/usr/bin/env python3
"""Build an OS-native, one-file desktop executable including its runtime.

Run on the target OS (Windows builds require Windows; this is not a cross
compiler). No zipapp is produced, and the end user needs no Python install.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist-dir', type=Path, default=ROOT / 'dist' / 'desktop')
    parser.add_argument('--work-dir', type=Path, default=ROOT / 'build' / 'desktop')
    args = parser.parse_args(argv)
    import PyInstaller  # Fail before a long build if build dependencies are missing.
    print(f'PyInstaller {PyInstaller.__version__}; native platform {sys.platform}', flush=True)
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable, '-m', 'PyInstaller',
        '--noconfirm', '--clean', '--onefile', '--windowed', '--noupx',
        '--name', 'ToMesh', '--paths', str(ROOT),
        '--distpath', str(args.dist_dir.resolve()),
        '--workpath', str(work / 'pyinstaller'), '--specpath', str(work),
        # These are deliberately included even though service and Pillow are
        # imported lazily at runtime. Standard hooks bundle Tcl/Tk and numpy.
        '--hidden-import', 'tomesh.service', '--hidden-import', 'tomesh.visual',
        '--hidden-import', 'PIL.ImageGrab', '--hidden-import', 'PIL.ImageStat',
        '--add-data', f'{ROOT / "tomesh" / "assets"}{os.pathsep}tomesh/assets',
        '--collect-all', 'customtkinter', '--collect-all', 'darkdetect',
        '--collect-all', 'numpy', '--collect-all', 'PIL',
        '--exclude-module', 'pytest', '--exclude-module', 'matplotlib',
    ]
    if os.name == 'nt':
        command += ['--icon', str(ROOT / 'packaging' / 'ToMesh.ico')]
        command += ['--version-file', str(ROOT / 'packaging' / 'windows_version.txt')]
    command.append(str(ROOT / 'ToMeshDesktop.py'))
    subprocess.run(command, cwd=ROOT, check=True)
    suffix = '.exe' if os.name == 'nt' else ''
    executable = args.dist_dir.resolve() / f'ToMesh{suffix}'
    if not executable.is_file():
        raise RuntimeError(f'PyInstaller did not produce {executable}')
    print(f'Native desktop artifact: {executable} ({executable.stat().st_size:,} bytes)', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
