#!/usr/bin/env python3
"""Independent GUI acceptance drive for a built ToMesh executable.

This is deliberately outside the application: it starts the real exe under an
X display, finds the real top-level window, sends XTest mouse events to the
primary button, and checks the batch report and installed ZIPs on disk.
"""
from __future__ import annotations
import argparse, ctypes, json, os, re, subprocess, sys, time
from pathlib import Path
from PIL import ImageGrab

X11 = ctypes.CDLL('libX11.so.6')
XTST = ctypes.CDLL('libXtst.so.6')
X11.XOpenDisplay.restype = ctypes.c_void_p
X11.XOpenDisplay.argtypes = [ctypes.c_char_p]
X11.XFlush.argtypes = [ctypes.c_void_p]
XTST.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
XTST.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]

def find_window(display: str):
    out = subprocess.run(['xwininfo', '-display', display, '-root', '-tree'], capture_output=True, text=True, timeout=10)
    for line in out.stdout.splitlines():
        if 'ToMesh' in line and '0x' in line:
            m = re.search(r'(0x[0-9a-f]+)', line)
            if m:
                return m.group(1)
    return None

def window_box(display: str, wid: str):
    out = subprocess.run(['xwininfo', '-display', display, '-id', wid], capture_output=True, text=True, timeout=10)
    def field(label):
        m = re.search(rf'{re.escape(label)}:\s*(-?\d+)', out.stdout)
        return int(m.group(1)) if m else None
    x, y = field('Absolute upper-left X'), field('Absolute upper-left Y')
    w, h = field('Width'), field('Height')
    if None in (x, y, w, h):
        raise RuntimeError('cannot parse xwininfo:\n' + out.stdout)
    return x, y, w, h

def click(display: str, x: int, y: int):
    d = X11.XOpenDisplay(display.encode())
    if not d:
        raise RuntimeError('XOpenDisplay failed')
    XTST.XTestFakeMotionEvent(d, -1, x, y, 0)
    XTST.XTestFakeButtonEvent(d, 1, 1, 0)
    XTST.XTestFakeButtonEvent(d, 1, 0, 0)
    X11.XFlush(d)
    # No XCloseDisplay binding needed for this short-lived verifier.

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--exe', type=Path, required=True)
    ap.add_argument('--root', type=Path, required=True)
    ap.add_argument('--display', default=':99')
    ap.add_argument('--timeout', type=float, default=180)
    ap.add_argument('--single', action='store_true', help='click the single-pack entry first')
    args = ap.parse_args(argv)
    root = args.root.resolve(); root.mkdir(parents=True, exist_ok=True)
    shots = root / 'external-test'; shots.mkdir(exist_ok=True)
    env = dict(os.environ, DISPLAY=args.display, HOME=str(root), TMPDIR=str(root / 'tmp'))
    (root / 'tmp').mkdir(exist_ok=True)
    started_at = time.time() - 2
    proc = subprocess.Popen([str(args.exe.resolve())], cwd=root, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 40
        wid = None
        while time.time() < deadline:
            wid = find_window(args.display)
            if wid:
                break
            time.sleep(0.25)
        if not wid:
            raise RuntimeError('ToMesh window did not appear')
        time.sleep(1.0)
        x, y, w, h = window_box(args.display, wid)
        ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(shots / 'before-click.png')
        if args.single:
            # Batch header's secondary entry: single-pack mode.
            click(args.display, x + 1045, y + 203)
            time.sleep(0.8)
            ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(shots / 'single-mode.png')
        # Primary button is at a stable layout position (window-relative 158,385).
        click(args.display, x + 158, y + 385)
        deadline = time.time() + args.timeout
        report = None
        report_path = None
        while time.time() < deadline:
            if args.single:
                reports = sorted((root / 'ToMesh-output').glob('*/report.json'),
                                 key=lambda p: p.stat().st_mtime)
                reports = [p for p in reports if p.stat().st_mtime >= started_at]
            else:
                reports = sorted((root / 'ToMesh-output').glob('全部枪包-*/batch-report.json'),
                                 key=lambda p: p.stat().st_mtime)
                reports = [p for p in reports if p.stat().st_mtime >= started_at]
            if reports:
                report_path = reports[-1]
                try:
                    report = json.loads(report_path.read_text(encoding='utf-8'))
                except (OSError, json.JSONDecodeError):
                    report = None
                if report:
                    if args.single and report.get('installation'):
                        break
                    if not args.single and report.get('processed_packs') == report.get('total_packs'):
                        break
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        time.sleep(1.2)
        ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(shots / 'after-click.png')
        if not report:
            raise RuntimeError('report not produced')
        if args.single:
            installed = [Path(report['installation']['installed_zip'])] if report.get('installation') else []
            total = 1
            converted = int(report.get('converted_guns') or 0)
        else:
            installed = []
            for item in report.get('results', []):
                z = item.get('installed_zip')
                if z:
                    installed.append(Path(z))
            total = report.get('total_packs')
            converted = report.get('converted_guns')
        if not report.get('ok'):
            raise RuntimeError('report not ok: ' + json.dumps(report, ensure_ascii=False)[:1000])
        if not installed or not all(p.is_file() for p in installed):
            raise RuntimeError(f'expected installed ZIPs, got {installed}')
        print(json.dumps({'ok': True, 'window': [x, y, w, h], 'report': str(report_path),
                          'total': total, 'converted': converted,
                          'installed': [str(p) for p in installed],
                          'screenshots': [str(shots / 'before-click.png'), str(shots / 'after-click.png')]},
                         ensure_ascii=False, indent=2))
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        err = proc.stderr.read() if proc.stderr else ''
        if err:
            print(err[-2000:], file=sys.stderr)

if __name__ == '__main__':
    raise SystemExit(main())
