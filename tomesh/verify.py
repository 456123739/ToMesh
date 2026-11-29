"""Offline verification: structure, byte identity, and cube/mesh geometry A/B."""
from __future__ import annotations
import hashlib
import math
import zipfile
from collections import Counter
from pathlib import Path

from .geometry import (bake_mesh, compact_float, cross, cube_faces, f32,
                       subtract, unit, validate_mesh)
from .jsonio import ConversionError, digest, loads
from .model import Pack, load_pack, parse_geometry, protected_bones


def sha256_file(path: Path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def verify_zip(zip_path: Path, report: dict):
    checks = []
    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})
        return ok
    if not zip_path.exists():
        check('zip exists', False, str(zip_path)); return checks
    try:
        with zipfile.ZipFile(zip_path) as zf:
            bad = zf.testzip()
            check('zip CRC', bad is None, bad or '')
            names = set(zf.namelist())
            check('gunpack.meta.json at root', 'gunpack.meta.json' in names)
            check('assets/ present', any(n.startswith('assets/') for n in names))
    except zipfile.BadZipFile as exc:
        check('zip readable', False, str(exc))
    return checks


def _face_key(face):
    return tuple(sorted(tuple(round(float(x), 5) for x in p) for p in face))


def compare_bone(info, bone, converted_mesh, original_mesh=None):
    """Compare output TML bake with TaCZ cube bake for one bone.

    Existing poly_mesh data is currently reported structurally rather than
    geometry-compared, because it has no independent TaCZ cube reference.
    """
    if original_mesh is not None:
        return {'ok': True, 'skipped': 'existing poly_mesh (structural check only)'}
    tw, th = info['texture_width'], info['texture_height']
    pivot = [f32(x) for x in bone.get('pivot', [0, 0, 0])]
    ref = []
    for cube in bone.get('cubes', []) or []:
        for face in cube_faces(cube, bone, tw, th):
            ref.append({
                'local': [[f32(x / 16.0) for x in p] for p in face['local']],
                'uv': [[f32(u), f32(v)] for u, v in face['uvs']],
                'normal': unit(face['normal']),
                'face': face['face'],
            })
    baked = bake_mesh(converted_mesh, pivot, tw, th)
    polys, cursor = [], 0
    for poly in converted_mesh['polys']:
        count = 4 if len(poly) == 3 else len(poly)
        polys.append(baked[cursor:cursor+count]); cursor += count
    if len(polys) != len(ref):
        return {'ok': False, 'error': f'face count {len(polys)} != reference {len(ref)}',
                'ref_faces': len(ref), 'out_faces': len(polys)}
    max_pos = max_uv = 0.0
    min_dot = 1.0
    for r, o in zip(ref, polys):
        if len(o) != 4:
            return {'ok': False, 'error': f'non-quad baked polygon ({len(o)})'}
        avail = list(range(4)); pairs = []
        for rv in r['local']:
            j = min(avail, key=lambda k: sum((rv[d]-o[k]['pos'][d])**2 for d in range(3)))
            avail.remove(j); pairs.append((rv, j))
        for rv, j in pairs:
            d = math.sqrt(sum((rv[k]-o[j]['pos'][k])**2 for k in range(3)))
            max_pos = max(max_pos, d)
        for idx, (rv, j) in enumerate(pairs):
            ru = r['uv'][idx]
            ou = o[j]['uv']
            max_uv = max(max_uv, abs(ru[0]-ou[0]), abs(ru[1]-ou[1]))
        dot = sum(r['normal'][k]*o[0]['normal'][k] for k in range(3))
        min_dot = min(min_dot, abs(dot))
    return {'ok': max_pos < 2e-6 and max_uv < 2e-6 and min_dot > 0.999,
            'max_position_error_blocks': max_pos, 'max_uv_error': max_uv,
            'min_normal_abs_dot': min_dot, 'ref_faces': len(ref), 'out_faces': len(polys)}


def verify_conversion(source_pack: Pack, out_pack: Pack, audits, converted: dict):
    """converted: {display_id: {'old_model': id, 'new_model': id, 'stats': ...}}"""
    checks = []
    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})
        return checks[-1]
    # Byte identity of everything not intentionally modified.
    modified = set()
    for display_id, c in converted.items():
        modified.add(c['display_rel'])
        modified.add(c['new_geo_rel'])
    for data in source_pack.root.rglob('*'):
        if not data.is_file():
            continue
        r = data.relative_to(source_pack.root).as_posix()
        if r in modified:
            continue
        out = out_pack.root / r
        if not out.exists():
            check(f'unchanged file present: {r}', False); continue
        if sha256_file(data) != sha256_file(out):
            check(f'unchanged bytes: {r}', False, 'hash mismatch')
    check('unmodified files byte-identical', all(c['ok'] for c in checks if c['name'].startswith('unchanged')))
    for a in audits:
        display_id = a['display_id']
        c = converted.get(display_id)
        if not c:
            continue
        out_geo_path = out_pack.geo_path(c['new_model'])
        if not out_geo_path.exists():
            check(f'{display_id}: output geo exists', False, str(out_geo_path)); continue
        out_info = parse_geometry(out_pack.read_json(out_geo_path), str(out_geo_path))
        src_geo_path = source_pack.geo_path(c['old_model'])
        src_info = parse_geometry(source_pack.read_json(src_geo_path), str(src_geo_path))
        # Bone identity and pivots/hierarchy must be untouched.
        src_bones = {b['name']: b for b in src_info['bones']}
        out_bones = {b['name']: b for b in out_info['bones']}
        if set(src_bones) != set(out_bones):
            check(f'{display_id}: bone names preserved', False,
                  f'missing={set(src_bones)-set(out_bones)} extra={set(out_bones)-set(src_bones)}')
        else:
            bad = []
            for name, sb in src_bones.items():
                ob = out_bones[name]
                for key in ('parent', 'pivot', 'rotation', 'mirror'):
                    if sb.get(key) != ob.get(key):
                        bad.append(f'{name}.{key}')
            check(f'{display_id}: bone names/pivots/hierarchy preserved', not bad, ','.join(bad))
        # Conversion-specific checks.
        converted_bones = {r['name'] for r in a['rows'] if r['name'] in (c.get('stats') or {}).get('converted_bones', [])}
        hand_bones = {r['name'] for r in a['rows'] if r['protected']}
        for name in converted_bones:
            ob = out_bones.get(name)
            if not ob:
                continue
            mesh = ob.get('poly_mesh')
            check(f'{display_id}/{name}: one poly_mesh object', isinstance(mesh, dict) and not isinstance(mesh, list))
            check(f'{display_id}/{name}: cubes removed', not ob.get('cubes'))
            if isinstance(mesh, dict):
                try:
                    validate_mesh(mesh, output=True)
                    check(f'{display_id}/{name}: mesh schema', True)
                except ConversionError as exc:
                    check(f'{display_id}/{name}: mesh schema', False, str(exc))
                check(f'{display_id}/{name}: normalized_uvs', mesh.get('normalized_uvs') is True)
                uv_bad = [(i, uv) for i, uv in enumerate(mesh.get('uvs', []))
                          if not (-1e-7 <= float(uv[0]) <= 1+1e-7 and -1e-7 <= float(uv[1]) <= 1+1e-7)]
                check(f'{display_id}/{name}: UV range', not uv_bad, str(uv_bad[:3]))
                deg = 0
                for poly in mesh.get('polys', []):
                    if len(poly) not in (3, 4):
                        check(f'{display_id}/{name}: only triangles/quads', False); break
                    pts = [mesh['positions'][p[0]] for p in poly]
                    n = cross(subtract(pts[1], pts[0]), subtract(pts[2], pts[0]))
                    if sum(x*x for x in n) < 1e-18:
                        deg += 1
                check(f'{display_id}/{name}: no degenerate faces', deg == 0, f'{deg} degenerate')
                cmp = compare_bone(src_info, src_bones[name], mesh, src_bones[name].get('poly_mesh'))
                check(f'{display_id}/{name}: geometry matches TaCZ cube bake', cmp['ok'],
                      f"pos={cmp.get('max_position_error_blocks')} uv={cmp.get('max_uv_error')} "
                      f"dot={cmp.get('min_normal_abs_dot')} ref={cmp.get('ref_faces')} out={cmp.get('out_faces')}")
        for name in hand_bones:
            ob = out_bones.get(name)
            if not ob:
                continue
            src_has_cubes = bool(src_bones.get(name, {}).get('cubes'))
            if src_has_cubes:
                check(f'{display_id}/{name}: hand remains cuboid',
                      bool(ob.get('cubes')) and ob.get('poly_mesh') is None)
            else:
                check(f'{display_id}/{name}: hand has no poly_mesh', ob.get('poly_mesh') is None)
        # Display JSON routing.
        disp = out_pack.read_json(out_pack.path_for(display_id, 'display/guns', '.json'))
        check(f'{display_id}: model_type=mesh', disp.get('model_type') == 'mesh')
        check(f'{display_id}: display model points to new geo', disp.get('model') == c['new_model'])
        check(f'{display_id}: texture field unchanged', disp.get('texture') == a['texture_id'])
        check(f'{display_id}: animation field unchanged', disp.get('animation') == a['animation_id'])
        if a.get('texture_path'):
            sp = source_pack.root / a['texture_path']; op = out_pack.root / a['texture_path']
            check(f'{display_id}: texture bytes unchanged',
                  sp.exists() and op.exists() and sha256_file(sp) == sha256_file(op))
        if a.get('animation_path'):
            sp = source_pack.root / a['animation_path']; op = out_pack.root / a['animation_path']
            check(f'{display_id}: animation bytes unchanged',
                  sp.exists() and op.exists() and sha256_file(sp) == sha256_file(op))
    return checks
