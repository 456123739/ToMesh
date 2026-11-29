#!/usr/bin/env python3
"""Cross-check ToMesh's cube math against TaCZ 1.2.0 compiled bytecode.

Compiles the actual TaCZ BedrockCubeBox / BedrockCubePerFace / BedrockPart
classes (from the workspace's decompiled class dir) against minimal MC stubs,
then compares their polygon arrays with tomesh.geometry.cube_faces.
This validates box UV, per-face UV (including TaCZ's east/west + up/down
swap), mirror, inflate and cube rotation/pivot. No Minecraft is launched.
"""
from __future__ import annotations
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TACZ = ROOT.parent
sys.path.insert(0, str(TACZ))
from tomesh.geometry import cube_faces  # noqa: E402
from tomesh.model import parse_geometry  # noqa: E402

JDK = Path(os.environ.get('TOMesh_JDK', '/home/admin/NS/tools/jdk-17.0.20.1+1'))
TACZ_CLASSES = Path(os.environ.get('TACZ_CLASSES', '/tmp/tacz120/all'))
CACHE = Path(os.environ.get('TOMesh_GRADLE_CACHE', '/home/admin/NS/.gradle-fix/caches/modules-2'))


def dep(name, version):
    found = sorted(CACHE.glob(f'**/{name}/{version}/**/{name}-{version}.jar'))
    if not found:
        raise SystemExit(f'missing {name}:{version} under {CACHE}')
    return found[0]


def run_probe():
    jars = [dep('joml', '1.10.5'), dep('gson', '2.10'), dep('fastutil', '8.5.9')]
    cp = os.pathsep.join([str(TACZ_CLASSES)] + [str(j) for j in jars])
    out = ROOT / 'tacz_cube' / 'classes'
    out.mkdir(parents=True, exist_ok=True)
    sources = sorted(ROOT.glob('tacz_cube/stubs/**/*.java')) + sorted(ROOT.glob('tacz_cube/java/*.java'))
    subprocess.run([str(JDK/'bin/javac'), '--release', '17', '-encoding', 'UTF-8',
                    '-cp', cp, '-d', str(out)] + [str(p) for p in sources], check=True)
    text = subprocess.run([str(JDK/'bin/java'), '-cp', os.pathsep.join([str(out), cp]),
                           'TaczCubeProbe'], check=True, stdout=subprocess.PIPE, text=True).stdout
    cubes, cur = {}, None
    for line in text.splitlines():
        if line.startswith('CUBE '):
            cur = line[5:]; cubes[cur] = []
        elif line.startswith('POLY '):
            p = line.split()
            cubes[cur].append({'normal': [float(p[3]), float(p[4]), float(p[5])], 'vertices': []})
        elif line.startswith('V '):
            p = line.split()
            cubes[cur][-1]['vertices'].append([float(x) for x in p[1:]])
    return cubes


def model(cube, pivot=(0, 0, 0), tex=128):
    doc = {'minecraft:geometry': [{
        'description': {'texture_width': tex, 'texture_height': tex},
        'bones': [{'name': 'b', 'pivot': list(pivot), 'cubes': [cube]}],
    }]}
    info = parse_geometry(doc)
    return info, info['by_name']['b']


def compare(label, cube, java, scale=16.0, pivot=(0, 0, 0), tex=128):
    info, bone = model(cube, pivot, tex)
    py = cube_faces(cube, bone, tex, tex)
    if len(py) != len(java):
        raise SystemExit(f'{label}: face count {len(py)} != {len(java)}')
    max_pos = max_uv = max_n = 0.0
    for f, j in zip(py, java):
        for a, v in zip(f['local'], j['vertices']):
            for i in range(3):
                max_pos = max(max_pos, abs(a[i] / scale - v[i]))
        for a, v in zip(f['uvs'], j['vertices']):
            max_uv = max(max_uv, abs(a[0] - v[3]), abs(a[1] - v[4]))
        for i in range(3):
            max_n = max(max_n, abs(f['normal'][i] - j['normal'][i]))
    ok = max_pos < 1e-6 and max_uv < 1e-6 and max_n < 1e-6
    print(f'{"PASS" if ok else "FAIL"} {label}: pos={max_pos:.3g} blocks uv={max_uv:.3g} normal={max_n:.3g}')
    return ok


def main():
    cubes = run_probe()
    unit = {'origin': [0, 0, 0], 'size': [2, 3, 4], 'uv': [0, 0], 'inflate': 0.25}
    ok = True
    ok &= compare('box', dict(unit), cubes['box'], scale=1.0, tex=64)
    ok &= compare('box_mirror', dict(unit, mirror=True), cubes['box_mirror'], scale=1.0, tex=64)
    face = {'origin': [0, 0, 0], 'size': [2, 3, 4], 'inflate': 0.25, 'uv': {
        'east': {'uv': [0, 0], 'uv_size': [2, 2]},
        'west': {'uv': [8, 0], 'uv_size': [2, 2]},
        'up': {'uv': [0, 4], 'uv_size': [2, 2]},
        'down': {'uv': [8, 8], 'uv_size': [2, 2]},
        'north': {'uv': [4, 0], 'uv_size': [2, 2]},
        'south': {'uv': [4, 4], 'uv_size': [2, 2]},
    }}
    ok &= compare('face_uv', face, cubes['face'], scale=1.0, tex=64)
    rotated = {'origin': [-0.25, 0.94073, 3.93205], 'size': [0.5, 0.125, 0.5],
               'pivot': [0, 5.84161, 0.16073], 'rotation': [45, 0, 0], 'uv': [0, 0]}
    ok &= compare('rotated_45x', rotated, cubes['rotated'],
                  pivot=(0, 6.88987, 3.91707))
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
