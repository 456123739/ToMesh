"""Offline verification: structure, byte identity, and cube/mesh geometry A/B."""
from __future__ import annotations
import hashlib
import math
import zipfile
from collections import OrderedDict
from collections import Counter
from pathlib import Path

from .geometry import (bake_mesh, compact_float, cross, cube_faces, f32,
                       subtract, triangulate, unit, validate_mesh)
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
            name_list = zf.namelist()
            names = set(name_list)
            duplicates = sorted(name for name, count in Counter(name_list).items() if count > 1)
            check('zip entry names unique', not duplicates, ','.join(duplicates[:8]))
            check('gunpack.meta.json at root', 'gunpack.meta.json' in names)
            check('assets/ present', any(n.startswith('assets/') for n in names))
    except zipfile.BadZipFile as exc:
        check('zip readable', False, str(exc))
    return checks


def _face_key(face):
    return tuple(sorted(tuple(round(float(x), 5) for x in p) for p in face))


def _group_baked(mesh, pivot, tw, th):
    baked = bake_mesh(mesh, pivot, tw, th, allow_ngons=True)
    groups, cursor = [], 0
    for poly in mesh['polys']:
        count = 4 if len(poly) == 3 else len(poly)
        verts = baked[cursor:cursor+count]; cursor += count
        if len(poly) == 3:
            verts = verts[:3]
        if len(verts) <= 4:
            groups.append(verts)
            continue
        # Existing n-gons are triangulated by the converter before output;
        # do the same ear-clipping here so reference/output group counts match.
        pts = [v['pos'] for v in verts]
        for tri in triangulate(pts):
            groups.append([verts[i] for i in tri])
    return groups


def _compare_group_lists(ref, out, label, *, normal_sign=1):
    if len(ref) != len(out):
        return {'ok': False, 'error': f'{label}: face count {len(out)} != reference {len(ref)}',
                'ref_faces': len(ref), 'out_faces': len(out)}
    max_pos = max_uv = 0.0
    min_dot = 1.0
    min_oriented_dot = 1.0
    for r, o in zip(ref, out):
        if len(r) != len(o):
            return {'ok': False, 'error': f'{label}: corner count mismatch'}
        avail = list(range(len(o))); pairs = []
        for rv in r:
            j = min(avail, key=lambda k: sum((rv['pos'][d]-o[k]['pos'][d])**2 for d in range(3)))
            avail.remove(j); pairs.append((rv, j))
        for rv, j in pairs:
            d = math.sqrt(sum((rv['pos'][k]-o[j]['pos'][k])**2 for k in range(3)))
            max_pos = max(max_pos, d)
            max_uv = max(max_uv, abs(rv['uv'][0]-o[j]['uv'][0]), abs(rv['uv'][1]-o[j]['uv'][1]))
        dot = sum(r[0]['normal'][k]*o[0]['normal'][k] for k in range(3))
        min_dot = min(min_dot, dot)
        if normal_sign is not None:
            min_oriented_dot = min(min_oriented_dot, normal_sign * dot)
    normal_ok = normal_sign is None or min_oriented_dot > 0.999
    return {'ok': max_pos < 2e-6 and max_uv < 2e-6 and normal_ok,
            'max_position_error_blocks': max_pos, 'max_uv_error': max_uv,
            'min_normal_signed_dot': min_dot,
            'min_normal_oriented_dot': min_oriented_dot if normal_sign is not None else None,
            'normal_check_applied': normal_sign is not None,
            'ref_faces': len(ref), 'out_faces': len(out)}


def compare_bone(info, bone, converted_mesh, original_mesh=None, *, normal_sign=1):
    """Compare output TML bake with TaCZ cube bake for one bone.

    For mixed bones, the original poly_mesh is compared first, then cube faces.
    Signed normals are required; abs(dot) previously let an inverted VBO normal
    pass silently.
    """
    tw, th = info['texture_width'], info['texture_height']
    pivot = [f32(x) for x in bone.get('pivot', [0, 0, 0])]
    out_groups = _group_baked(converted_mesh, pivot, tw, th)
    cursor = 0
    result = {'ok': True, 'max_position_error_blocks': 0.0, 'max_uv_error': 0.0,
              'min_normal_signed_dot': 1.0, 'min_normal_oriented_dot': 1.0,
              'normal_sign': normal_sign, 'ref_faces': 0, 'out_faces': len(out_groups),
              'checked_existing_mesh': False}
    if original_mesh is not None:
        orig_groups = _group_baked(original_mesh, pivot, tw, th)
        part = _compare_group_lists(orig_groups, out_groups[:len(orig_groups)],
                                    'existing mesh', normal_sign=1)
        result['checked_existing_mesh'] = True
        result['ref_faces'] += len(orig_groups)
        if not part['ok']:
            return part
        result['max_position_error_blocks'] = max(result['max_position_error_blocks'],
                                                  part['max_position_error_blocks'])
        result['max_uv_error'] = max(result['max_uv_error'], part['max_uv_error'])
        result['min_normal_signed_dot'] = min(result['min_normal_signed_dot'],
                                              part['min_normal_signed_dot'])
        if part.get('min_normal_oriented_dot') is not None:
            result['min_normal_oriented_dot'] = min(result['min_normal_oriented_dot'],
                                                    part['min_normal_oriented_dot'])
        cursor = len(orig_groups)
    ref = []
    for cube in bone.get('cubes', []) or []:
        for face in cube_faces(cube, bone, tw, th):
            ref.append([{'pos': [f32(x / 16.0) for x in p], 'uv': [f32(u), f32(v)],
                         'normal': unit(face['normal'])} for p, (u, v) in zip(face['local'], face['uvs'])])
    part = _compare_group_lists(ref, out_groups[cursor:], 'cube', normal_sign=normal_sign)
    result['ref_faces'] += len(ref)
    if not part['ok']:
        return part
    result['max_position_error_blocks'] = max(result['max_position_error_blocks'],
                                              part['max_position_error_blocks'])
    result['max_uv_error'] = max(result['max_uv_error'], part['max_uv_error'])
    result['min_normal_signed_dot'] = min(result['min_normal_signed_dot'],
                                          part['min_normal_signed_dot'])
    if part.get('min_normal_oriented_dot') is not None:
        result['min_normal_oriented_dot'] = min(result['min_normal_oriented_dot'],
                                                part['min_normal_oriented_dot'])
    result['ok'] = (result['max_position_error_blocks'] < 2e-6 and
                    result['max_uv_error'] < 2e-6 and
                    result['min_normal_oriented_dot'] > 0.999)
    return result


def verify_staged_conversion(source_pack: Pack, audits, converted: dict):
    """Fast structural verification before/without rematerializing output ZIP.

    Worker conversion already calls validate_mesh. This pass checks the staged
    document, bone routing/protection, display routing, and source geometry
    identity. It intentionally skips full cube bake and untouched-file hashes;
    ``verify_conversion(..., strict=True)`` remains the opt-in forensic mode.
    """
    checks = []
    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})
    audit_by_display = {a.get('display_id'): a for a in audits}
    parsed_stages = OrderedDict()
    for display_id, c in converted.items():
        stage = Path(c.get('stage_geo', ''))
        if not stage.is_file() or stage.stat().st_size == 0:
            check(f'{display_id}: staged geo exists', False, str(stage))
            continue
        try:
            stage_key = str(stage)
            out_info = parsed_stages.get(stage_key)
            if out_info is None:
                out_info = parse_geometry(loads(stage.read_bytes()), str(stage))
                parsed_stages[stage_key] = out_info
                parsed_stages.move_to_end(stage_key)
                while len(parsed_stages) > 8:
                    parsed_stages.popitem(last=False)
            else:
                parsed_stages.move_to_end(stage_key)
        except Exception as exc:
            check(f'{display_id}: staged geo schema', False, str(exc))
            continue
        source_meta = c.get('source_bones')
        if source_meta is None:
            src_info = source_pack.load_geometry_info(c['old_model'])
            src_bones = {b['name']: b for b in src_info['bones']}
        else:
            src_bones = source_meta
        out_bones = {b['name']: b for b in out_info['bones']}
        source_names = list(src_bones)
        output_names = list(out_bones)
        check(f'{display_id}: bone names/order preserved',
              source_names == output_names,
              f'source_order={source_names[:8]} output_order={output_names[:8]}')
        bad_transform = []
        for name, source_bone in src_bones.items():
            target = out_bones.get(name)
            if not target:
                continue
            for key in ('parent', 'pivot', 'rotation', 'mirror'):
                if source_bone.get(key) != target.get(key):
                    bad_transform.append(f'{name}.{key}')
        check(f'{display_id}: bone transforms preserved', not bad_transform, ','.join(bad_transform[:8]))
        stats = c.get('stats') or {}
        converted_names = set(stats.get('converted_bones') or [])
        geometry_checks = c.get('geometry_checks') or []
        check(f'{display_id}: worker geometry quality',
              len(geometry_checks) == len(converted_names) and bool(converted_names) and
              all(item.get('ok') for item in geometry_checks),
              f'{len(geometry_checks)}/{len(converted_names)} converted bones checked before staging')
        audit = audit_by_display.get(display_id) or {}
        protected = set(audit.get('protected') or [])
        special = set(audit.get('special') or [])
        check(f'{display_id}: stats.converted > 0', stats.get('converted', 0) > 0)
        check(f'{display_id}: one mesh per converted bone',
              all(isinstance(out_bones.get(name, {}).get('poly_mesh'), dict) and
                  not out_bones.get(name, {}).get('cubes') for name in converted_names),
              ','.join(sorted(converted_names)))
        for name in converted_names:
            mesh = out_bones.get(name, {}).get('poly_mesh')
            if not isinstance(mesh, dict):
                continue
            try:
                validate_mesh(mesh, output=True)
                schema_ok = True
                detail = ''
            except ConversionError as exc:
                schema_ok = False; detail = str(exc)
            check(f'{display_id}/{name}: mesh schema', schema_ok, detail)
            check(f'{display_id}/{name}: normalized UVs', mesh.get('normalized_uvs') is True)
            # TaCZ's cube UVs can include the inclusive right/bottom edge
            # (e.g. 129/128 on a 128px texture). TML stores normalized UVs and
            # GL repeats them, so a one-texel overshoot is valid; reject only
            # clearly malformed values.
            uv_bad = [uv for uv in mesh.get('uvs', [])
                      if not (-0.02 <= float(uv[0]) <= 1.02 and
                              -0.02 <= float(uv[1]) <= 1.02)]
            check(f'{display_id}/{name}: UV range', not uv_bad, str(uv_bad[:2]))
        for name in protected | special:
            if name in converted_names:
                continue
            source_bone = src_bones.get(name); target = out_bones.get(name)
            source_has_cubes = bool(source_bone and (
                source_bone.get('has_cubes') if 'has_cubes' in source_bone
                else source_bone.get('cubes')))
            if source_bone and target and source_has_cubes:
                check(f'{display_id}/{name}: protected/special bone stayed cubed',
                      bool(target.get('cubes')) and target.get('poly_mesh') is None)
        display = c.get('display') or {}
        check(f'{display_id}: model_type=mesh', display.get('model_type') == 'mesh')
        check(f'{display_id}: display model points to new geo', display.get('model') == c['new_model'])
        check(f'{display_id}: texture field unchanged', display.get('texture') == audit.get('texture_id'))
        check(f'{display_id}: animation field unchanged', display.get('animation') == audit.get('animation_id'))
    return checks


def _audit_asset(audit, kind, source_root):
    rel = audit.get(f'{kind}_path')
    if not rel:
        return None, None
    provider = audit.get(f'{kind}_provider')
    root = Path(provider) if provider else Path(source_root)
    return root / rel, root


def verify_conversion(source_pack: Pack, out_pack: Pack, audits, converted: dict, *, strict=True, deep=True):
    """converted: {display_id: {'old_model': id, 'new_model': id, 'stats': ...}}"""
    checks = []
    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})
        return checks[-1]
    # Strict mode hashes every untouched source member. Standard mode relies on
    # the pre-write staged verification plus final changed-entry hashes, so the
    # expensive second full geo parse/bone walk is skipped.
    hash_cache = {}
    def file_hash(path: Path):
        key = str(path.resolve())
        if key not in hash_cache:
            hash_cache[key] = sha256_file(path)
        return hash_cache[key]
    modified = set()
    for display_id, c in converted.items():
        modified.add(c['display_rel'])
        modified.add(c['new_geo_rel'])
    if strict:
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
    else:
        check('standard verification: untouched-file hash skipped', True,
              'use --verify-mode strict for full byte identity')
    if not deep:
        # Fast standard final pass: the staged verifier already checked every
        # mesh, bone, UV and protection rule; changed entries are byte-compared
        # after ZIP writing. Here we only verify final routing and asset bytes.
        for a in audits:
            display_id = a['display_id']
            c = converted.get(display_id)
            if not c:
                continue
            out_geo_path = out_pack.geo_path(c['new_model'])
            check(f'{display_id}: output geo exists', out_geo_path.exists(), str(out_geo_path))
            if not out_geo_path.exists():
                continue
            disp = out_pack.read_json(out_pack.path_for(display_id, 'display/guns', '.json'))
            check(f'{display_id}: model_type=mesh', disp.get('model_type') == 'mesh')
            check(f'{display_id}: display model points to new geo', disp.get('model') == c['new_model'])
            check(f'{display_id}: texture field unchanged', disp.get('texture') == a['texture_id'])
            check(f'{display_id}: animation field unchanged', disp.get('animation') == a['animation_id'])
            check(f'{display_id}: stats.converted > 0', (c.get('stats') or {}).get('converted', 0) > 0)
            if a.get('texture_path'):
                sp, provider = _audit_asset(a, 'texture', source_pack.root)
                op = out_pack.root / a['texture_path']
                if sp.exists():
                    own = provider.resolve() == source_pack.root.resolve()
                    if own:
                        check(f'{display_id}: texture bytes unchanged',
                              op.exists() and file_hash(sp) == file_hash(op))
                    else:
                        check(f'{display_id}: texture resolved in provider', True, str(provider))
                else:
                    check(f'{display_id}: texture absent in source', not op.exists())
            if a.get('animation_path'):
                sp, provider = _audit_asset(a, 'animation', source_pack.root)
                op = out_pack.root / a['animation_path']
                if sp.exists():
                    own = provider.resolve() == source_pack.root.resolve()
                    if own:
                        check(f'{display_id}: animation bytes unchanged',
                              op.exists() and file_hash(sp) == file_hash(op))
                    else:
                        check(f'{display_id}: animation resolved in provider', True, str(provider))
                else:
                    check(f'{display_id}: animation absent in source',
                          not op.exists(), 'animation missing in source; output also absent')
        return checks
    for a in audits:
        display_id = a['display_id']
        c = converted.get(display_id)
        if not c:
            continue
        out_geo_path = out_pack.geo_path(c['new_model'])
        if not out_geo_path.exists():
            check(f'{display_id}: output geo exists', False, str(out_geo_path)); continue
        out_info = out_pack.load_geometry_info(c['new_model'])
        src_info = source_pack.load_geometry_info(c['old_model'])
        # Bone identity and pivots/hierarchy must be untouched.
        src_bones = {b['name']: b for b in src_info['bones']}
        out_bones = {b['name']: b for b in out_info['bones']}
        if list(src_bones) != list(out_bones):
            check(f'{display_id}: bone names/order preserved', False,
                  f'source_order={list(src_bones)[:8]} output_order={list(out_bones)[:8]}')
        else:
            bad = []
            for name, sb in src_bones.items():
                ob = out_bones[name]
                for key in ('parent', 'pivot', 'rotation', 'mirror'):
                    if sb.get(key) != ob.get(key):
                        bad.append(f'{name}.{key}')
            check(f'{display_id}: bone names/pivots/hierarchy preserved', not bad, ','.join(bad))
        # Conversion-specific checks.
        stats = c.get('stats') or {}
        converted_names = set(stats.get('converted_bones') or [])
        geometry_checks = c.get('geometry_checks') or []
        check(f'{display_id}: worker geometry quality',
              len(geometry_checks) == len(converted_names) and bool(converted_names) and
              all(item.get('ok') for item in geometry_checks),
              f'{len(geometry_checks)}/{len(converted_names)} converted bones checked before staging')
        converted_bones = converted_names or {r['name'] for r in a.get('rows', []) if r.get('converted')}
        check(f'{display_id}: at least one mesh object',
              any(b.get('poly_mesh') is not None for b in out_bones.values()))
        check(f'{display_id}: stats.converted > 0', stats.get('converted', 0) > 0)
        preexisting = {name for name, sb in src_bones.items()
                       if sb.get('poly_mesh') is not None and name not in converted_bones}
        expected_meshes = len(converted_bones) + len(preexisting)
        actual_meshes = sum(1 for b in out_bones.values() if b.get('poly_mesh') is not None)
        check(f'{display_id}: one mesh per expected bone',
              actual_meshes == expected_meshes,
              f'actual={actual_meshes} expected={expected_meshes}')
        hand_bones = set(a.get('protected') or [])
        if not hand_bones:
            hand_bones = {r['name'] for r in a.get('rows', []) if r.get('protected')}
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
                          if not (-0.02 <= float(uv[0]) <= 1.02 and
                                  -0.02 <= float(uv[1]) <= 1.02)]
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
                if strict:
                    cmp = compare_bone(src_info, src_bones[name], mesh,
                                      src_bones[name].get('poly_mesh'),
                                      normal_sign=c.get('normal_sign', 1))
                    check(f'{display_id}/{name}: cube geometry round-trip', cmp['ok'],
                          f"pos={cmp.get('max_position_error_blocks')} uv={cmp.get('max_uv_error')} "
                          f"dot={cmp.get('min_normal_signed_dot')} oriented={cmp.get('min_normal_oriented_dot')} "
                          f"ref={cmp.get('ref_faces')} out={cmp.get('out_faces')}")
                else:
                    check(f'{display_id}/{name}: geometry round-trip deferred', True,
                          'strict mode reruns TaCZ-style bake comparison')
        for name in a.get('special', []):
            ob = out_bones.get(name)
            sb = src_bones.get(name)
            if ob and sb and sb.get('cubes') and name not in converted_bones:
                check(f'{display_id}/{name}: special bone stayed cubed',
                      bool(ob.get('cubes')) and ob.get('poly_mesh') is None)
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
            sp, provider = _audit_asset(a, 'texture', source_pack.root)
            op = out_pack.root / a['texture_path']
            if sp.exists():
                own = provider.resolve() == source_pack.root.resolve()
                if own:
                    check(f'{display_id}: texture bytes unchanged',
                          op.exists() and file_hash(sp) == file_hash(op))
                else:
                    check(f'{display_id}: texture resolved in provider', True, str(provider))
            else:
                check(f'{display_id}: texture absent in source', not op.exists())
        if a.get('animation_path'):
            sp, provider = _audit_asset(a, 'animation', source_pack.root)
            op = out_pack.root / a['animation_path']
            if sp.exists():
                own = provider.resolve() == source_pack.root.resolve()
                if own:
                    check(f'{display_id}: animation bytes unchanged',
                          op.exists() and file_hash(sp) == file_hash(op))
                else:
                    check(f'{display_id}: animation resolved in provider', True, str(provider))
            else:
                check(f'{display_id}: animation absent in source',
                      not op.exists(), 'animation missing in source; output also absent')
    return checks
