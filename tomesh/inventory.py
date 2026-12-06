"""Read-only preflight inventory for a tacz folder.

This deliberately reads pack metadata, gun index ids and display resource ids
without building geometry. It is used to show the user how many packs/guns are
present and which displays reference resources supplied by another pack.
"""
from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .jsonio import ConversionError, loads


@dataclass
class PackInventory:
    source: str
    namespace: str
    gun_ids: list[str] = field(default_factory=list)
    files: set[str] = field(default_factory=set)
    displays: list[tuple[str, str, str | None]] = field(default_factory=list)


def _meta_and_prefix(files: set[str]):
    metas = sorted(p for p in files if p.endswith('gunpack.meta.json'))
    if not metas:
        return None, ''
    # A zip may contain one wrapper directory; pick the shallowest meta.
    meta = min(metas, key=lambda p: p.count('/'))
    prefix = meta[:-len('gunpack.meta.json')].rstrip('/')
    if prefix:
        prefix += '/'
    return meta, prefix


def _iter_source(source: Path):
    source = Path(source).resolve()
    if source.is_dir():
        files = {p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file()}
        def read(name):
            return (source / name).read_bytes()
        return files, read
    if source.suffix.lower() == '.zip':
        with zipfile.ZipFile(source) as zf:
            files = {i.filename for i in zf.infolist() if not i.is_dir()}
            cached = {}
            for name in files:
                if (name.endswith('gunpack.meta.json') or
                        ('/display/' in name and name.endswith('.json')) or
                        ('/index/guns/' in name and name.endswith('.json'))):
                    cached[name] = zf.read(name)
            def read(name, _cache=cached):
                return _cache[name]
            return files, read
    raise ConversionError(f'not a pack source: {source}')


def _display_refs(data: dict):
    model = data.get('model') if isinstance(data.get('model'), str) else None
    texture = data.get('texture') if isinstance(data.get('texture'), str) else None
    animation = data.get('animation') if isinstance(data.get('animation'), str) else None
    return model, texture, animation


def _asset_candidates(kind: str, rid: str):
    if not rid or ':' not in rid:
        return []
    ns, path = rid.split(':', 1)
    if kind == 'model':
        return [f'assets/{ns}/geo_models/{path}.json']
    if kind == 'texture':
        base = f'assets/{ns}/textures/{path}'
        return [base] + [base + ext for ext in ('.png', '.jpg', '.jpeg', '.tga')]
    if kind == 'animation':
        if path.endswith('.animation.json') or path.endswith('.json'):
            return [f'assets/{ns}/animations/{path}']
        return [f'assets/{ns}/animations/{path}.animation.json']
    return []


def inspect_packs(sources) -> dict:
    packs: list[PackInventory] = []
    for source in sources:
        source = Path(source).resolve()
        try:
            files, read = _iter_source(source)
            meta, prefix = _meta_and_prefix(files)
            if not meta:
                continue
            meta_doc = loads(read(meta), allow_duplicate_keys=True)
            namespace = meta_doc.get('namespace') if isinstance(meta_doc.get('namespace'), str) else ''
            own = {p[len(prefix):] if prefix and p.startswith(prefix) else p for p in files}
            gun_ids = []
            for name in sorted(own):
                if name.startswith('data/') and '/index/guns/' in name and name.endswith('.json'):
                    gun_ids.append(PurePosixPath(name).stem)
            displays = []
            for name in sorted(own):
                if not (name.startswith('assets/') and '/display/guns/' in name and name.endswith('.json')):
                    continue
                try:
                    doc = loads(read(prefix + name), allow_duplicate_keys=True)
                except Exception:
                    continue
                displays.append((name, *(_display_refs(doc))))
            packs.append(PackInventory(str(source), namespace, gun_ids, own, displays))
        except (OSError, zipfile.BadZipFile, ConversionError, json.JSONDecodeError):
            continue

    file_sets = {p.source: p.files for p in packs}
    refs = 0
    missing = 0
    edges = {}
    for pack in packs:
        for _name, model, texture, animation in pack.displays:
            for kind, rid in (('model', model), ('texture', texture), ('animation', animation)):
                candidates = _asset_candidates(kind, rid)
                if not candidates:
                    continue
                if any(c in pack.files for c in candidates):
                    continue
                providers = [other for other in packs if other.source != pack.source
                             and any(c in file_sets[other.source] for c in candidates)]
                if providers:
                    refs += 1
                    key = (pack.source, providers[0].source)
                    edges[key] = edges.get(key, 0) + 1
                else:
                    missing += 1
    return {
        'packs': len(packs),
        'guns': sum(len(p.gun_ids) for p in packs),
        'namespaces': sorted({p.namespace for p in packs if p.namespace}),
        'gun_ids': sorted({g for p in packs for g in p.gun_ids}),
        'cross_pack_refs': refs,
        'missing_refs': missing,
        'dependencies': [
            {'from': Path(a).name, 'to': Path(b).name, 'refs': count}
            for (a, b), count in sorted(edges.items(), key=lambda item: (-item[1], item[0]))
        ],
        'pack_details': [
            {'source': p.source, 'namespace': p.namespace, 'guns': len(p.gun_ids),
             'gun_ids': p.gun_ids}
            for p in packs
        ],
    }
