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
import re
import shutil
import tempfile
import time
from pathlib import Path

from .audit import audit_gun, blocked_audit, render_markdown
from .install import install_converted_pack
from .jsonio import ConversionError, digest, dumps, loads, write_json
from .model import (MaterializedPack, convert_geometry, load_pack,
                    parse_geometry, validate_conversion_ref, write_pack)
from .parallel import audit_to_results, convert_to_staging, effective_workers
from .verify import verify_conversion, verify_staged_conversion, verify_zip

VERSION = '0.5.5'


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
            if p.stem.lower().endswith('-mesh'):
                continue  # already converted output; never audit it as a source
            found.append(p)
        elif p.is_dir() and (p / 'gunpack.meta.json').is_file():
            found.append(p)
    return found


class ProviderWorkspace:
    """Materialize a set of packs so cross-pack resources can be resolved.

    The source pack is always searched first. Other packs are only providers:
    they are never written to, and their assets are not copied into the
    converted pack.
    """

    def __init__(self, sources):
        self.sources = [Path(s).resolve() for s in sources]
        self.contexts = []
        self.roots = []

    def __enter__(self):
        for source in self.sources:
            context = MaterializedPack(source)
            try:
                root = context.__enter__()
                pack = load_pack(root)
            except Exception:
                context.__exit__(None, None, None)
                continue
            self.contexts.append(context)
            self.roots.append((source, Path(pack.root).resolve()))
        return self.roots

    def __exit__(self, exc_type, exc, tb):
        for context in reversed(self.contexts):
            try:
                context.__exit__(exc_type, exc, tb)
            except Exception:
                pass
        self.contexts.clear()
        return False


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



def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()

def _source_signature(path: Path):
    """Content signature for safe GUI audit-cache reuse.

    ZIPs are immutable source files from the converter's perspective, so a
    full SHA-256 is cheap compared with parsing/conversion and prevents the
    same-size/same-mtime replacement edge case. Directory packs deliberately
    disable reuse because their members can change independently.
    """
    path = Path(path).resolve()
    if not path.is_file():
        return None
    return f'sha256:{_file_digest(path)}'


def _ref_payload(ref):
    return {
        'kind': ref.kind, 'index_id': ref.index_id, 'display_id': ref.display_id,
        'display_path': str(ref.display_path), 'display': ref.display,
        'model_id': ref.model_id, 'texture_id': ref.texture_id,
        'animation_id': ref.animation_id, 'data_id': ref.data_id,
        'index_path': str(ref.index_path) if ref.index_path else None,
    }


def _compact_audit(audit):
    """Return only fields needed for the bulk GUI/report path."""
    keys = ('display_id', 'index_id', 'model_id', 'model_path', 'model_provider',
            'texture_id', 'texture_path', 'texture_provider', 'animation_id',
            'animation_path', 'animation_provider', 'texture_size',
            'bone_count', 'cube_count', 'hand_cubes', 'special_cubes', 'mixed',
            'roots', 'protected', 'special', 'estimated', 'strategy',
            'skip_bones', 'convert_special', 'audit_mode', 'warnings', 'notes', 'verdict',
            'recommended', 'detail', 'rows', 'merge_groups', 'isolated')
    result = {key: audit.get(key) for key in keys}
    # render_markdown remains useful for compact fast reports; empty detail
    # sections are explicit rather than causing a KeyError or implying that
    # animation-channel analysis was performed.
    result['rows'] = result.get('rows') or []
    result['merge_groups'] = result.get('merge_groups') or []
    result['isolated'] = result.get('isolated') or []
    return result


def _ref_matches(ref, selector: str) -> bool:
    norm = selector.split(':', 1)[-1]
    model_tail = ref.model_id.split(':', 1)[-1] if ref.model_id else ''
    candidates = {
        ref.index_id, ref.display_id, ref.display_id.split(':', 1)[-1],
        ref.stem, model_tail, Path(model_tail).name if model_tail else '',
    }
    return norm in candidates or selector in candidates


def _audit_refs(pack, refs, strategy, *, fast=True, detail=False, workers=None,
                progress=None, cancel=None, only_bones=None, skip_bones=None,
                convert_special=False):
    """Audit selected refs, using bounded processes only for bulk fast mode."""
    count = effective_workers(workers, task_count=max(1, len(refs)))
    if fast and not detail and len(refs) >= 8 and count > 1:
        tasks = [{
            'index': index, 'root': str(pack.root), 'namespace': pack.namespace,
            'resource_roots': [str(p) for p in pack.resource_roots[1:]],
            'ref': _ref_payload(ref), 'strategy': strategy,
            'only_bones': only_bones, 'skip_bones': skip_bones,
            'convert_special': convert_special,
        } for index, ref in enumerate(refs)]
        audits = audit_to_results(tasks, workers=workers, progress=progress, cancel=cancel)
        for index, audit in enumerate(audits):
            if not isinstance(audit, dict) or not audit.get('display_id') or 'verdict' not in audit:
                audits[index] = blocked_audit(
                    refs[index], ConversionError('审计 worker 无完整结果'), strategy=strategy)
        return audits
    audits = []
    total = len(refs)
    for index, ref in enumerate(refs, 1):
        if _cancelled(cancel):
            raise ConversionError('已取消')
        try:
            validate_conversion_ref(ref)
            audit = audit_gun(pack, ref, strategy=strategy, only_bones=only_bones,
                              skip_bones=skip_bones, convert_special=convert_special,
                              fast=fast, detail=detail,
                              content_hash=not fast)
        except Exception as exc:
            audit = blocked_audit(ref, exc, strategy=strategy)
        audits.append(audit)
        _progress(progress, f'审计 {ref.index_id}（{index}/{total}）', index, total)
    return audits

def inspect_pack(source: Path, strategy: str = 'safe', progress=None, cancel=None,
                 *, fast=True, detail=False, workers=None, only_bones=None,
                 skip_bones=None, convert_special=False, gun_ids=None,
                 resource_roots=None) -> dict:
    """Audit a pack with a bounded-memory fast profile by default."""
    source = Path(source).resolve()
    started = time.perf_counter()
    with MaterializedPack(source) as root:
        pack = load_pack(root, resource_roots=resource_roots)
        pack.geometry_cache_limit = 8
        refs = [d for d in pack.displays if d.kind == 'gun']
        wanted = set(gun_ids or [])
        if wanted:
            refs = [r for r in refs if any(_ref_matches(r, selector) for selector in wanted)]
        if not refs:
            raise ConversionError('没有匹配的枪械')
        total = len(refs)
        count = effective_workers(workers, task_count=max(1, total))
        _progress(progress, f'发现 {total} 把枪，开始{("完整" if not fast else "快速")}审计（{count} workers）', 0, total)
        audits = _audit_refs(pack, refs, strategy, fast=fast, detail=detail,
                             workers=workers, progress=progress, cancel=cancel,
                             only_bones=only_bones, skip_bones=skip_bones,
                             convert_special=convert_special)
        guns = [_gun_record(ref, audit) for ref, audit in zip(refs, audits)]
        elapsed = time.perf_counter() - started
        _progress(progress, f'审计完成：READY {sum(g["verdict"] == "READY" for g in guns)} / '
                           f'CAUTION {sum(g["verdict"] == "CAUTION" for g in guns)} / '
                           f'BLOCKED {sum(g["verdict"] == "BLOCKED" for g in guns)}，耗时 {elapsed:.1f}s', total, total)
        return {
            'tool': VERSION, 'source': str(source),
            'source_signature': _source_signature(source), 'namespace': pack.namespace,
            'strategy': strategy, 'audit_mode': 'full' if not fast else 'fast',
            'guns': guns, 'audits': [_compact_audit(a) if fast else a for a in audits],
            'warnings': list(pack.warnings),
            'ready': sum(1 for g in guns if g['verdict'] == 'READY'),
            'caution': sum(1 for g in guns if g['verdict'] == 'CAUTION'),
            'blocked': sum(1 for g in guns if g['verdict'] == 'BLOCKED'),
            'elapsed_seconds': round(elapsed, 3),
        }

def _convert_ref(pack, ref, strategy):
    if not ref.model_id:
        raise ConversionError(f'{ref.display_id}: no model')
    if ref.model_id.lower().endswith('.json'):
        raise ConversionError(f'{ref.display_id}: model id must not end in .json')
    src_geo = pack.geo_path(ref.model_id)
    src_rel, _src_provider = pack.resource_rel(src_geo)
    info = parse_geometry(pack.read_json(src_geo), src_rel)
    new_doc, stats = convert_geometry(info, strategy=strategy)
    if stats['converted'] == 0:
        raise ConversionError(f'{ref.display_id}: 0 meshes after conversion')
    _model_ns, path = ref.model_id.split(':', 1)
    display_ns = ref.display_id.split(':', 1)[0]
    new_model = f'{display_ns}:{path}_mesh'
    new_rel = Path('assets') / display_ns / 'geo_models' / (path + '_mesh.json')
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
    installation = result.get('installation') or {}
    if installation:
        action = installation.get('original_action')
        action_text = {'archived': '原枪包已移入 ToMesh-originals',
                       'trashed': '原枪包已移入回收站',
                       'archived_fallback': '回收站失败，原枪包已改为归档'}.get(action, action or '')
        old_count = len(installation.get('trashed_old_originals') or [])
        install_html = (f'<div class="card"><h2>安装结果</h2>'
                        f'已安装：<code>{esc(installation.get("installed_zip", ""))}</code><br>'
                        f'{esc(action_text)}'
                        + (f'<br>旧原枪包移入回收站：{old_count} 个' if old_count else '')
                        + f'<br>原枪包备份目录：<code>{esc(installation.get("originals_dir", ""))}</code></div>')
        source_note = '转换包已安装到 tacz；原枪包已按设置归档或回收。'
    else:
        install_html = ''
        source_note = '源包未被修改；输出位于独立目录。'
    if result.get('installation_error'):
        source_note = '安装失败，源枪包已保留；转换包仍在独立输出目录。'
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
<div class="card"><b>{esc(source_note)}</b><br>
命名空间：<code>{esc(inspection.get('namespace', ''))}</code> · 枪械：{len(inspection.get('guns', []))} · 已转换：{result.get('converted_guns', 0)}<br>
结构/几何检查：{sum(1 for c in result.get('checks', []) if c.get('ok'))} 通过 / {sum(1 for c in result.get('checks', []) if not c.get('ok'))} 失败</div>
{install_html}
<div class="card"><h2>逐枪结果</h2><table><thead><tr><th>ID</th><th>名称</th><th>Cube</th><th>骨骼</th><th>Mesh 顶点</th><th>判定</th><th>原因/说明</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
<div class="card"><h2>警告</h2><ul>{warnings or '<li>无</li>'}</ul></div>
<div class="card"><h2>结构 / 几何检查</h2><table><thead><tr><th>检查</th><th>结果</th></tr></thead><tbody>{''.join(checks)}</tbody></table></div>
<div class="card"><h2>离线视觉 A/B（辅助，不是正确性证明）</h2><div class="grid">{''.join(visual) or '<p>本次未生成或视觉渲染不可用。</p>'}</div></div>
<div class="card"><h2>必须实机验证</h2>此报告只证明解析、索引、UV、几何回读和结构一致性；不能证明 Minecraft 的 GL 状态、VBO 上传、光影、动画控制器或手部功能渲染。请按 README 做游戏内 A/B。</div>
</html>''', encoding='utf-8')


def _zip_entry_checks(zip_path: Path, converted: list[tuple], checks: list[dict]):
    """Verify final ZIP contains the exact staged/display bytes we intended."""
    import zipfile

    def digest_bytes(data):
        return hashlib.sha256(data).hexdigest()

    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            for ref, c in converted:
                display_name, geo_name = c['display_rel'], c['new_geo_rel']
                for name in (display_name, geo_name):
                    checks.append({'name': f'output entry exists: {name}',
                                   'ok': name in names,
                                   'detail': '' if name in names else 'missing'})
                if display_name in names:
                    expected_display = dumps(c['display'], pretty=False)
                    actual_display = zf.read(display_name)
                    checks.append({'name': f'{ref.index_id}: display bytes preserved',
                                   'ok': actual_display == expected_display,
                                   'detail': '' if actual_display == expected_display else 'content hash mismatch'})
                stage = Path(c.get('stage_geo', ''))
                if geo_name in names and stage.is_file():
                    expected_hash = _file_digest(stage)
                    actual_hash = hashlib.sha256()
                    with zf.open(geo_name) as stream:
                        for chunk in iter(lambda: stream.read(1 << 20), b''):
                            actual_hash.update(chunk)
                    actual_hash = actual_hash.hexdigest()
                    checks.append({'name': f'{ref.index_id}: staged geo bytes preserved',
                                   'ok': actual_hash == expected_hash,
                                   'detail': '' if actual_hash == expected_hash else 'content hash mismatch'})
    except Exception as exc:
        checks.append({'name': 'output changed entries readable', 'ok': False, 'detail': str(exc)})


def _assert_destination_safe(source: Path, destination: Path, label: str, *, allow_source_parent=True):
    """Reject writes into a directory source or over a ZIP source."""
    source = Path(source).resolve()
    destination = Path(destination).resolve()
    if source.is_dir() and (destination == source or source in destination.parents):
        raise ConversionError(f'{label}不能位于源枪包内部')
    if source.is_file() and destination == source:
        raise ConversionError(f'{label}不能覆盖源枪包')
    if destination.exists() and destination.is_file() and source.exists():
        try:
            if destination.samefile(source):
                raise ConversionError(f'{label}不能覆盖源枪包')
        except OSError:
            pass
    return destination


def convert_pack(source: Path, output_dir: Path, gun_ids: list[str] | None = None,
                 strategy: str = 'safe', visual: bool = False,
                 progress=None, cancel=None, *, workers=None,
                 verify_mode: str = 'standard', full_audit: bool = False,
                 only_bones=None, skip_bones=None, convert_special=False,
                 reverse_winding=True, output_path: Path | None = None,
                 report_dir: Path | None = None, visual_dir: Path | None = None,
                 audit_cache=None, audit_source: Path | None = None,
                 audit_signature=None, install_to: Path | None = None,
                 archive_dir: Path | None = None, trash_original: bool = False,
                 trash_archived: bool = False, resource_roots=None) -> dict:
    """Low-memory bulk conversion: fast audit, bounded workers, staged JSON.

    Standard verification checks every generated mesh schema, UV range, bone
    routing, protection and output ZIP CRC. Strict mode additionally extracts
    and reruns full cube bake comparison plus untouched-file hashes.
    """
    if verify_mode not in ('none', 'standard', 'strict'):
        raise ConversionError(f'unknown verify mode: {verify_mode!r}')
    source = Path(source).resolve()
    requested_output = Path(output_path).resolve() if output_path is not None else None
    if requested_output is not None:
        if requested_output.exists() and requested_output.is_dir():
            raise ConversionError('输出 ZIP 路径是目录')
        _assert_destination_safe(source, requested_output, '输出 ZIP')
    output_dir = _assert_destination_safe(source, Path(output_dir), '输出目录')
    output_dir.mkdir(parents=True, exist_ok=True)
    if report_dir is not None:
        _assert_destination_safe(source, Path(report_dir), '报告目录')
    if visual_dir is not None:
        _assert_destination_safe(source, Path(visual_dir), '视觉目录')
    if install_to is not None:
        _assert_destination_safe(source, Path(install_to), '安装目录')
        if not Path(install_to).is_dir():
            raise ConversionError(f'安装目录不存在: {install_to}')
    started = time.perf_counter()
    timing = {}
    stage_root = None
    try:
        with MaterializedPack(source) as root:
            pack = load_pack(root, resource_roots=resource_roots)
            pack.geometry_cache_limit = 8
            refs = [d for d in pack.displays if d.kind == 'gun']
            wanted = set(gun_ids or [])
            if wanted:
                refs = [r for r in refs if any(_ref_matches(r, selector) for selector in wanted)]
            if not refs:
                raise ConversionError('没有匹配的枪械')
            total = len(refs)
            work_total = max(1, total * 2 + 3)
            def audit_progress(message, current=0, _total=0):
                _progress(progress, f'[审计] {message}', current, work_total)
            audit_started = time.perf_counter()
            cached = {}
            if (audit_cache and not full_audit and not only_bones and audit_source is not None and
                    Path(audit_source).resolve() == source and
                    audit_signature is not None and audit_signature == _source_signature(source)):
                cached = {a.get('display_id'): a for a in audit_cache
                          if isinstance(a, dict) and a.get('audit_mode') == 'fast'
                          and a.get('strategy') == strategy
                          and a.get('skip_bones') == list(skip_bones or ())
                          and bool(a.get('convert_special')) == bool(convert_special)}
            if cached and all(ref.display_id in cached for ref in refs):
                audits = [cached[ref.display_id] for ref in refs]
                _progress(progress, f'[审计] 复用已有快速审计结果（{len(audits)} 把）', total, work_total)
            else:
                audits = _audit_refs(pack, refs, strategy, fast=not full_audit,
                                     detail=full_audit, workers=workers,
                                     progress=audit_progress, cancel=cancel,
                                     only_bones=only_bones, skip_bones=skip_bones,
                                     convert_special=convert_special)
            timing['audit_seconds'] = round(time.perf_counter() - audit_started, 3)
            warnings = list(pack.warnings)
            for ref, audit in zip(refs, audits):
                for warning in audit.get('warnings') or []:
                    text = f'{ref.index_id}: {warning}'
                    if text not in warnings:
                        warnings.append(text)
            candidates = []
            for ref, audit in zip(refs, audits):
                if audit.get('verdict') == 'BLOCKED':
                    reason = audit.get('warnings') or ['BLOCKED']
                    warnings.append(f'{ref.index_id}: {reason[0]}')
                    continue
                candidates.append((ref, audit))
            if not candidates:
                raise ConversionError('没有可转换枪械：' + ('；'.join(warnings) or '全部被跳过'))
            # Emit readiness before any conversion/output work. This is both a
            # user-visible log artifact and a recoverable audit checkpoint.
            label_preview = candidates[0][0].index_id if len(candidates) == 1 else f'{len(candidates)}guns'
            readiness_root = Path(report_dir).resolve() if report_dir else output_dir
            readiness_root.mkdir(parents=True, exist_ok=True)
            readiness = readiness_root / f'{source.stem}-{label_preview}-{strategy}-readiness.md'
            readiness.write_text(render_markdown(audits, tool_version=VERSION), encoding='utf-8')
            _progress(progress, f'[审计] 就绪报告已写入 {readiness.name}', total, work_total)

            stage_root = Path(tempfile.mkdtemp(prefix='.tomesh-stage-', dir=str(output_dir)))
            unique = {}
            for ref, _audit in candidates:
                unique.setdefault(ref.model_id, ref)
            tasks = []
            for index, (model_id, ref) in enumerate(unique.items()):
                tasks.append({
                    'key': model_id, 'display_id': ref.index_id,
                    'source_geo': str(pack.geo_path(model_id)),
                    'stage_geo': str(stage_root / f'{index:06d}.json'),
                    'strategy': strategy, 'only_bones': only_bones,
                    'skip_bones': skip_bones, 'convert_special': convert_special,
                    'reverse_winding': reverse_winding,
                })
            def convert_progress(message, current=0, _total=0):
                _progress(progress, f'[转换] {message}', total + current, work_total)
            convert_started = time.perf_counter()
            staged = convert_to_staging(tasks, workers=workers,
                                        progress=convert_progress, cancel=cancel)
            timing['convert_seconds'] = round(time.perf_counter() - convert_started, 3)
            converted = []
            conv_by_display = {}
            failed_candidates = []
            # Convert each unique model once, but require every selected READY
            # display to have a successful staged result. Never silently emit a
            # partial pack with an overall PASS.
            for ref, audit in candidates:
                result = staged.get(ref.model_id)
                if not result:
                    failed_candidates.append(ref.index_id)
                    warnings.append(f'{ref.index_id}: 转换失败（worker 无输出）')
                    continue
                _model_ns, path = ref.model_id.split(':', 1)
                display_ns = ref.display_id.split(':', 1)[0]
                new_model = f'{display_ns}:{path}_mesh'
                new_rel = Path('assets') / display_ns / 'geo_models' / (path + '_mesh.json')
                display = copy.deepcopy(ref.display)
                display['model'] = new_model
                display['model_type'] = 'mesh'
                c = {
                    'display_rel': ref.display_path.relative_to(pack.root).as_posix(),
                    'new_geo_rel': new_rel.as_posix(), 'old_model': ref.model_id,
                    'new_model': new_model, 'display': display,
                    'stage_geo': result['stage_geo'], 'stats': result['stats'],
                    'source_bones': result.get('source_bones'),
                    'geometry_checks': result.get('geometry_checks') or [],
                    'normal_sign': result.get('normal_sign', 1),
                }
                converted.append((ref, c)); conv_by_display[ref.display_id] = c
            if failed_candidates:
                raise ConversionError('部分枪械转换失败，已拒绝写入不完整产物：' + ', '.join(failed_candidates))
            if not converted:
                raise ConversionError('没有可转换枪械：' + ('；'.join(warnings) or 'worker 全部失败'))
            # Never overwrite a pre-existing *_mesh geometry in the source
            # pack. It may belong to a previous conversion or another display;
            # requiring an explicit clean source preserves source integrity.
            collisions = [c['new_geo_rel'] for _ref, c in converted
                          if (pack.root / c['new_geo_rel']).exists()]
            if collisions:
                raise ConversionError('输出 mesh 路径已存在，拒绝覆盖源资源：' + ', '.join(collisions[:8]))

            checks = [] if verify_mode == 'none' else verify_staged_conversion(pack, audits, conv_by_display)
            if verify_mode == 'none':
                warnings.append('已按 --no-verify 跳过转换后离线验证；仅转换 worker 的内部 schema 检查仍执行。')
            label = converted[0][0].index_id if len(converted) == 1 else f'{len(converted)}guns'
            out_zip = requested_output if requested_output is not None else output_dir / f'{source.stem}-{label}-{strategy}.zip'
            _assert_destination_safe(source, out_zip, '输出 ZIP')
            if out_zip.is_relative_to(pack.root):
                raise ConversionError('输出 ZIP 不能位于源枪包内部')
            out_zip.parent.mkdir(parents=True, exist_ok=True)
            modified = {}
            for ref, c in converted:
                modified[c['display_rel']] = c['display']
                modified[c['new_geo_rel']] = Path(c['stage_geo'])
            _progress(progress, '[写包] 流式复制源资源并压缩 mesh', total * 2 + 1, work_total)
            write_started = time.perf_counter()
            write_pack(pack.root, out_zip, modified, compresslevel=6)
            timing['write_zip_seconds'] = round(time.perf_counter() - write_started, 3)
            if verify_mode != 'none':
                checks.extend(verify_zip(out_zip, {}))
                _zip_entry_checks(out_zip, converted, checks)

            visual_results = []
            verify_started = time.perf_counter()
            # Standard/strict always read back the final ZIP. Explicit
            # no-verify skips this phase unless visual output was requested.
            if verify_mode != 'none' or visual:
                message = ('[验证] 回读输出并检查结构/路由' if verify_mode != 'none'
                           else '[验证] no-verify：仅为视觉输出回读')
                _progress(progress, message, work_total - 1, work_total)
                with MaterializedPack(out_zip) as out_root:
                    out_pack = load_pack(out_root)
                    if verify_mode != 'none':
                        checks.extend(verify_conversion(
                            pack, out_pack, audits, conv_by_display,
                            strict=(verify_mode == 'strict'),
                            deep=(verify_mode == 'strict')))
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
                                    source_info = pack.load_geometry_info(c['old_model'])
                                    out_info = out_pack.load_geometry_info(c['new_model'])
                                    a = next((x for x in audits if x.get('display_id') == ref.display_id), {})
                                    tex = (Path(a['texture_provider']) / a['texture_path']
                                           if a.get('texture_provider') and a.get('texture_path') else None)
                                    if not tex or not tex.exists():
                                        warnings.append(f'{ref.index_id}: 贴图缺失，跳过视觉')
                                        continue
                                    visual_results.extend(render_ab(
                                        source_info, out_info, tex,
                                        Path(visual_dir or (output_dir / 'visual')) / ref.index_id,
                                        size=400))
                                except Exception as exc:
                                    warnings.append(f'{ref.index_id}: 视觉渲染失败 {exc}')
            else:
                _progress(progress, '[验证] 已按 no-verify 跳过输出回读', work_total - 1, work_total)
            timing['verify_seconds'] = round(time.perf_counter() - verify_started, 3)

            ok = (bool(converted) if verify_mode == 'none' else
                  all(ch.get('ok') for ch in checks) and bool(converted))
            installation = None
            installation_error = None
            if _cancelled(cancel):
                raise ConversionError('已取消（安装前）')
            if install_to is not None and ok:
                _progress(progress, '[安装] 正在把转换包放入 tacz 并处理原枪包', work_total, work_total)
                try:
                    installation = install_converted_pack(
                        source, out_zip, Path(install_to),
                        originals_dir=Path(archive_dir) if archive_dir else None,
                        trash_original=trash_original,
                        trash_archived=trash_archived,
                    )
                    out_zip = Path(installation['installed_zip'])
                    warnings.extend(installation.get('warnings') or [])
                    _progress(progress, f"[安装] 已放入 {out_zip.name}；原枪包{('已移入回收站' if installation['original_action'] == 'trashed' else '已归档')}", work_total, work_total)
                except Exception as exc:
                    ok = False
                    installation_error = str(exc)
                    warnings.append(f'安装失败：{exc}')
            gun_rows = [_gun_record(ref, next(a for a in audits if a.get('display_id') == ref.display_id))
                        for ref, _c in converted]
            elapsed = time.perf_counter() - started
            report = {
                'tool': VERSION, 'source': str(source), 'strategy': strategy,
                'verify_mode': verify_mode, 'verification_skipped': verify_mode == 'none',
                'audit_mode': 'full' if full_audit else 'fast',
                'workers': effective_workers(workers, task_count=len(unique)),
                'visual_requested': bool(visual), 'output_zip': str(out_zip),
                'sha256': _file_digest(out_zip), 'converted_guns': len(converted),
                'timings': timing,
                'acceleration': {'backend': 'bounded CPU process pool',
                                 'workers': effective_workers(workers, task_count=len(unique)),
                                 'gpu': 'not used: JSON/zip/indexing workload is CPU and I/O bound'},
                'guns': gun_rows, 'checks': checks, 'warnings': warnings,
                'visual': visual_results, 'elapsed_seconds': round(elapsed, 3), 'ok': ok,
                'installation': installation, 'installation_error': installation_error,
            }
            _progress(progress, f'[完成] {len(converted)} 把枪，耗时 {elapsed:.1f}s', work_total, work_total)
            report_root = Path(report_dir).resolve() if report_dir else output_dir
            report_root.mkdir(parents=True, exist_ok=True)
            report_json = report_root / 'report.json'; write_json(report_json, report)
            report_html = report_root / 'report.html'
            inspection = {'namespace': pack.namespace,
                          'guns': [_gun_record(ref, audit) for ref, audit in zip(refs, audits)]}
            # Readiness is deliberately emitted before the ZIP; this final
            # compact report is also useful when a later write/verify fails.
            _write_html(report_html, report, inspection)
            return {'ok': ok, 'output_zip': str(out_zip),
                    'report_html': str(report_html), 'report_json': str(report_json),
                    'readiness_report': str(readiness), 'warnings': warnings, 'converted_guns': len(converted),
                    'checks': checks, 'visual': visual_results,
                    'elapsed_seconds': round(elapsed, 3), 'timings': timing,
                    'verify_mode': verify_mode, 'verification_skipped': verify_mode == 'none',
                    'audit_mode': 'full' if full_audit else 'fast',
                    'installation': installation, 'installation_error': installation_error}
    finally:
        if stage_root is not None:
            shutil.rmtree(stage_root, ignore_errors=True)

def convert_batch(sources, output_root: Path, *, base_dir: Path, strategy: str = 'safe',
                  visual: bool = False, progress=None, cancel=None, workers=None,
                  verify_mode: str = 'standard', trash_original: bool = False) -> dict:
    """Convert every source pack into one batch output directory.

    A failing pack never prevents the remaining packs from being attempted.
    Each pack keeps its own report; a compact batch report links all outcomes.
    All packs are materialized once so cross-pack resource references resolve.
    """
    sources = [Path(s).resolve() for s in sources]
    output_root = Path(output_root).resolve()
    base_dir = Path(base_dir).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    from .inventory import inspect_packs
    inventory = inspect_packs(sources)
    results = []
    total = len(sources)
    with ProviderWorkspace(sources) as provider_roots:
        for index, source in enumerate(sources):
            if _cancelled(cancel):
                break
            label = source.stem if source.is_file() else source.name
            safe_label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', label).strip(' .')[:60] or 'pack'
            pack_out = output_root / f'{index + 1:02d}-{safe_label}'
            pack_out.mkdir(parents=True, exist_ok=True)

            def pack_progress(message, current=0, part_total=0, _index=index, _label=label):
                fraction = (current / part_total) if part_total else 0.0
                overall = int(((_index + max(0.0, min(1.0, fraction))) / max(1, total)) * 100)
                _progress(progress, f'[{_index + 1}/{total}] {_label}：{message}', overall, 100)

            try:
                result = convert_pack(
                    source, pack_out, gun_ids=None, strategy=strategy, visual=visual,
                    progress=pack_progress, cancel=cancel, workers=workers,
                    verify_mode=verify_mode, install_to=base_dir,
                    archive_dir=base_dir / 'ToMesh-originals',
                    trash_original=trash_original, trash_archived=trash_original,
                    resource_roots=[root for src, root in provider_roots if str(src) != str(source)])
            except Exception as exc:
                result = {'ok': False, 'converted_guns': 0, 'warnings': [str(exc)],
                          'error': str(exc), 'installation': None, 'report_html': None}
            result['source'] = str(source)
            result['pack_name'] = label
            results.append(result)
    elapsed = round(time.perf_counter() - started, 3)
    failed = [r for r in results if not r.get('ok')]
    converted = sum(int(r.get('converted_guns') or 0) for r in results)
    ok = bool(results) and not failed and len(results) == total
    report = {
        'tool': VERSION, 'batch': True, 'source_root': str(base_dir),
        'inventory': inventory,
        'output_root': str(output_root), 'total_packs': total, 'processed_packs': len(results),
        'ok': ok, 'converted_guns': converted, 'failed_packs': len(failed),
        'elapsed_seconds': elapsed, 'results': [
            {'source': r.get('source'), 'pack_name': r.get('pack_name'),
             'ok': bool(r.get('ok')), 'converted_guns': int(r.get('converted_guns') or 0),
             'elapsed_seconds': r.get('elapsed_seconds'), 'error': r.get('error'),
             'warnings': r.get('warnings') or [], 'report_html': r.get('report_html'),
             'installed_zip': (r.get('installation') or {}).get('installed_zip')}
            for r in results],
    }
    report_json = output_root / 'batch-report.json'
    report_html = output_root / 'batch-report.html'
    write_json(report_json, report)
    rows = ''.join(
        f'<tr class="{ "ok" if r["ok"] else "bad" }"><td>{html.escape(str(r["pack_name"]))}</td>'
        f'<td>{"成功" if r["ok"] else "失败"}</td><td>{r["converted_guns"]}</td>'
        f'<td>{r["elapsed_seconds"] or "-"}</td><td>{html.escape(str(r["error"] or ""))}</td></tr>'
        for r in report['results'])
    report_html.write_text(
        '<!doctype html><meta charset="utf-8"><title>ToMesh 批量报告</title>'
        '<style>body{font:14px system-ui;margin:32px;color:#111}table{border-collapse:collapse;width:100%}'
        'th,td{border:1px solid #ddd;padding:8px;text-align:left}.ok{background:#ecfdf5}.bad{background:#fef2f2}</style>'
        f'<h1>ToMesh 批量转换报告</h1><p>共 {total} 个枪包，成功 {total-len(failed)}，失败 {len(failed)}，'
        f'转换 {converted} 把枪，耗时 {elapsed:.1f}s。</p>'
        '<table><thead><tr><th>枪包</th><th>状态</th><th>枪械</th><th>秒</th><th>错误</th></tr></thead>'
        f'<tbody>{rows}</tbody></table>', encoding='utf-8')
    return {
        'ok': ok, 'batch': True, 'converted_guns': converted, 'total_packs': total,
        'processed_packs': len(results), 'failed_packs': len(failed),
        'packs': report['results'], 'inventory': inventory, 'output_zip': None,
        'report_json': str(report_json), 'report_html': str(report_html),
        'output_dir': str(output_root), 'warnings': [r.get('error') for r in failed if r.get('error')],
        'elapsed_seconds': elapsed, 'installation': {'installed_count': len(results) - len(failed),
                                                     'installed_zips': [r['installed_zip'] for r in report['results']
                                                                        if r['installed_zip']]},
    }
