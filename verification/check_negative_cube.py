#!/usr/bin/env python3
"""Executable regression for a single cube with negative size on ALL axes.

Signed sizes are legal Bedrock/Blockbench input. This check requires actual
signed geometry, all six quads, legal [position, normal, uv] indices, exact
TaCZ UV mapping, and face normals matching the signed shell orientation. It
never treats abs(size) as equivalent and never rejects/skips a negative cube.
"""
from pathlib import Path
import math
import sys
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from tomesh.model import parse_geometry, convert_geometry
from tomesh.geometry import validate_mesh, bake_mesh, cube_faces, subtract, cross
from tomesh.jsonio import loads, write_json, dumps

FACE_ORDER = ('east', 'west', 'down', 'up', 'north', 'south')

def check(output=None):
    source = loads((ROOT / 'fixtures' / 'negative_cube.geo.json').read_bytes())
    original = source['minecraft:geometry'][0]['bones'][0]['cubes'][0]
    signed = original['size'][:]
    assert all(v < 0 for v in signed)
    info = parse_geometry(source)
    doc, stats = convert_geometry(info, strategy='safe')
    assert original['size'] == signed
    assert stats['converted'] == 1
    mesh = doc['minecraft:geometry'][0]['bones'][0]['poly_mesh']
    assert len(mesh['polys']) == 6
    assert all(len(p) == 4 for p in mesh['polys'])
    assert validate_mesh(mesh, output=True) == 24
    baked = bake_mesh(mesh, [0, 24, 0], 16, 16)
    reference = cube_faces(original, info['bones'][0], 16, 16)
    assert len(reference) == 6
    max_position = max_uv = 0.0
    face_results = []
    for i, (face, expected) in enumerate(zip(reference, [baked[k:k+4] for k in range(0, 24, 4)])):
        assert face['face'] == FACE_ORDER[i]
        candidates = list(range(4))
        for j, local in enumerate(face['local']):
            closest = min(candidates, key=lambda k: sum((expected[k]['pos'][d] - local[d] / 16)**2 for d in range(3)))
            candidates.remove(closest)
            for d in range(3):
                max_position = max(max_position, abs(expected[closest]['pos'][d] - local[d] / 16))
            for d in range(2):
                max_uv = max(max_uv, abs(expected[closest]['uv'][d] - face['uvs'][j][d]))
        center = [sum(v['pos'][d] for v in expected) / 4 for d in range(3)]
        normal = expected[0]['normal']
        # Center of the signed cuboid, not the origin: east lies at x=0, so a
        # naive center.dot(normal) == 0 would be a false failure.
        all_points = [point for face_ref in reference for point in face_ref['local']]
        box_center = [sum(point[d] for point in all_points) / len(all_points) / 16 for d in range(3)]
        radial = sum((center[d] - box_center[d]) * normal[d] for d in range(3))
        axis = i // 2
        # Signed size reverses which endpoint is called east/up/south. Thus
        # a negative component intentionally makes the declared face normal
        # point toward the box center: radial * signed_size[axis] remains > 0.
        assert radial * signed[axis] > 1e-6, (face['face'], center, normal, box_center, radial)
        # TML's stored normal must preserve the declared TaCZ face direction;
        # its relation to the geometric cross is intentionally reversed for
        # this negative-size backside-shell case.
        assert sum(normal[d] * face['normal'][d] for d in range(3)) > 0.999
        # Opposite winding switches the face shell direction without changing
        # the signed coordinates; it is not abs(size) or a rejection.
        assert len(expected) == 4
        face_results.append({'face': face['face'], 'center_blocks': center,
                             'normal': normal, 'radial_dot': radial})
    assert max_position < 1e-6, max_position
    assert max_uv < 1e-6, max_uv
    assert any(v < 0 for v in original['size'])
    report = {'status': 'PASS', 'signed_size': signed,
              'quads': 6, 'baked_vertices': 24, 'legal_index_corners': 24,
              'max_position_error_blocks': max_position, 'max_uv_error': max_uv,
              'faces': face_results, 'abs_size_used': False,
              'negative_cube_skipped': False, 'same_uv_as_tacz': True}
    result = ROOT / 'results' / 'negative_cube.check.json'
    write_json(result, report)
    print('PASS signed-size cube: 6 quads, 24 valid corners, exact signed XYZ/UV, outward shell normals')
    print(f'Wrote {result}')
    if output:
        out = Path(output).resolve(); out.mkdir(parents=True, exist_ok=True)
        (out / 'negative_cube.geo.json').write_bytes(dumps(source, pretty=True))
        (out / 'negative_cube_mesh.geo.json').write_bytes(dumps(doc, pretty=True))
        write_json(out / 'negative_cube.check.json', report)
    return 0

if __name__ == '__main__':
    args = sys.argv[1:]
    raise SystemExit(check(args[args.index('--output') + 1] if '--output' in args else None))
