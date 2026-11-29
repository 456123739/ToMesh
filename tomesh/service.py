"""Service layer shared by the Tk desktop app and the CLI.

The GUI never imports conversion internals directly; it calls these functions
in a worker thread. All returned paths point inside the caller-provided output
directory, never into the source pack.
"""
from __future__ import annotations
import copy
import hashlib
import html
import json
import shutil
import tempfile
from pathlib import Path

from .audit import audit_gun, blocked_audit, render_markdown
from .jsonio import ConversionError, digest, dumps, loads, write_json
from .model import (MaterializedPack, convert_geometry, load_pack,
                    parse_geometry, write_pack)
from .verify import verify_conversion, verify_zip

VERSION = '0.2.0'


def _progress(progress, message, current=0, total=0):
    if progress:
        try:
            progress(message, current, total)
        except TypeError:
            progress(message)


def _cancelled(cancel):
    return bool(cancel is not None and cancel.is_set())


def scan_candidates(base: Path) -> list[Path]:
    base = Path(base).resolve()
    found = []
    if base.is_file() and base.suffix.lower() == '.zip':
        return [base]
    if not base.is_dir():
        return []
    for p in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if p.name == 'ToMesh-output':
            continue
        if p.is_file() and p.suffix.lower() == '.zip':
            found.append(p)
        elif p.is_dir() and (p / 'gunpack.meta.json').is_file():
            found.append(p)
    return found


def _gun_record(ref, audit):
    name = ref.index_id
    try:
        if ref.index_path and ref.index_path.is_file():
            idx = loads(ref.index_path.read_bytes())
            if isinstance(idx.get('name'), str):
                name = idx['name']
    except Exception:
        pass
    est = audit.get('estimated') or {}
    reason = ''
    if audit.get('warnings'):
        reason = '；'.join(str(x) for x in audit['warnings'])
    elif audit.get('notes'):
        reason = '；'.join(str(x) for x in audit['notes'][:2])
    return {
        'id': ref.index_id,
        'display_id': ref.display_id,
        'name': name,
        'cubes': audit.get('cube_count', 0),
        'bones': audit.get('bone_count', 0),
        'mesh_vertices': est.get('mesh_vertices', 0),
        'meshes': est.get('mesh_objects', 0),
        'verdict': audit.get('verdict', 'UNKNOWN'),
        'reason': reason,
        'estimated': est,
        'warnings': list(audit.get('warnings') or []),
        'notes': list(audit.get('notes') or []),
    }


def inspect_pack(source: Path, strategy: str = 'safe', progress=None, cancel=None) -> dict:
    source = Path(source).resolve()
    with MaterializedPack(source) as root:
        pack = load_pack(root)
        refs = [d for d in pack.displays if d.kind == 'gun']
        guns = []
        total = len(refs)
        _progress(progress, f'发现 {total} 把枪，开始逐枪审计', 0, total)
        for i, ref in enumerate(refs):
            if _cancelled(cancel):
                raise ConversionError('已取消')
            try:
                audit = audit_gun(pack, ref, strategy=strategy)
            except ConversionError as exc:
                audit = blocked_audit(ref, exc, strategy=strategy)
            guns.append(_gun_record(ref, audit))
            _progress(progress, f'审计 {ref.index_id}（{i+1}/{total}）', i + 1, total)
        warnings = list(pack.warnings)
        return {
            'tool': VERSION,
            'source': str(source),
            'namespace': pack.namespace,
            'strategy': strategy,
            'guns': guns,
            'warnings': warnings,
            'ready': sum(1 for g in guns if g['verdict'] == 'READY'),
            'caution': sum(1 for g in guns if g['verdict'] == 'CAUTION'),
            'blocked': sum(1 for g in guns if g['verdict'] == 'BLOCKED'),
        }


def _convert_ref(pack, ref, strategy):
    if not ref.model_id:
        raise ConversionError(f'{ref.display_id}: no model')
    if ref.model_id.lower().endswith('.json'):
        raise ConversionError(f'{ref.display_id}: model id must not end in .json')
    src_geo = pack.geo_path(ref.model_id)
    info = parse_geometry(pack.read_json(src_geo), str(src_geo.relative_to(pack.root)))
    new_doc, stats = convert_geometry(info, strategy=strategy)
    if stats['converted'] == 0:
        raise ConversionError(f'{ref.display_id}: 0 meshes after conversion')
    ns, path = ref.model_id.split(':', 1)
    new_model = f'{ns}:{path}_mesh'
    new_rel = Path('assets') / ns / 'geo_models' / (path + '_mesh.json')
    display = copy.deepcopy(ref.display)
    display['model'] = new_model
    display['model_type'] = 'mesh'
    return {
        'ref': ref,
        'display_rel': ref.display_path.relative_to(pack.root).as_posix(),
        'new_geo_rel': new_rel.as_posix(),
        'old_model': ref.model_id,
        'new_model': new_model,
        'display': display,
        'geo': new_doc,
        'stats': stats,
        'source_info': info,
    }


def _write_html(path: Path, result: dict, inspection: dict):
    def esc(x):
        return html.escape(str(x))
    rows = []
    for g in (inspection.get('guns') or result.get('guns', [])):
        rows.append('<tr class="{v}"><td>{id}</td><td>{name}</td><td>{cubes}</td>'
                    '<td>{bones}</td><td>{verts}</td><td>{v}</td><td>{why}</td></tr>'.format(
                        v=esc(g.get('verdict', '')).lower(), id=esc(g.get('id', '')),
                        name=esc(g.get('name', '')), cubes=esc(g.get('cubes', '')),
                        bones=esc(g.get('bones', '')), verts=esc(g.get('mesh_vertices', '')),
                        why=esc(g.get('reason', '') or '-')))
    checks = []
    for c in result.get('checks', []):
        checks.append('<tr class="{k}"><td>{n}</td><td>{d}</td></tr>'.format(
            k='ok' if c.get('ok') else 'bad', n=esc(c.get('name', '')),
            d=esc(c.get('detail', ''))))
    visual = []
    for v in result.get('visual', []):
        if v.get('image') and Path(v['image']).is_file():
            try:
                rel = Path(v['image']).resolve().relative_to(path.parent.resolve()).as_posix()
            except ValueError:
                rel = Path(v['image']).as_uri()
            visual.append(f'<figure><img src="{esc(rel)}" loading="lazy">'
                          f'<figcaption>{esc(v.get("pose"))} / {esc(v.get("view"))} · '
                          f'MAE {float(v.get("mae", 0)):.5f} · 差异 {float(v.get("mismatch_fraction", 0))*100:.2f}%'
                          f'</figcaption></figure>')
    warnings = ''.join(f'<li>{esc(w)}</li>' for w in result.get('warnings', []))
    path.write_text(f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>ToMesh 转换报告</title>
<style>
body{{font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;max-width:1180px;margin:32px auto;padding:0 18px;color:#182230;background:#f5f7fa}}
h1{{font-size:30px;margin:0 0 6px}} .sub{{color:#536174;margin-bottom:24px}}
.card{{background:#fff;border:1px solid #d6dee8;border-radius:10px;padding:18px;margin:16px 0}}
table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{border-bottom:1px solid #e6edf5;padding:8px;text-align:left;vertical-align:top}}
th{{background:#f0f4f9}}tr.blocked td{{color:#a82525}}tr.caution td{{color:#8a5500}}tr.bad td{{background:#fff2f2}}tr.ok td{{background:#f3fbf5}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}}figure{{margin:0;background:#fff;border:1px solid #d6dee8;border-radius:8px;overflow:hidden}}img{{width:100%;display:block}}figcaption{{padding:7px;color:#536174;font-size:12px}}
code{{background:#eef2f7;padding:1px 5px;border-radius:4px}} .ok{{color:#17633c}} .bad{{color:#a82525}}
</style>
<h1>ToMesh 转换报告</h1>
<div class="sub">源包 <code>{esc(result.get('source', ''))}</code> · 策略 <code>{esc(result.get('strategy', ''))}</code> · 输出 <code>{esc(result.get('output_zip', ''))}</code></div>
<div class="card"><b>源包未被修改。</b> 输出位于独立目录，不会自动替换原枪包，也不会自动激活。<br>
命名空间：<code>{esc(inspection.get('namespace', ''))}</code> · 枪械：{len(inspection.get('guns', []))} · 已转换：{result.get('converted_guns', 0)}<br>
结构/几何检查：{sum(1 for c in result.get('checks', []) if c.get('ok'))} 通过 / {sum(1 for c in result.get('checks', []) if not c.get('ok'))} 失败</div>
<div class="card"><h2>逐枪结果</h2><table><thead><tr><th>ID</th><th>名称</th><th>Cube</th><th>骨骼</th><th>Mesh 顶点</th><th>判定</th><th>原因/说明</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
<div class="card"><h2>警告</h2><ul>{warnings or '<li>无</li>'}</ul></div>
<div class="card"><h2>结构 / 几何检查</h2><table><thead><tr><th>检查</th><th>结果</th></tr></thead><tbody>{''.join(checks)}</tbody></table></div>
<div class="card"><h2>离线视觉 A/B（辅助，不是正确性证明）</h2><div class="grid">{''.join(visual) or '<p>本次未生成或视觉渲染不可用。</p>'}</div></div>
<div class="card"><h2>必须实机验证</h2>此报告只证明解析、索引、UV、几何回读和结构一致性；不能证明 Minecraft 的 GL 状态、VBO 上传、光影、动画控制器或手部功能渲染。请按 README 做游戏内 A/B。</div>
</html>''', encoding='utf-8')


def convert_pack(source: Path, output_dir: Path, gun_ids: list[str] | None = None,
                 strategy: str = 'safe', visual: bool = True,
                 progress=None, cancel=None) -> dict:
    source = Path(source).resolve()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if source.is_dir() and (output_dir == source or source in output_dir.parents):
        raise ConversionError('输出目录不能位于源枪包内部')
    with MaterializedPack(source) as root:
        pack = load_pack(root)
        refs = [d for d in pack.displays if d.kind == 'gun']
        wanted = set(gun_ids or [])
        if wanted:
            refs = [r for r in refs if r.index_id in wanted or r.display_id in wanted
                    or r.display_id.split(':', 1)[-1] in wanted]
        if not refs:
            raise ConversionError('没有匹配的枪械')
        audits, converted, warnings = [], [], []
        total = len(refs)
        for i, ref in enumerate(refs):
            if _cancelled(cancel):
                raise ConversionError('已取消')
            try:
                audit = audit_gun(pack, ref, strategy=strategy)
            except ConversionError as exc:
                audit = blocked_audit(ref, exc, strategy=strategy)
            audits.append(audit)
            if audit['verdict'] == 'BLOCKED':
                warnings.append(f'{ref.index_id}: {audit["warnings"][0] if audit["warnings"] else "BLOCKED"}')
                _progress(progress, f'跳过 {ref.index_id}（BLOCKED）', i + 1, total)
                continue
            try:
                c = _convert_ref(pack, ref, strategy)
            except ConversionError as exc:
                warnings.append(f'{ref.index_id}: 转换失败：{exc}')
                _progress(progress, f'跳过 {ref.index_id}（{exc}）', i + 1, total)
                continue
            converted.append((ref, c))
            _progress(progress, f'转换 {ref.index_id}（{i+1}/{total}）', i + 1, total)
        if not converted:
            raise ConversionError('没有可转换枪械：' + ('；'.join(warnings) or '全部被跳过'))
        label = converted[0][0].index_id if len(converted) == 1 else f'{len(converted)}guns'
        out_zip = output_dir / f'{source.stem}-{label}-{strategy}.zip'
        modified = {}
        for ref, c in converted:
            modified[c['display_rel']] = c['display']
            modified[c['new_geo_rel']] = c['geo']
        write_pack(pack.root, out_zip, modified)
        _progress(progress, f'已写入 {out_zip.name}，开始独立验证', total, total)
        checks = verify_zip(out_zip, {})
        with MaterializedPack(out_zip) as out_root:
            out_pack = load_pack(out_root)
            # verify_conversion expects dict keyed by display_id with converted data
            conv_map = {ref.display_id: c for ref, c in converted}
            checks.extend(verify_conversion(pack, out_pack, audits, conv_map))
            visual_results = []
            if visual:
                try:
                    from .visual import render_ab
                except Exception as exc:
                    warnings.append(f'视觉渲染不可用：{exc}')
                    render_ab = None
                if render_ab:
                    for ref, c in converted:
                        if _cancelled(cancel):
                            raise ConversionError('已取消')
                        try:
                            out_info = parse_geometry(out_pack.read_json(out_pack.geo_path(c['new_model'])))
                            tex = out_pack.texture_path(ref.texture_id) if ref.texture_id else None
                            if not tex or not tex.exists():
                                warnings.append(f'{ref.index_id}: 贴图缺失，跳过视觉')
                                continue
                            visual_results.extend(render_ab(
                                c['source_info'], out_info, tex,
                                output_dir / 'visual' / ref.index_id, size=400))
                        except Exception as exc:
                            warnings.append(f'{ref.index_id}: 视觉渲染失败 {exc}')
            ok = all(ch.get('ok') for ch in checks) and bool(converted)
            gun_rows = []
            for ref, c in converted:
                a = next((x for x in audits if x['display_id'] == ref.display_id), {})
                gun_rows.append(_gun_record(ref, a))
            report = {
                'tool': VERSION, 'source': str(source), 'strategy': strategy,
                'output_zip': str(out_zip), 'sha256': digest(out_zip.read_bytes()),
                'converted_guns': len(converted), 'guns': gun_rows,
                'checks': checks, 'warnings': warnings, 'visual': visual_results,
                'ok': ok,
            }
            report_json = output_dir / 'report.json'
            write_json(report_json, report)
            report_html = output_dir / 'report.html'
            # Reuse the audits already computed above; a second full inspect
            # would double the wait for a 25-gun pack.
            inspection = {'namespace': pack.namespace,
                          'guns': [_gun_record(ref, a) for ref, a in zip(refs, audits)]}
            _write_html(report_html, report, inspection)
            return {
                'ok': ok, 'output_zip': str(out_zip),
                'report_html': str(report_html), 'report_json': str(report_json),
                'warnings': warnings, 'converted_guns': len(converted),
                'checks': checks, 'visual': visual_results,
            }
