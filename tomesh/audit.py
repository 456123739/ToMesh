"""Conversion-readiness audit and Markdown report."""
from __future__ import annotations
import copy
import json
from collections import Counter, defaultdict
from pathlib import Path

from .geometry import SPECIAL_SUBTREE_ROOTS, SPECIAL_TOKENS, protected_bones, validate_mesh
from .jsonio import ConversionError, digest
from .model import (Pack, DisplayRef, animation_bones, bone_children,
                    convert_geometry, descendants, estimate_geometry, parse_geometry)


def _signature(payload):
    # payload is {animation_name: channels}; compare all keyframe data, not
    # merely the set of channel names.
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), default=str)


def audit_gun(pack: Pack, ref: DisplayRef, strategy='safe', only_bones=None,
              skip_bones=None, convert_special=False, fast=False, detail=True,
              content_hash=None):
    if not ref.model_id:
        raise ConversionError(f'{ref.display_id}: display has no model')
    if content_hash is None:
        content_hash = not fast
    geo_path = pack.geo_path(ref.model_id)
    info = pack.load_geometry_info(ref.model_id)
    tw, th = info['texture_width'], info['texture_height']
    # Bulk audit intentionally avoids loading/parsing animation JSON and
    # constructing a full converted document. The actual conversion later
    # still preserves animation files byte-for-byte. Full animation channel
    # analysis remains available through --full-audit.
    anim = None if fast else (pack.load_animation(ref.animation_id) if ref.animation_id else None)
    anim_map = animation_bones(anim) if anim else {}
    anim_payload = {}
    if not fast and isinstance(anim, dict) and isinstance(anim.get('animations'), dict):
        for aname, adoc in anim['animations'].items():
            if not isinstance(adoc, dict):
                continue
            for bname, channels in (adoc.get('bones') or {}).items():
                if isinstance(channels, dict):
                    anim_payload.setdefault(bname, {})[aname] = channels
    anim_path = pack.animation_path(ref.animation_id) if ref.animation_id else None
    tex_path = pack.texture_path(ref.texture_id) if ref.texture_id else None
    geo_rel, geo_provider = pack.resource_rel(geo_path)
    tex_rel, tex_provider = (pack.resource_rel(tex_path) if tex_path else (None, None))
    anim_rel, anim_provider = (pack.resource_rel(anim_path) if anim_path else (None, None))
    bones = info['bones']
    children = bone_children(bones)
    roots = [b['name'] for b in bones if not b.get('parent')]
    protected = protected_bones(bones)
    special = {b['name'] for b in bones if any(t in b['name'].lower() for t in SPECIAL_TOKENS)}
    # The converter also protects functional subtree roots even when their
    # names do not contain a generic token (for example additional_magazine).
    for root in SPECIAL_SUBTREE_ROOTS:
        if root in info['by_name']:
            special.add(root)
            special.update(descendants(bones, root))
    ids = [b['name'] for b in bones]
    orphan_channels = sorted(set(anim_map) - set(ids))
    # Missing geometry parents are already fatal in parse_geometry.
    isolated = []
    if isinstance(info['geo'].get('cubes'), list):
        isolated.append('geometry-level cubes (no bone binding)')
    for bone in bones:
        if bone.get('cubes') and not bone.get('parent') and bone['name'] not in roots:
            isolated.append(bone['name'])
    mixed = {'cubes_only': 0, 'mesh_only': 0, 'mixed': 0, 'empty': 0}
    for b in bones:
        c, m = bool(b.get('cubes')), b.get('poly_mesh') is not None
        mixed['mixed' if c and m else 'cubes_only' if c else 'mesh_only' if m else 'empty'] += 1
    notes = []
    rows = []
    uv_rotation_faces = 0
    for bone in bones:
        name = bone['name']
        cubes = bone.get('cubes') or []
        rot_faces = sum(1 for c in cubes if isinstance(c.get('uv'), dict)
                        for face in c['uv'].values() if isinstance(face, dict) and 'uv_rotation' in face)
        uv_rotation_faces += rot_faces
        if not detail:
            continue
        flags = []
        if name in protected: flags.append('hand/descendant')
        if name in special: flags.append('special-token')
        if bone.get('poly_mesh') is not None: flags.append('existing-mesh')
        if any('rotation' in c for c in cubes): flags.append('cube-rotation')
        if any(isinstance(c.get('uv'), dict) for c in cubes): flags.append('per-face-uv')
        if rot_faces: flags.append(f'uv-rotation-ignored×{rot_faces}')
        if any(c.get('mirror') for c in cubes) or bone.get('mirror'): flags.append('mirror')
        if any(c.get('inflate') for c in cubes): flags.append('inflate')
        if any(any(float(x) == 0 for x in c.get('size', [])) for c in cubes): flags.append('zero-size')
        if any(any(float(x) != int(float(x)) for x in c.get('size', [])) for c in cubes): flags.append('fractional-size')
        channels = anim_map.get(name, set())
        rows.append({
            'name': name, 'parent': bone.get('parent'), 'cubes': len(cubes),
            'mesh': bone.get('poly_mesh') is not None,
            'channels': sorted(channels),
            'static': not channels,
            'flags': flags,
            'protected': name in protected,
            'special': name in special,
        })
    # Merge analysis: identical animation channel data + identical local rest transform.
    groups = defaultdict(list)
    for bone in bones:
        if bone.get('poly_mesh') is not None or not bone.get('cubes'):
            continue
        sig = _signature(anim_payload.get(bone['name'], {}))
        groups[sig].append(bone)
    merge_groups = []
    for sig, group in ([] if fast else groups.items()):
        if len(group) < 2:
            continue
        def local_rest(b):
            parent = info['by_name'].get(b.get('parent'))
            pp = parent.get('pivot', [0, 0, 0]) if parent else [0, 0, 0]
            pivot = b.get('pivot', [0, 0, 0])
            return (tuple(round(float(pivot[i]) - float(pp[i]), 6) for i in range(3)),
                    tuple(round(float(x), 6) for x in b.get('rotation', [0, 0, 0])))
        identical_rest = len({local_rest(b) for b in group}) == 1
        merge_groups.append({
            'bones': [b['name'] for b in group],
            'signature': sig,
            'identical_rest_local': identical_rest,
            'same_parent': len({b.get('parent') for b in group}) == 1,
            'recommend': False,
        })
    # Estimates never need to build the output mesh. This is the critical
    # bulk path: audit should classify 1000+ guns, while the conversion phase
    # remains the only place that allocates indexed poly_mesh arrays.
    try:
        if fast:
            est = estimate_geometry(info, strategy=strategy, only_bones=only_bones,
                                    skip_bones=skip_bones, convert_special=convert_special)
        else:
            _, est = convert_geometry(info, strategy=strategy, only_bones=only_bones,
                                      skip_bones=skip_bones, convert_special=convert_special)
        conv_error = None
    except ConversionError as exc:
        est = None; conv_error = str(exc)
    warnings = []
    if not geo_path.exists():
        warnings.append(f'model missing: {geo_rel}')
    if tex_path and not tex_path.exists():
        warnings.append(f'texture missing: {tex_rel}')
    if anim_path and not anim_path.exists():
        warnings.append(f'animation missing: {anim_rel}')
    if mixed['mixed']:
        warnings.append(f"{mixed['mixed']} bone(s) already contain both cubes and poly_mesh")
    if any(b.get('poly_mesh') is not None for b in bones):
        warnings.append('existing poly_mesh data present; the converter merges it into the single per-bone mesh')
    if conv_error:
        warnings.append(f'conversion estimate failed: {conv_error}')
    if est is not None and est.get('converted') == 0 and any(b.get('cubes') for b in bones):
        warnings.append('转换结果为 0 个 mesh：所有有几何的骨骼都被保护或跳过；拒绝写 model_type=mesh')
    if uv_rotation_faces:
        notes.append(f'{uv_rotation_faces} 个逐面 UV 含 uv_rotation；TaCZ FaceItem 不读取该字段，转换器按游戏行为忽略它')
    if fast and ref.animation_id:
        notes.append('快速审计：未加载动画 JSON；转换阶段按原文件保留动画，使用 --full-audit 检查动画通道详情')
    if orphan_channels:
        notes.append(f'animation references bones absent from this geometry (TaCZ ignores them): {orphan_channels}')
    if ref.display.get('use_default_animation'):
        notes.append('display uses TaCZ built-in default animation; its channels are not in this pack, so "static" here only means not referenced by pack animations')
    if any(b.get('parent') is None and b.get('cubes') for b in bones):
        notes.append('root-level cube bone(s) exist; protected from cross-bone merging by default')
    verdict = 'READY'
    if warnings or conv_error:
        verdict = 'CAUTION'
    if conv_error or not geo_path.exists() or (tex_path and not tex_path.exists()):
        verdict = 'BLOCKED'
    if est is not None and est.get('converted') == 0 and any(b.get('cubes') for b in bones):
        verdict = 'BLOCKED'
    # Build recommendation from bones, not detail rows: compact audits omit
    # the per-bone table intentionally, but their verdict/counts stay exact.
    convertible = [b for b in bones if (b.get('cubes') or b.get('poly_mesh') is not None)
                   and b['name'] not in protected
                   and (convert_special or b['name'] not in special)]
    convertible_cubes = sum(len(b.get('cubes') or []) for b in convertible)
    if only_bones:
        recommended = 'explicit --bone selection'
    elif len(convertible) <= 2 or convertible_cubes <= 12:
        recommended = 'minimal: convert one safe bone first, then re-run with --strategy safe'
    else:
        recommended = 'safe: convert all non-hand, non-functional bones; keep special cubes'
    return {
        'pack_root': str(pack.root), 'gunpack_namespace': pack.namespace,
        'display_id': ref.display_id, 'index_id': ref.index_id,
        'model_id': ref.model_id, 'model_path': geo_rel, 'model_provider': geo_provider,
        'texture_id': ref.texture_id,
        'texture_path': tex_rel, 'texture_provider': tex_provider,
        'animation_id': ref.animation_id,
        'animation_path': anim_rel, 'animation_provider': anim_provider,
        'texture_size': [tw, th], 'bone_count': len(bones),
        'cube_count': sum(len(b.get('cubes') or []) for b in bones),
        'hand_cubes': sum(len(b.get('cubes') or []) for b in bones if b['name'] in protected),
        'special_cubes': sum(len(b.get('cubes') or []) for b in bones if b['name'] in special),
        'mixed': mixed, 'roots': roots, 'protected': sorted(protected),
        'special': sorted(special), 'orphan_channels': orphan_channels,
        'isolated': isolated, 'merge_groups': merge_groups,
        'rows': rows, 'estimated': est, 'strategy': strategy,
        'skip_bones': list(skip_bones or ()),
        'convert_special': convert_special, 'audit_mode': 'fast' if fast else 'full',
        'detail': bool(detail), 'warnings': warnings,
        'notes': notes, 'verdict': verdict, 'recommended': recommended,
        'display_hash': digest(ref.display_path.read_bytes()) if content_hash else None,
        'model_hash': digest(geo_path.read_bytes()) if content_hash and geo_path.exists() else None,
    }



def blocked_audit(ref, exc, strategy='safe', convert_special=False):
    """A complete audit record for a gun that could not even be inspected.

    Keeping this shape lets the Markdown/JSON/HTML report continue instead of
    aborting the whole pack because one gun references an external namespace.
    """
    return {
        'pack_root': '', 'gunpack_namespace': '',
        'display_id': ref.display_id, 'index_id': ref.index_id,
        'model_id': ref.model_id, 'model_path': '', 'model_provider': None,
        'texture_id': ref.texture_id, 'texture_path': None, 'texture_provider': None,
        'animation_id': ref.animation_id, 'animation_path': None, 'animation_provider': None,
        'texture_size': [0, 0], 'bone_count': 0, 'cube_count': 0,
        'hand_cubes': 0, 'special_cubes': 0,
        'mixed': {'cubes_only': 0, 'mesh_only': 0, 'mixed': 0, 'empty': 0},
        'roots': [], 'protected': [], 'special': [],
        'orphan_channels': [], 'isolated': [], 'merge_groups': [],
        'rows': [], 'estimated': None, 'strategy': strategy,
        'convert_special': convert_special,
        'warnings': [f'无法审计：{exc}'],
        'notes': ['该枪未转换；其余枪械不受影响。'],
        'verdict': 'BLOCKED', 'recommended': '先补齐该枪的模型/贴图/动画依赖',
        'display_hash': '', 'model_hash': None,
    }



def render_markdown(audits, *, tool_version='0.5.5', target='TML 0.1.8 + TML 0.2.1-hotfix'):
    lines = []
    lines.append('# ToMesh 转换就绪度报告')
    lines.append('')
    lines.append(f'- 工具: ToMesh {tool_version}')
    lines.append(f'- 目标运行环境: {target}')
    lines.append('- 版本配对: TML 0.1.8 ↔ TaCZ 1.1.x（官方 0.1.8 JAR 仅作格式基准）；TML 0.2.x ↔ TaCZ 1.2.0（推荐实机组合）')
    lines.append('- 本报告在写入任何转换产物之前生成；`BLOCKED` 时不会写包。')
    lines.append('- 兼容规则: TaCZ 1.1.6/1.2.0 的逐面 UV 对 east/west、up/down 互换读取，转换器已复现；默认反向绕序使 TML VBO 平面法线朝外。')
    lines.append('')
    for a in audits:
        lines.append(f"## {a['display_id']}")
        lines.append('')
        lines.append(f"- 判定: **{a['verdict']}**")
        lines.append(f"- 建议策略: {a['recommended']}")
        lines.append(f"- 模型: `{a['model_id']}` → `{a['model_path']}`")
        lines.append(f"- 贴图: `{a['texture_id']}` → `{a['texture_path']}` ({a['texture_size'][0]:g}×{a['texture_size'][1]:g})")
        lines.append(f"- 动画: `{a['animation_id']}` → `{a['animation_path']}`")
        lines.append(f"- 骨骼 {a['bone_count']}，cube {a['cube_count']}，其中手部/受保护 cube {a['hand_cubes']}，特殊语义 cube {a['special_cubes']}")
        m = a['mixed']
        total = max(1, sum(m.values()))
        lines.append(f"- 混合模型: cube-only {m['cubes_only']} / mesh-only {m['mesh_only']} / mixed {m['mixed']} / empty {m['empty']}（mesh 占比 {100*(m['mesh_only']+m['mixed'])/total:.1f}%）")
        if a['estimated']:
            e = a['estimated']
            lines.append(f"- 预计转换: {e['converted']} 个骨骼 → {e['mesh_objects']} 个 mesh 对象，mesh 顶点 {e['mesh_vertices']}，面 {e['faces']}")
        lines.append(f"- 根骨骼: {', '.join(a['roots']) or '（无）'}")
        lines.append('')
        lines.append('| 骨骼 | 父级 | cube | 动画通道 | 转换 | 标记 | 说明 |')
        lines.append('|---|---|---:|---|---|---|---|')
        converted_names = set((a.get('estimated') or {}).get('converted_bones') or [])
        for r in a['rows']:
            conv = '是' if r['name'] in converted_names else ('—' if not r['cubes'] else '否')
            flags = ', '.join(r['flags']) or ''
            note = '静态（包内动画未引用）' if r['static'] and r['cubes'] else ''
            lines.append(f"| `{r['name']}` | `{r['parent'] or '—'}` | {r['cubes']} | {', '.join(r['channels']) or '—'} | {conv} | {flags} | {note} |")
        lines.append('')
        if a['merge_groups']:
            lines.append('### 骨骼合并分析')
            lines.append('')
            lines.append('以下骨骼在所有包内动画中的通道签名相同。即使如此，默认 **不做跨骨骼合并**：合并会改变骨骼名字、pivot 与运行时查找路径，动画/配件/可见性依赖这些名字。')
            lines.append('')
            for g in a['merge_groups']:
                lines.append(f"- {', '.join('`'+b+'`' for b in g['bones'])}；同父级={g['same_parent']}，静止局部变换相同={g['identical_rest_local']}，建议合并=否")
            lines.append('')
        if a['warnings']:
            lines.append('### 风险与警告')
            lines.append('')
            for w in a['warnings']:
                lines.append(f'- {w}')
            lines.append('')
        if a.get('notes'):
            lines.append('### 说明')
            lines.append('')
            for n in a['notes']:
                lines.append(f'- {n}')
            lines.append('')
        if a['isolated']:
            lines.append(f"- 孤立 cube: {', '.join(a['isolated'])}")
            lines.append('')
        lines.append('### 决策依据')
        lines.append('')
        lines.append('- 手部及手部后代、功能语义骨骼（ocular/division/scope/muzzle/magazine/bullet/laser 等）默认保留 cube；需要更激进转换时用 `--convert-special`，但必须先做游戏内 A/B。')
        lines.append('- 每个被转换骨骼只生成一个 `poly_mesh` 对象；不跨骨骼合并，避免破坏动画通道、pivot 和运行时骨骼查找。')
        lines.append('- 静态骨骼（包内动画未引用）仍保留原骨骼边界；它们可被更激进地合并，但收益只是减少 mesh 对象数，风险是改变运行时结构，默认不做。')
        lines.append('- 输出只含三角形/四边形；所有 cube 生成四边形，既有 n-gon 在输出前 ear-clipping 三角化。')
        lines.append('- 转换不会修改动画 JSON、贴图、index/data 或骨骼名字/父子关系；standard 会回读最终 ZIP，strict 才逐字节核对未修改文件。')
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'
