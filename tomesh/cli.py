"""ToMesh command line: audit a TaCZ gun pack, convert, then verify."""
from __future__ import annotations
import argparse
import copy
import json
import shutil
import sys
import time
from pathlib import Path

from .audit import audit_gun, blocked_audit, render_markdown
from .anim import key_times, sample_animation
from .geometry import ConversionError, f32
from .jsonio import dumps, write_json, digest
from .model import (MaterializedPack, convert_geometry, load_pack,
                    parse_geometry, validate_conversion_ref, write_pack)
from .verify import verify_conversion, verify_zip

VERSION = '0.5.1'
TARGET = 'TML 0.1.8 (a3faaaf, TaCZ 1.1.x) / TML 0.2.1-hotfix (507adf5, TaCZ 1.2.0)'


def _select(pack, args):
    if args.gun:
        return [pack.gun(g) for g in args.gun]
    return [d for d in pack.displays if d.kind == 'gun']


def _audit(pack, refs, args):
    audits = []
    for ref in refs:
        try:
            audits.append(audit_gun(pack, ref, strategy=args.strategy,
                                    only_bones=args.bone,
                                    convert_special=args.convert_special))
        except ConversionError as exc:
            # One broken gun (often an external namespace) must not abort the
            # whole pack. Keep a complete BLOCKED record so the report and the
            # GUI can continue with the other guns.
            audits.append(blocked_audit(ref, exc, strategy=args.strategy,
                                        convert_special=args.convert_special))
    return audits


def _progress_printer():
    last = {'at': 0.0, 'current': -1, 'total': 0, 'stage': ''}
    def emit(message, current=0, total=0):
        now = time.monotonic()
        stage = str(message).split(' ', 1)[0]
        step = max(1, int(total) // 100) if isinstance(total, (int, float)) and total else 1
        should = (current == 0 or current == total or stage != last['stage'] or
                  current - last['current'] >= step or now - last['at'] >= 0.75)
        if should:
            print(f'[ToMesh] {message}', file=sys.stderr, flush=True)
            last.update(at=now, current=current, total=total, stage=stage)
    return emit


def cmd_audit(args):
    from .service import inspect_pack
    report_dir = Path(args.report_dir) if args.report_dir else Path.cwd() / 'reports'
    progress = _progress_printer()
    result = inspect_pack(Path(args.pack), strategy=args.strategy,
                          progress=progress, fast=not args.full_audit,
                          detail=args.full_audit, workers=args.workers,
                          only_bones=args.bone, skip_bones=args.skip_bone,
                          convert_special=args.convert_special, gun_ids=args.gun)
    audits = result.get('audits') or []
    md = render_markdown(audits, tool_version=VERSION, target=TARGET)
    report_dir.mkdir(parents=True, exist_ok=True)
    selected = args.gun or []
    label = selected[0].split(':')[-1] if len(selected) == 1 else 'all'
    stem = f'{Path(args.pack).stem}-{label}-{args.strategy}'
    md_path = report_dir / f'{stem}-readiness.md'
    md_path.write_text(md, encoding='utf-8')
    json_path = md_path.with_suffix('.json')
    write_json(json_path, {'tool': VERSION, 'target': TARGET, **result})
    print(md)
    print(f'[ToMesh] 报告已写入 {md_path}')
    print(f'[ToMesh] 机器可读报告 {json_path}')
    return 2 if result.get('blocked') else 0

def _convert_one(pack, ref, args):
    validate_conversion_ref(ref)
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
    if stats['converted'] == 0:
        raise ConversionError(f'{ref.display_id}: 转换后 0 个 mesh；拒绝写入 model_type=mesh')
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
    from .service import convert_pack
    if args.dry_run:
        # Keep dry-run strictly report-only and avoid constructing any output.
        return cmd_audit(args)
    if args.trash_original and args.no_verify:
        raise ConversionError('--trash-original 需要验证；不能与 --no-verify 同时使用')
    out_path = Path(args.out).resolve() if args.out else None
    output_dir = out_path.parent if out_path else (Path.cwd() / 'dist')
    install_dir = None
    if args.install or args.install_dir or args.trash_original:
        install_dir = Path(args.install_dir).resolve() if args.install_dir else Path(args.pack).resolve().parent
        if not install_dir.is_dir():
            raise ConversionError(f'安装目录不存在: {install_dir}')
    archive_dir = Path(args.archive_dir).resolve() if args.archive_dir else (
        install_dir / 'ToMesh-originals' if install_dir else None)
    report_dir = Path(args.verify_dir or args.report_dir).resolve() if (args.verify_dir or args.report_dir) else output_dir / 'reports'
    if args.no_verify:
        print('[ToMesh] 警告：--no-verify 将跳过转换后离线验证；仅用于明确的性能/兼容场景。', file=sys.stderr)
    result = convert_pack(
        Path(args.pack), output_dir, gun_ids=args.gun, strategy=args.strategy,
        visual=bool(args.visual), progress=_progress_printer(), workers=args.workers,
        verify_mode=('none' if args.no_verify else args.verify_mode), full_audit=args.full_audit,
        only_bones=args.bone, skip_bones=args.skip_bone,
        convert_special=args.convert_special,
        reverse_winding=not args.no_reverse_winding,
        output_path=out_path, report_dir=report_dir,
        visual_dir=args.visual_dir, install_to=install_dir,
        archive_dir=archive_dir, trash_original=bool(args.trash_original),
        trash_archived=bool(args.trash_original),
    )
    print(f'[ToMesh] 已写入 {result["output_zip"]} ({Path(result["output_zip"]).stat().st_size} bytes)')
    print(f'[ToMesh] 验证：{"PASS" if result.get("ok") else "FAIL"} · '
          f'{result.get("elapsed_seconds", 0):.1f}s · {result.get("verify_mode", "standard")}')
    print(f'[ToMesh] 报告：{result.get("report_html")}')
    if result.get('readiness_report'):
        print(f'[ToMesh] 就绪报告：{result["readiness_report"]}')
    return 0 if result.get('ok') else 3

def _poses(ref, pack):
    """Rest plus a small, honest sample of exact keyframes from the pack.

    The old sampler silently dropped `pre`/`post` keyframes and only looked at
    four animation names. This one uses tomesh.anim (linear/Catmull-Rom and
    pre/post included) and covers the main EOS animation families.
    """
    poses = [('rest', None)]
    if not ref.animation_id:
        return poses
    try:
        doc = pack.load_animation(ref.animation_id)
    except ConversionError:
        return poses
    anims = doc.get('animations', {}) if isinstance(doc, dict) else {}
    if not isinstance(anims, dict):
        return poses
    priority = ('draw', 'idle', 'static_idle', 'shoot', 'reload_tactical',
                'static_bolt_caught', 'inspect', 'put_away')
    names = [n for n in priority if isinstance(anims.get(n), dict)]
    names += [n for n in anims if n not in names and isinstance(anims[n], dict)]
    for name in names:
        times = key_times(anims[name])
        for t in times[:2]:
            poses.append((f'{name}@{t:g}', sample_animation(anims[name], t)))
        if len(poses) >= 5:
            break
    return poses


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
        lines.append('| 姿势 | 视角 | MAE | 差异像素 | 内部差异 | 轮廓 IoU | 图 |')
        lines.append('|---|---|---:|---:|---:|---:|---|')
        for v in result['visual']:
            if 'error' in v:
                lines.append(f"| - | - | - | - | - | - | {v['error']} |")
            else:
                lines.append(f"| {v['pose']} | {v['view']} | {v['mae']:.5f} | {v['mismatch_fraction']*100:.3f}% | "
                             f"{v.get('interior_mismatch', 0)*100:.3f}% | {v['silhouette_iou']:.5f} | `{v['image']}` |")
        lines.append('')
        lines.append('视觉图为 原版 | 转换后 | 放大差异 三联图，仅为人工检查的**辅助**；不是正确性证明。')
        lines.append('离线渲染不是 Minecraft；共面深度平局、手部功能渲染、动画控制器仍需实机 A/B。')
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
        sp.add_argument('--report-dir', help='readiness/report directory')
        sp.add_argument('--workers', type=int, default=None,
                        help='CPU worker processes (default: min(4, CPU count)); GPU is not used for JSON/ZIP work')
        sp.add_argument('--full-audit', action='store_true',
                        help='slow forensic audit: load animations and build exact conversion estimates')
        if name == 'audit':
            sp.set_defaults(func=cmd_audit)
        else:
            sp.add_argument('--out', help='output .zip (default ./dist/<pack>_<gun>.zip)')
            sp.add_argument('--dry-run', action='store_true', help='report only; write no pack')
            sp.add_argument('--no-verify', action='store_true',
                            help='显式跳过转换后离线验证（兼容旧脚本；默认仍验证）')
            sp.add_argument('--visual', action='store_true', help='render offline A/B images')
            sp.add_argument('--visual-dir', help='visual output directory')
            sp.add_argument('--verify-dir', help='verification/report directory')
            sp.add_argument('--verify-mode', choices=('standard', 'strict'), default='standard',
                            help='standard checks generated meshes; strict adds full bake and byte checks')
            sp.add_argument('--install', action='store_true',
                            help='install the verified pack into the pack folder and archive the original')
            sp.add_argument('--install-dir', help='tacz folder for --install (default: source pack parent)')
            sp.add_argument('--archive-dir', help='original archive directory (default: <install-dir>/ToMesh-originals)')
            sp.add_argument('--trash-original', action='store_true',
                            help='move source and old archived originals to the system recycle bin after install')
            sp.set_defaults(func=cmd_convert)
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except ConversionError as exc:
        print(f'[ToMesh] 错误: {exc}', file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
