#!/usr/bin/env python3
"""Compare a converted geo's poly_mesh with the pinned TML 0.1.8 constructor.

Runs the original-source probe and the official-JAR probe, checks that both
CPU array dumps agree exactly, then compares them with ToMesh's independent
Python float32 baker. Usage:
    python3 tacz/verification/compare_geo.py OUT.geo.json
"""
from __future__ import annotations
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TACZ = ROOT.parent
sys.path.insert(0, str(TACZ))
from tomesh.geometry import bake_mesh  # noqa: E402
from tomesh.jsonio import loads  # noqa: E402
from tomesh.model import parse_geometry  # noqa: E402


def run(input_path: Path, mode: str) -> dict:
    out = ROOT / 'results' / f'compare.{mode}.json'
    out.unlink(missing_ok=True)
    subprocess.run([sys.executable, str(ROOT / 'run_probe.py'), str(input_path),
                    '--mode', mode, '--output', str(out)], check=True,
                   stdout=subprocess.DEVNULL)
    return json.loads(out.read_text())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('geo', type=Path)
    ap.add_argument('--tolerance', type=float, default=2e-6)
    args = ap.parse_args()
    info = parse_geometry(loads(args.geo.read_bytes()), str(args.geo))
    source = run(args.geo, 'source')
    official = run(args.geo, 'official-jar')
    a = source['bones']; b = official['bones']
    if a != b:
        print('FAIL source vs official arrays differ')
        return 1
    print(f'PASS source == official ({len(a)} bone(s))')
    max_err = 0.0; count = 0; failures = []
    by_name = {x['name']: x for x in a if x.get('registeredByPolyMeshModel')}
    for name, mesh in by_name.items():
        bone = info['by_name'].get(name)
        if bone is None or bone.get('poly_mesh') is None:
            failures.append(f'{name}: missing in Python model'); continue
        py = bake_mesh(bone['poly_mesh'], bone.get('pivot', [0, 0, 0]),
                       info['texture_width'], info['texture_height'])
        jv = mesh['vertices']
        if len(py) != len(jv):
            failures.append(f'{name}: vertex count {len(py)} != {len(jv)}'); continue
        for i, (p, j) in enumerate(zip(py, jv)):
            values = p['pos'] + p['uv'] + p['normal']
            for k, (x, y) in enumerate(zip(values, j)):
                err = abs(x - float(y)); count += 1
                if err > max_err:
                    max_err = err
                if err > args.tolerance:
                    failures.append(f'{name}[{i}][{k}] {x} != {y} (err {err})')
                    break
    print(f'Python bake vs pinned Java constructor: {count} values, max abs error {max_err:.3g}')
    if failures:
        print('FAIL')
        for f in failures[:10]:
            print(' ', f)
        return 1
    print('PASS within tolerance')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
