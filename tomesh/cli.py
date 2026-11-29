"""ToMesh command line: audit a TaCZ gun pack, convert, then verify."""
from __future__ import annotations
import argparse
import copy
import json
import shutil
import sys
from pathlib import Path

from .audit import audit_gun, render_markdown
from .geometry import ConversionError, f32
from .jsonio import dumps, write_json, digest
from .model import (MaterializedPack, convert_geometry, load_pack,
                    parse_geometry, write_pack)
from .verify import verify_conversion, verify_zip

VERSION = '0.1.0'
TARGET = 'TML 0.1.8 (a3faaaf) and 0.2.1-hotfix (507adf5)'


def _select(pack, args):
    if args.gun:
        return [pack.gun(g) for g in args.gun]
    return [d for d in pack.displays if d.kind == 'gun']


def _audit(pack, refs, args):
    audits = []
    for ref in refs:
        audits.append(audit_gun(pack, ref, strategy=args.strategy,
                                only_bones=args.bone,
                                convert_special=args.convert_special))
    return audits


def cmd_audit(args):
    with MaterializedPack(Path(args.pack)) as root:
        pack = load_pack(root)
        refs = _select(pack, args)
        if not refs:
            raise ConversionError('no gun displays selected')
        audits = _audit(pack, refs, args)
        md = render_markdown(audits, tool_version=VERSION, target=TARGET)
        report_dir = Path(args.report_dir) if args.report_dir else Path.cwd() / 'reports'
        report_dir.mkdir(parents=True, exist_ok=True)
        label = refs[0].stem if len(refs) == 1 else 'all'
        stem = f'{Path(args.pack).stem}-{label}-{args.strategy}'
        md_path = report_dir / f'{stem}-readiness.md'
        md_path.write_text(md, encoding='utf-8')
        json_path = md_path.with_suffix('.json')
        write_json(json_path, {'tool': VERSION, 'target': TARGET, 'audits': audits})
        print(md)
        print(f'[ToMesh] 报告已写入 {md_path}')
        print(f'[ToMesh] 机器可读报告 {json_path}')
        blocked = [a for a in audits if a['verdict'] == 'BLOCKED']
        return 2 if blocked else 0


def _convert_one(pack, ref, args):
    if not ref.model_id:
        raise ConversionError(f'{ref.display_id}: no model')
    if ref.model_id.lower().endswith('.json'):
        raise ConversionError(f'{ref.display_id}: model must be a logical id without .json, got {ref.model_id!r}')
    if ref.model_id.split(':', 1)[-1].endswith('_mesh'):
        raise ConversionError(f'{ref.display_id}: model already looks converted ({ref.model_id!r})')
    existing_type = ref.display.get('model_type')
    if existing_type not in (None, '', 'mesh', 'meshy'):
        raise ConversionError(f'{ref.display_id}: refusing to override model_type={existing_type!r}')
    if ref.animation_id and ref.animation_id.lower().endswith('.json'):
        raise ConversionError(f'{ref.display_id}: animation must be a logical id without .json')
    src_geo_path = pack.geo_path(ref.model_id)
    src_doc = pack.read_json(src_geo_path)
    info = parse_geometry(src_doc, str(src_geo_path.relative_to(pack.root)))
    new_doc, stats = convert_geometry(
        info, strategy=args.strategy, only_bones=args.bone,
        skip_bones=args.skip_bone, convert_special=args.convert_special,
        reverse_winding=not args.no_reverse_winding)
    ns, path = ref.model_id.split(':', 1)
    new_model = f'{ns}:{path}_mesh'
    new_rel = Path('assets') / ns / 'geo_models' / (path + '_mesh.json')
    display_rel = ref.display_path.relative_to(pack.root)
    display = copy.deepcopy(ref.display)
    display['model'] = new_model
    display['model_type'] = 'mesh'
    return {
        'display_rel': display_rel.as_posix(),
        'new_geo_rel': new_rel.as_posix(),
        'old_model': ref.model_id, 'new_model': new_model,
        'display': display, 'geo': new_doc, 'stats': stats,
        'source_info': info, 'source_doc': src_doc,
    }


def cmd_convert(args):
    with MaterializedPack(Path(args.pack)) as root:
        pack = load_pack(root)
        refs = _select(pack, args)
        if not refs:
            raise ConversionError('no gun displays selected')
        audits = _audit(pack, refs, args)
        md = render_markdown(audits, tool_version=VERSION, target=TARGET)
        label = refs[0].stem if len(refs) == 1 else 'all'
        stem = f'{Path(args.pack).stem}-{label}-{args.strategy}'
        report_dir = Path(args.report_dir) if args.report_dir else Path.cwd() / 'reports'
        report_dir.mkdir(parents=True, exist_ok=True)
        md_path = report_dir / f'{stem}-readiness.md'
        md_path.write_text(md, encoding='utf-8')
        write_json(md_path.with_suffix('.json'),
                   {'tool': VERSION, 'target': TARGET, 'audits': audits})
        # Report is always emitted before any pack file is written.
        print(md)
        print(f'[ToMesh] 报告已写入 {md_path}')
        blocked = [a for a in audits if a['verdict'] == 'BLOCKED']
        if blocked:
            print('[ToMesh] 判定为 BLOCKED，未写入转换产物。', file=sys.stderr)
            return 2
        if args.dry_run:
            print('[ToMesh] --dry-run：只生成报告，未写入转换产物。')
            return 0
        converted = {}
        modified = {}
        for ref, audit in zip(refs, audits):
            c = _convert_one(pack, ref, args)
            converted[ref.display_id] = c
            modified[c['display_rel']] = c['display']
            modified[c['new_geo_rel']] = c['geo']
        out_zip = Path(args.out) if args.out else Path.cwd() / 'dist' / f'{stem}.zip'
        out_zip = out_zip.resolve()
        write_pack(pack.root, out_zip, modified)
        print(f'[ToMesh] 已写入 {out_zip} ({out_zip.stat().st_size} bytes)')

    # Verification reads the produced zip and a fresh materialization of the
    # source pack, so the staging directory above can be safely gone.
    result = {'tool': VERSION, 'target': TARGET, 'zip': str(out_zip),
              'sha256': digest(out_zip.read_bytes()), 'checks': [], 'visual': [],
              'converted': {k: {kk: vv for kk, vv in v.items()
                                if kk in ('display_rel','new_geo_rel','old_model','new_model','stats')}
                            for k, v in converted.items()}}
    ok = True
    if not args.no_verify:
        result['checks'].extend(verify_zip(out_zip, result))
        with MaterializedPack(Path(args.pack)) as verify_root:
            src_pack = load_pack(verify_root)
            with MaterializedPack(out_zip) as out_root:
                out_pack = load_pack(out_root)
                checks = verify_conversion(src_pack, out_pack, audits, converted)
                result['checks'].extend(checks)
                ok = all(c['ok'] for c in result['checks'])
                if args.visual:
                    try:
                        from .visual import render_ab
                    except Exception as exc:
                        result['visual'].append({'error': f'visual renderer unavailable: {exc}'})
                    else:
                        for ref, audit in zip(refs, audits):
                            c = converted[ref.display_id]
                            out_geo = parse_geometry(out_pack.read_json(out_pack.geo_path(c['new_model'])),
                                                     c['new_model'])
                            tex = out_pack.texture_path(ref.texture_id) if ref.texture_id else None
                            if not tex or not tex.exists():
                                result['visual'].append({'gun': ref.display_id, 'error': 'texture missing'})
                                continue
                            poses = _poses(ref, src_pack)
                            vis = render_ab(c['source_info'], out_geo, tex,
                                            Path(args.visual_dir or (out_zip.parent / 'visual' / ref.stem)),
                                            poses=poses)
                            result['visual'].extend(vis)
        if result['visual']:
            for v in result['visual']:
                if 'error' in v:
                    ok = False
                    continue
                if v.get('mae_stable', v.get('mae', 0)) > 0.002:
                    v['failed'] = 'stable MAE > 0.002'; ok = False
                if v.get('interior_mismatch_stable', v.get('interior_mismatch', 0)) > 0.005:
                    v['failed'] = 'interior mismatch > 0.5%'; ok = False
            result['checks'].append({'name': 'visual A/B thresholds', 'ok': ok,
                                     'detail': 'stable MAE <= 0.002 and interior mismatch <= 0.5%'})
        verify_md = Path(args.verify_dir or (out_zip.parent / 'reports')) / f'{out_zip.stem}-verify.md'
        _write_verify(verify_md, result)
        write_json(verify_md.with_suffix('.json'), result)
        print(f'[ToMesh] 验证: {"PASS" if ok else "FAIL"} → {verify_md}')
        if not ok:
            return 3
    return 0


def _poses(ref, pack):
    """Rest + exact keyframes from the display's animation file."""
    poses = [('rest', None)]
    if not ref.animation_id:
        return poses
    try:
        doc = pack.load_animation(ref.animation_id)
    except ConversionError:
        return poses
    if not isinstance(doc, dict):
        return poses
    anims = doc.get('animations', {})
    if not isinstance(anims, dict):
        return poses
    for name in ('draw', 'idle', 'static_idle', 'shoot'):
        anim = anims.get(name)
        if not isinstance(anim, dict) or not isinstance(anim.get('bones'), dict):
            continue
        times = _key_times(anim)
        for t in times[:2]:
            poses.append((f'{name}@{t:g}', _sample_anim(anim, t)))
        if len(poses) > 4:
            break
    return poses


def _key_times(anim):
    times = set()
    for channels in anim.get('bones', {}).values():
        if not isinstance(channels, dict):
            continue
        for key in ('rotation','position','scale'):
            value = channels.get(key)
            if isinstance(value, dict):
                for k in value:
                    try:
                        times.add(float(k))
                    except (TypeError, ValueError):
                        pass
    return sorted(times)


def _channel_value(value, t):
    if isinstance(value, (int,float)):
        return value
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        keys = []
        for k,v in value.items():
            try:
                keys.append((float(k), v))
            except (TypeError, ValueError):
                pass
        if not keys:
            return None
        keys.sort()
        if len(keys) == 1:
            return keys[0][1]
        if t <= keys[0][0]:
            return keys[0][1]
        if t >= keys[-1][0]:
            return keys[-1][1]
        for (t0,v0),(t1,v1) in zip(keys,keys[1:]):
            if t0 <= t <= t1:
                a = (t-t0)/(t1-t0) if t1>t0 else 0
                if isinstance(v0,list) and isinstance(v1,list) and len(v0)==len(v1):
                    return [x+(y-x)*a for x,y in zip(v0,v1)]
                return v0 if a < 0.5 else v1
    return None


def _sample_anim(anim, t):
    out = {}
    for bone, channels in anim.get('bones', {}).items():
        if not isinstance(channels, dict):
            continue
        item = {}
        for key in ('rotation','position','scale'):
            if key in channels:
                v = _channel_value(channels[key], t)
                if isinstance(v, list) and len(v) in (3,4):
                    item[key] = v
                elif isinstance(v, (int,float)):
                    item[key] = [v,v,v]
        if item:
            out[bone] = item
    return out


def _write_verify(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ['# ToMesh 离线验证报告', '',
             f"- 产物: `{result['zip']}`",
             f"- SHA256: `{result['sha256']}`", '']
    failed = [c for c in result['checks'] if not c['ok']]
    lines.append(f'- 检查: {len(result["checks"])-len(failed)} 通过 / {len(failed)} 失败')
    lines.append('')
    if failed:
        lines.append('## 失败项')
        lines.append('')
        for c in failed:
            lines.append(f"- **{c['name']}**: {c.get('detail','')}")
        lines.append('')
    lines.append('## 结构/几何检查')
    lines.append('')
    lines.append('| 检查 | 结果 | 详情 |')
    lines.append('|---|---|---|')
    for c in result['checks']:
        lines.append(f"| {c['name']} | {'PASS' if c['ok'] else 'FAIL'} | {str(c.get('detail',''))[:180]} |")
    lines.append('')
    if result['visual']:
        lines.append('## 视觉 A/B')
        lines.append('')
        lines.append('| 姿势 | 视角 | 原始 MAE | 稳定 MAE | 内部差异 | 轮廓 IoU | 图 |')
        lines.append('|---|---|---:|---:|---:|---:|---|')
        for v in result['visual']:
            if 'error' in v:
                lines.append(f"| - | - | - | - | - | - | {v['error']} |")
            else:
                lines.append(f"| {v['pose']} | {v['view']} | {v['mae']:.5f} | {v.get('mae_stable', 0):.5f} | "
                             f"{v.get('interior_mismatch_stable', 0)*100:.3f}% | {v['silhouette_iou']:.5f} | `{v['image']}` |")
        lines.append('')
        lines.append('视觉图为 原版 | 转换后 | 放大差异 三联图。离线渲染不等于 Minecraft 实机渲染；实机仍需 A/B。')
        lines.append('')
    lines.append('## 局限')
    lines.append('')
    lines.append('- 离线检查能拦截结构、索引、UV 范围、骨骼/手部保护和几何 bake 偏差。')
    lines.append('- 不能证明 Minecraft 的 GL 状态、光影包、VBO 上传、动画控制器行为；这些需要在游戏内 A/B。')
    path.write_text('\n'.join(lines)+'\n', encoding='utf-8')


def main(argv=None):
    p = argparse.ArgumentParser(prog='ToMesh', description='Convert TaCZ Bedrock cube gun models to TML poly_mesh.')
    p.add_argument('--version', action='version', version=VERSION)
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('audit','convert'):
        sp = sub.add_parser(name)
        sp.add_argument('pack', help='gun pack directory or .zip')
        sp.add_argument('--gun', action='append', help='gun id/display id/model stem (repeatable)')
        sp.add_argument('--bone', action='append', help='only convert these bones (repeatable)')
        sp.add_argument('--skip-bone', action='append', default=[], help='keep these bones as cubes')
        sp.add_argument('--strategy', choices=('safe','all','minimal'), default='safe')
        sp.add_argument('--convert-special', action='store_true',
                        help='also convert special/functional bones; does NOT override hands')
        sp.add_argument('--no-reverse-winding', action='store_true',
                        help='keep TaCZ cube winding (TML VBO flat normals become inward)')
        sp.add_argument('--report-dir', help='readiness report directory')
        if name == 'audit':
            sp.set_defaults(func=cmd_audit)
        else:
            sp.add_argument('--out', help='output .zip (default ./dist/<pack>_<gun>.zip)')
            sp.add_argument('--dry-run', action='store_true', help='report only; write no pack')
            sp.add_argument('--no-verify', action='store_true')
            sp.add_argument('--visual', action='store_true', help='render offline A/B images')
            sp.add_argument('--visual-dir', help='visual output directory')
            sp.add_argument('--verify-dir', help='verification report directory')
            sp.set_defaults(func=cmd_convert)
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except ConversionError as exc:
        print(f'[ToMesh] 错误: {exc}', file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
