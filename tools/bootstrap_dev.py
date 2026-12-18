#!/usr/bin/env python3
"""Create the local build venv and install pinned dev dependencies.

Usage: python3 tools/bootstrap_dev.py [--test]
"""
from __future__ import annotations
import argparse
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / 'packaging' / '.venv'


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--test', action='store_true', help='run unit tests after install')
    args = ap.parse_args()
    python = VENV / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    if not python.is_file():
        print(f'creating {VENV}')
        venv.EnvBuilder(with_pip=True).create(VENV)
    cmd = [str(python), '-m', 'pip', 'install', '--disable-pip-version-check',
           '-r', str(ROOT / 'packaging' / 'requirements.txt')]
    subprocess.run(cmd, check=True)
    if args.test:
        subprocess.run([str(python), '-m', 'unittest', 'discover', '-s', 'tests', '-q'], cwd=ROOT, check=True)
        subprocess.run([str(python), '-m', 'unittest', 'discover', '-s', 'packaging', '-p', 'test_*.py', '-q'],
                       cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
