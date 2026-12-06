"""Pack/model discovery, validation, and cube-to-poly_mesh conversion."""
from __future__ import annotations
import copy
import json
import os
from collections import OrderedDict
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .jsonio import ConversionError, loads, write_json, dumps, number, vector
from .geometry import (MeshBuilder, bake_mesh, cube_faces, protected_bones, triangulate,
                       validate_mesh, SPECIAL_TOKENS, SPECIAL_SUBTREE_ROOTS)


def _as_list(value, where):
    if not isinstance(value, list):
        raise ConversionError(f'{where} must be a list')
    return value


_NS_RE = __import__('re').compile(r'^[a-z0-9_.-]+$')
_PATH_RE = __import__('re').compile(r'^[a-z0-9_./-]+$')


def _validate_rid(rid):
    if not isinstance(rid, str) or ':' not in rid:
        raise ConversionError(f'invalid resource id {rid!r}')
    ns, path = rid.split(':', 1)
    if not _NS_RE.fullmatch(ns) or not _PATH_RE.fullmatch(path):
        raise ConversionError(f'invalid resource id characters: {rid!r}')
    if path.startswith('/') or '\\' in path or '..' in PurePosixPath(path).parts:
        raise ConversionError(f'unsafe resource id path: {rid!r}')
    return ns, path


def validate_conversion_ref(ref):
    """Reject display routes that the converter must never rewrite silently."""
    if not getattr(ref, 'model_id', None):
        raise ConversionError(f'{ref.display_id}: no model')
    model_id = ref.model_id
    if model_id.lower().endswith('.json'):
        raise ConversionError(f'{ref.display_id}: model id must be a logical id without .json')
    if model_id.split(':', 1)[-1].endswith('_mesh'):
        raise ConversionError(f'{ref.display_id}: model already looks converted ({model_id!r})')
    display = getattr(ref, 'display', {}) or {}
    existing_type = display.get('model_type')
    if existing_type not in (None, '', 'mesh', 'meshy'):
        raise ConversionError(f'{ref.display_id}: refusing to override model_type={existing_type!r}')
    animation_id = getattr(ref, 'animation_id', None)
    if animation_id and animation_id.lower().endswith('.json'):
        raise ConversionError(f'{ref.display_id}: animation must be a logical id without .json')


def parse_geometry(doc, where='geo'):
    if not isinstance(doc, dict):
        raise ConversionError(f'{where}: root must be an object')
    geos = doc.get('minecraft:geometry')
    if not isinstance(geos, list) or not geos:
        raise ConversionError(f'{where}: only minecraft:geometry is supported (legacy geometry is out of scope)')
    if len(geos) != 1:
        # TML 0.1.8/0.2.x reads geometry[0] only. Extra geometries would be
        # silently ignored by both TaCZ and TML; refuse rather than lose data.
        raise ConversionError(f'{where}: expected exactly one geometry, found {len(geos)}')
    geo = geos[0]
    if not isinstance(geo, dict):
        raise ConversionError(f'{where}: geometry[0] must be an object')
    desc = geo.get('description')
    if not isinstance(desc, dict):
        raise ConversionError(f'{where}: missing description')
    tw = desc.get('texture_width')
    th = desc.get('texture_height')
    if not isinstance(tw, (int, float)) or not isinstance(th, (int, float)) or tw <= 0 or th <= 0:
        raise ConversionError(f'{where}: texture_width/height must be positive numbers')
    bones_raw = geo.get('bones')
    if not isinstance(bones_raw, list):
        raise ConversionError(f'{where}: bones must be a list')
    seen = set()
    bones = []
    for index, bone in enumerate(bones_raw):
        if not isinstance(bone, dict):
            raise ConversionError(f'{where}: bones[{index}] must be an object')
        name = bone.get('name')
        if not isinstance(name, str) or not name:
            raise ConversionError(f'{where}: bones[{index}] has no name')
        if name in seen:
            raise ConversionError(f'{where}: duplicate bone name {name!r}')
        seen.add(name)
        pivot = bone.get('pivot')
        if pivot is not None:
            try:
                vector(pivot, 3, f'{where}: bone {name!r} pivot')
            except ConversionError as exc:
                raise ConversionError(str(exc)) from exc
        elif bone.get('cubes') or bone.get('poly_mesh'):
            raise ConversionError(f'{where}: bone {name!r} has geometry but no pivot')
        if bone.get('rotation') is not None:
            try:
                vector(bone['rotation'], 3, f'{where}: bone {name!r} rotation')
            except ConversionError as exc:
                raise ConversionError(str(exc)) from exc
        if 'mirror' in bone and not isinstance(bone['mirror'], bool):
            raise ConversionError(f'{where}: bone {name!r} mirror must be boolean')
        parent = bone.get('parent')
        if parent is not None and not isinstance(parent, str):
            raise ConversionError(f'{where}: bone {name!r} parent must be a string')
        cubes = bone.get('cubes', [])
        if cubes is None:
            cubes = []
        if not isinstance(cubes, list):
            raise ConversionError(f'{where}: bone {name!r} cubes must be a list')
        for ci, cube in enumerate(cubes):
            if not isinstance(cube, dict):
                raise ConversionError(f'{where}: bone {name!r} cube {ci} must be an object')
            if 'origin' not in cube or 'size' not in cube or 'uv' not in cube:
                raise ConversionError(f'{where}: bone {name!r} cube {ci} needs origin, size and uv')
            try:
                vector(cube['origin'], 3, f'{where}: bone {name!r} cube {ci} origin')
                vector(cube['size'], 3, f'{where}: bone {name!r} cube {ci} size')
                if isinstance(cube['uv'], list):
                    vector(cube['uv'], 2, f'{where}: bone {name!r} cube {ci} uv')
                elif isinstance(cube['uv'], dict):
                    for face_name, face in cube['uv'].items():
                        if face_name not in ('east','west','up','down','north','south'):
                            raise ConversionError(f'{where}: bone {name!r} cube {ci} unknown UV face {face_name!r}')
                        if not isinstance(face, dict):
                            raise ConversionError(f'{where}: bone {name!r} cube {ci} face {face_name!r} must be an object')
                        vector(face.get('uv'), 2, f'{where}: face {face_name} uv')
                        vector(face.get('uv_size'), 2, f'{where}: face {face_name} uv_size')
                else:
                    raise ConversionError(f'{where}: bone {name!r} cube {ci} uv must be array or object')
                for key in ('rotation','pivot'):
                    if cube.get(key) is not None:
                        vector(cube[key], 3, f'{where}: bone {name!r} cube {ci} {key}')
                if 'inflate' in cube:
                    number(cube['inflate'], f'{where}: cube {ci} inflate')
                if 'mirror' in cube and not isinstance(cube['mirror'], bool):
                    raise ConversionError(f'{where}: bone {name!r} cube {ci} mirror must be boolean')
            except ConversionError:
                raise
            except (TypeError, KeyError) as exc:
                raise ConversionError(f'{where}: bone {name!r} cube {ci} has malformed numeric data') from exc
        mesh = bone.get('poly_mesh')
        if mesh is not None:
            if isinstance(mesh, list):
                raise ConversionError(f'{where}: bone {name!r} poly_mesh must be one object, not an array')
            validate_mesh(mesh)
        bones.append(bone)
    by_name = {b['name']: b for b in bones}
    for bone in bones:
        parent = bone.get('parent')
        if parent is not None and parent not in by_name:
            raise ConversionError(f'{where}: bone {bone["name"]!r} references missing parent {parent!r}')
    # cycle check
    for bone in bones:
        chain, cur = set(), bone
        while cur is not None and cur.get('parent'):
            if cur['name'] in chain:
                raise ConversionError(f'{where}: parent cycle at {cur["name"]!r}')
            chain.add(cur['name'])
            cur = by_name[cur['parent']]
    return {
        'doc': doc, 'geo': geo, 'bones': bones, 'by_name': by_name,
        'texture_width': float(tw), 'texture_height': float(th),
        'description': desc,
    }


def bone_children(bones):
    children = {b['name']: [] for b in bones}
    for bone in bones:
        if bone.get('parent'):
            children[bone['parent']].append(bone['name'])
    return children


def descendants(bones, name):
    children = bone_children(bones)
    out, stack = [], [name]
    while stack:
        cur = stack.pop()
        for child in children.get(cur, []):
            out.append(child); stack.append(child)
    return out


def animation_bones(animation_doc):
    """Return {bone: set(channel kinds)} from a TaCZ Bedrock animation file."""
    if not isinstance(animation_doc, dict):
        return {}
    anims = animation_doc.get('animations')
    if not isinstance(anims, dict):
        return {}
    result = {}
    for name, anim in anims.items():
        if not isinstance(anim, dict) or not isinstance(anim.get('bones'), dict):
            continue
        for bone, channels in anim['bones'].items():
            if not isinstance(channels, dict):
                continue
            kinds = result.setdefault(bone, set())
            for key in ('rotation', 'position', 'scale'):
                if key in channels:
                    kinds.add(key)
    return result


@dataclass
class DisplayRef:
    kind: str                 # gun / attachment
    index_id: str
    display_id: str
    display_path: Path
    display: dict
    model_id: str | None
    texture_id: str | None
    animation_id: str | None
    data_id: str | None
    index_path: Path | None

    @property
    def stem(self):
        return self.display_id.split(':', 1)[-1]


@dataclass
class Pack:
    root: Path
    namespace: str
    displays: list[DisplayRef] = field(default_factory=list)
    animations: dict[str, dict] = field(default_factory=dict)
    animation_paths: dict[str, Path] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    # Bounded cache: duplicate display entries reuse parsed geometry, while a
    # 1000+ gun pack does not retain every large JSON document in RAM.
    geometry_cache: OrderedDict = field(default_factory=OrderedDict, repr=False)
    geometry_cache_limit: int = 64
    # Other pack roots that may provide a referenced namespace. The source
    # pack always wins; providers are searched in caller-given order.
    resource_roots: list[Path] = field(default_factory=list)

    def __post_init__(self):
        roots = [Path(self.root).resolve()]
        for item in self.resource_roots:
            item = Path(item).resolve()
            if item not in roots:
                roots.append(item)
        self.resource_roots = roots

    def _resource_candidates(self, rid: str, prefix: str, suffix: str = ''):
        ns, path = _validate_rid(rid)
        for base in self.resource_roots:
            target = (base / 'assets' / ns / prefix / (path + suffix)).resolve()
            if not target.is_relative_to(base):
                raise ConversionError(f'resource escapes pack root: {rid!r}')
            yield target

    def path_for(self, rid: str, prefix: str, suffix: str = '') -> Path:
        candidates = list(self._resource_candidates(rid, prefix, suffix))
        for target in candidates:
            if target.is_file():
                return target
        return candidates[0]

    def provider_for(self, path: Path) -> Path:
        path = Path(path).resolve()
        for base in self.resource_roots:
            try:
                path.relative_to(base)
                return base
            except ValueError:
                continue
        return Path(self.root).resolve()

    def resource_rel(self, path: Path):
        provider = self.provider_for(path)
        try:
            return Path(path).resolve().relative_to(provider).as_posix(), str(provider)
        except ValueError:
            return str(Path(path).resolve()), str(provider)

    def geo_path(self, model_id: str) -> Path:
        return self.path_for(model_id, 'geo_models', '.json')

    def texture_path(self, texture_id: str) -> Path:
        p = self.path_for(texture_id, 'textures')
        if p.name.lower().endswith(('.png', '.jpg', '.jpeg', '.tga')):
            return p
        for ext in ('.png', '.jpg', '.jpeg', '.tga'):
            candidate = self.path_for(texture_id, 'textures', ext)
            if candidate.is_file():
                return candidate
        return self.path_for(texture_id, 'textures', '.png')

    def animation_path(self, animation_id: str) -> Path:
        if animation_id.lower().endswith('.animation.json'):
            return self.path_for(animation_id, 'animations')
        if animation_id.lower().endswith('.json'):
            return self.path_for(animation_id, 'animations')
        return self.path_for(animation_id, 'animations', '.animation.json')

    def read_json(self, path: Path, where=None):
        duplicates = []
        try:
            value = loads(path.read_bytes(), allow_duplicate_keys=True,
                          on_duplicate=duplicates.append)
        except OSError as exc:
            raise ConversionError(f'cannot read {where or path}: {exc}') from exc
        except ConversionError as exc:
            raise ConversionError(f'{where or path}: {exc}') from exc
        if duplicates:
            keys = ', '.join(dict.fromkeys(duplicates))
            try:
                rel = path.relative_to(self.root).as_posix()
            except ValueError:
                rel = str(path)
            self.warnings.append(f'{rel}: duplicate JSON key(s) {keys}; kept the last value (TaCZ/Gson behavior)')
        return value

    def load_geometry_info(self, model_id: str):
        """Parse a model once for duplicate gun displays, with bounded RAM."""
        cached = self.geometry_cache.get(model_id)
        if cached is not None:
            self.geometry_cache.move_to_end(model_id)
            return cached
        path = self.geo_path(model_id)
        rel, _provider = self.resource_rel(path)
        info = parse_geometry(self.read_json(path), rel)
        self.geometry_cache[model_id] = info
        self.geometry_cache.move_to_end(model_id)
        while len(self.geometry_cache) > self.geometry_cache_limit:
            self.geometry_cache.popitem(last=False)
        return info

    def load_animation(self, animation_id: str):
        if animation_id in self.animations:
            return self.animations[animation_id]
        path = self.animation_path(animation_id)
        if not path.exists():
            rel, _provider = self.resource_rel(path)
            self.warnings.append(f'animation file missing: {rel}')
            return None
        doc = self.read_json(path)
        self.animations[animation_id] = doc
        self.animation_paths[animation_id] = path
        return doc

    def gun(self, selector: str) -> DisplayRef:
        norm = selector.split(':', 1)[-1]
        matches = []
        for d in self.displays:
            if d.kind != 'gun':
                continue
            candidates = {d.stem, d.display_id, d.index_id,
                          d.display_id.split(':', 1)[-1],
                          d.model_id.split(':', 1)[-1] if d.model_id else '',
                          Path(d.model_id.split(':', 1)[-1]).name if d.model_id else ''}
            if norm in candidates:
                matches.append(d)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ConversionError(f'gun selector {selector!r} is ambiguous: {[m.display_id for m in matches]}')
        raise ConversionError(f'gun {selector!r} not found; available: '
                              + ', '.join(sorted(d.stem for d in self.displays if d.kind == "gun")))


def load_pack(root: Path, resource_roots=None) -> Pack:
    root = root.resolve()
    meta_path = root / 'gunpack.meta.json'
    if not meta_path.exists():
        # Accept a single wrapper directory (common when a folder is zipped)
        # and a single assets/<namespace>/ location, but never guess between
        # multiple packs.
        wrappers = [p for p in root.glob('*/gunpack.meta.json') if p.parent.is_dir()]
        if len(wrappers) == 1:
            meta_path = wrappers[0]
            root = meta_path.parent
        else:
            found = list(root.glob('assets/*/gunpack.meta.json'))
            if len(found) != 1:
                raise ConversionError('gunpack.meta.json not found (expected one pack root)')
            meta_path = found[0]
            root = meta_path.parent
    meta = loads(meta_path.read_bytes())
    ns = meta.get('namespace')
    if not isinstance(ns, str) or not ns:
        raise ConversionError('gunpack.meta.json has no namespace')
    pack = Pack(root=root, namespace=ns,
                resource_roots=list(resource_roots or []))
    # Discover indexes; display ids resolve under the matching kind.
    for kind, folder in (('gun', 'guns'), ('attachment', 'attachments')):
        for index in sorted((root / 'data').glob(f'*/index/{folder}/*.json')):
            try:
                data = pack.read_json(index)
            except ConversionError as exc:
                pack.warnings.append(str(exc)); continue
            display_id = data.get('display')
            if not isinstance(display_id, str):
                pack.warnings.append(f'{index.relative_to(root)}: no display id'); continue
            dns, dpath = display_id.split(':', 1) if ':' in display_id else (ns, display_id)
            if not _NS_RE.fullmatch(dns) or not _PATH_RE.fullmatch(dpath) or '..' in PurePosixPath(dpath).parts:
                pack.warnings.append(f'{index.relative_to(root)}: unsafe display id {display_id!r}')
                continue
            display_path = (root / 'assets' / dns / 'display' / folder / (dpath + '.json')).resolve()
            if not display_path.is_relative_to(root.resolve()):
                pack.warnings.append(f'{index.relative_to(root)}: display escapes pack: {display_id!r}')
                continue
            if not display_path.exists():
                pack.warnings.append(f'{index.relative_to(root)}: display missing {display_path.relative_to(root)}')
                continue
            try:
                display = pack.read_json(display_path)
            except ConversionError as exc:
                pack.warnings.append(str(exc)); continue
            model_id = display.get('model') if isinstance(display.get('model'), str) else None
            texture_id = display.get('texture') if isinstance(display.get('texture'), str) else None
            animation_id = display.get('animation') if isinstance(display.get('animation'), str) else None
            pack.displays.append(DisplayRef(
                kind=kind, index_id=index.stem, display_id=display_id,
                display_path=display_path, display=display, model_id=model_id,
                texture_id=texture_id, animation_id=animation_id,
                data_id=data.get('data') if isinstance(data.get('data'), str) else None,
                index_path=index))
    # Deduplicate by (kind, display id), keeping the first index.
    unique, seen = [], set()
    for d in pack.displays:
        key = (d.kind, d.display_id)
        if key not in seen:
            seen.add(key); unique.append(d)
    pack.displays = unique
    indexed = {(d.kind, d.display_id) for d in unique}
    for display_path in sorted((root / 'assets').glob('*/display/guns/*.json')):
        rel = display_path.relative_to(root)
        ns = rel.parts[1]
        did = f'{ns}:{display_path.stem}'
        if ('gun', did) not in indexed:
            pack.warnings.append(f'display 未被任何 data/*/index/guns 引用，按 TaCZ 行为忽略：{rel.as_posix()}')
    return pack


class MaterializedPack:
    """A directory pack or a zip extracted to a temporary directory."""
    def __init__(self, source: Path):
        self.source = Path(source)
        self.temp = None
    def __enter__(self):
        if self.source.is_dir():
            return self.source
        if self.source.suffix.lower() != '.zip':
            raise ConversionError('pack must be a directory or .zip')
        self.temp = Path(tempfile.mkdtemp(prefix='tomesh-pack-'))
        try:
            with zipfile.ZipFile(self.source) as zf:
                total = sum(i.file_size for i in zf.infolist())
                if total > 4 * 1024**3:
                    raise ConversionError('zip uncompressed size exceeds 4 GiB')
                for info in zf.infolist():
                    if info.file_size > 512 * 1024**2:
                        raise ConversionError(f'zip member too large: {info.filename}')
                    if info.compress_size and info.file_size > 10 * 1024**2 and info.file_size / info.compress_size > 200:
                        raise ConversionError(f'suspicious zip compression ratio: {info.filename}')
                    name = PurePosixPath(info.filename)
                    if name.is_absolute() or '..' in name.parts:
                        raise ConversionError(f'unsafe zip member: {info.filename}')
                    target = self.temp.joinpath(*name.parts)
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info) as src, open(target, 'wb') as dst:
                            shutil.copyfileobj(src, dst)
        except Exception:
            shutil.rmtree(self.temp, ignore_errors=True)
            raise
        return self.temp
    def __exit__(self, *exc):
        if self.temp:
            shutil.rmtree(self.temp, ignore_errors=True)


def _conversion_sets(info, strategy='safe', only_bones=None, skip_bones=None,
                    convert_special=False):
    """Resolve protected, selected, and skipped bones without copying geometry."""
    bones = info['bones']
    protected = protected_bones(bones)
    if not (convert_special or strategy == 'all'):
        protected |= {b['name'] for b in bones
                      if any(t in b['name'].lower() for t in SPECIAL_TOKENS)}
        for root in SPECIAL_SUBTREE_ROOTS:
            if root in info['by_name']:
                protected.add(root)
                protected.update(descendants(bones, root))
    only = set(only_bones) if only_bones else None
    if strategy == 'minimal' and only is None:
        candidates = [b for b in bones
                      if (b.get('cubes') or b.get('poly_mesh') is not None)
                      and b['name'] not in protected]
        if candidates:
            only = {max(candidates, key=lambda b: len(b.get('cubes') or []))['name']}
    return protected, only, set(skip_bones or ())


def estimate_geometry(info, *, strategy='safe', only_bones=None, skip_bones=None,
                      convert_special=False):
    """Fast exact face/corner estimate without building output meshes.

    This deliberately does not deepcopy the document or construct indexed
    arrays. It still calls the TaCZ-faithful cube face baker, so zero-area,
    per-face-UV and signed-size faces are counted exactly. The result is an
    estimate of output corner vertices; final conversion remains authoritative.
    """
    protected, only, skip = _conversion_sets(
        info, strategy, only_bones, skip_bones, convert_special)
    stats = {'bones': len(info['bones']), 'converted': 0, 'protected': 0,
             'vertices': 0, 'faces': 0, 'skipped': 0, 'converted_bones': [],
             'mesh_objects': 0, 'mesh_vertices': 0, 'estimate_mode': 'fast-exact-faces'}
    tw, th = info['texture_width'], info['texture_height']
    for bone in info['bones']:
        name = bone['name']; cubes = bone.get('cubes', []) or []
        has_mesh = bone.get('poly_mesh') is not None
        reason = None
        if name in protected:
            reason = 'hand/functional protection'
        elif name in skip:
            reason = '--skip-bone'
        elif only is not None and name not in only:
            reason = 'not selected by --bone'
        elif not cubes and not has_mesh:
            reason = 'no geometry'
        elif not cubes and has_mesh:
            reason = 'existing poly_mesh (not modified)'
        existing_faces = 0
        existing_corners = 0
        if has_mesh:
            validate_mesh(bone['poly_mesh'], output=False)
            for poly in bone['poly_mesh']['polys']:
                corners = [bone['poly_mesh']['positions'][corner[0]] for corner in poly]
                triangles = triangulate(corners)
                existing_faces += len(triangles)
                existing_corners += 4 * len(triangles) if len(poly) != 4 else 4

        if reason:
            if has_mesh and ('hand' in name.lower() or name in protected):
                raise ConversionError(f'protected bone {name!r} already has poly_mesh; a hand must remain a cuboid')
            if has_mesh:
                stats['mesh_objects'] += 1
                stats['mesh_vertices'] += existing_corners
                stats['faces'] += existing_faces
            stats['protected' if reason == 'hand/functional protection' else 'skipped'] += 1
            continue
        face_count = existing_faces
        corner_count = existing_corners
        for cube in cubes:
            # Validate the exact TaCZ face semantics (unknown fields,
            # material_instance, per-face UV mapping, signed/rotated cubes)
            # without retaining the returned vertices. This keeps fast audit
            # allocation-light while ensuring READY means worker conversion
            # will not fail later on the same input.
            cube_faces_count = len(cube_faces(cube, bone, tw, th))
            face_count += cube_faces_count
            corner_count += 4 * cube_faces_count
        if not face_count:
            stats['skipped'] += 1
            continue
        stats['converted'] += 1
        stats['converted_bones'].append(name)
        stats['faces'] += face_count
        stats['vertices'] += corner_count
        stats['mesh_vertices'] += corner_count
        stats['mesh_objects'] += 1
    stats['total_bones'] = len(info['bones'])
    return stats


def convert_geometry(info, *, strategy='safe', only_bones=None, skip_bones=None,
                     convert_special=False, reverse_winding=True):
    """Return (new_doc, stats). Never mutates info['doc']."""
    bones = info['bones']
    tw, th = info['texture_width'], info['texture_height']
    protected, only, skip = _conversion_sets(
        info, strategy, only_bones, skip_bones, convert_special)
    stats = {'bones': [], 'converted': 0, 'protected': 0, 'vertices': 0,
             'faces': 0, 'skipped': 0, 'converted_bones': []}
    new_bones = []
    for bone in bones:
        out = copy.deepcopy(bone)
        name = bone['name']
        cubes = bone.get('cubes', []) or []
        has_mesh = bone.get('poly_mesh') is not None
        reason = None
        if name in protected:
            reason = 'hand/functional protection'
        elif name in skip:
            reason = '--skip-bone'
        elif only is not None and name not in only:
            reason = 'not selected by --bone'
        elif not cubes and not has_mesh:
            reason = 'no geometry'
        elif not cubes and has_mesh:
            reason = 'existing poly_mesh (not modified)'
        if reason:
            if has_mesh and ('hand' in name.lower() or name in protected):
                raise ConversionError(f'protected bone {name!r} already has poly_mesh; a hand must remain a cuboid')
            stats['protected' if reason in ('hand/functional protection',) else 'skipped'] += 1
            stats['bones'].append({'name': name, 'parent': bone.get('parent'),
                                   'cubes': len(cubes), 'converted': False,
                                   'reason': reason, 'vertices': 0})
            new_bones.append(out)
            continue
        builder = MeshBuilder(reverse_winding=reverse_winding)
        if has_mesh:
            builder.add_existing(bone['poly_mesh'], tw, th)
        for cube in cubes:
            builder.add_cube(cube, bone, tw, th)
        if not builder.mesh['polys']:
            out.pop('cubes', None)
            stats['bones'].append({'name': name, 'parent': bone.get('parent'),
                                   'cubes': len(cubes), 'converted': False,
                                   'reason': 'degenerate (no visible faces)', 'vertices': 0})
            new_bones.append(out); stats['skipped'] += 1
            continue
        validate_mesh(builder.mesh, output=True)
        out['poly_mesh'] = builder.mesh
        out.pop('cubes', None)
        verts = validate_mesh(builder.mesh, output=True)
        stats['converted'] += 1; stats['vertices'] += verts
        stats['faces'] += len(builder.mesh['polys'])
        stats['converted_bones'].append(name)
        stats['bones'].append({'name': name, 'parent': bone.get('parent'),
                               'cubes': len(cubes), 'converted': True,
                               'reason': 'converted', 'vertices': verts,
                               'faces': len(builder.mesh['polys']),
                               'positions': len(builder.mesh['positions']),
                               'uvs': len(builder.mesh['uvs'])})
        new_bones.append(out)
    doc = copy.deepcopy(info['doc'])
    doc['minecraft:geometry'][0]['bones'] = new_bones
    stats['total_bones'] = len(new_bones)
    stats['mesh_objects'] = sum(1 for b in new_bones if b.get('poly_mesh') is not None)
    stats['mesh_vertices'] = sum(validate_mesh(b['poly_mesh'], output=True)
                                 for b in new_bones if b.get('poly_mesh') is not None)
    return doc, stats


def write_pack(src_root: Path, out_zip: Path, modified: dict[Path, object],
               *, remove=(), compresslevel=6):
    """Copy src_root to out_zip, replacing modified files (relative paths)."""
    out_zip = out_zip.resolve()
    src_root = src_root.resolve()
    if out_zip.is_relative_to(src_root):
        raise ConversionError('out_zip must not be inside the source pack')
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    def safe_rel(value):
        rel = Path(value).as_posix()
        p = PurePosixPath(rel)
        if p.is_absolute() or '..' in p.parts:
            raise ConversionError(f'unsafe output path: {rel!r}')
        return rel
    removed = {safe_rel(p) for p in remove}
    modified = {safe_rel(k): v for k, v in modified.items()}
    def write_value(zf, rel, data):
        # A staged Path is the memory-safe path used by bulk conversion: the
        # zip module reads it in chunks instead of retaining every mesh dict.
        if isinstance(data, (str, os.PathLike)):
            candidate = Path(data)
            if candidate.is_file():
                zf.write(candidate, rel)
                return
            data = data.encode('utf-8') if isinstance(data, str) else bytes(data)
        elif isinstance(data, (dict, list)):
            data = dumps(data, pretty=False)
        zf.writestr(rel, data)

    with zipfile.ZipFile(out_zip, 'w', compression=zipfile.ZIP_DEFLATED,
                         compresslevel=max(0, min(9, int(compresslevel)))) as zf:
        for path in sorted(src_root.rglob('*')):
            if not path.is_file():
                continue
            rel = path.relative_to(src_root).as_posix()
            if rel in removed:
                continue
            data = modified.get(rel)
            if data is None:
                # zf.write streams the original file and avoids one full-file
                # bytes allocation for every source entry.
                zf.write(path, rel)
            else:
                write_value(zf, rel, data)
        for rel, data in modified.items():
            if rel in removed or (src_root / rel).exists():
                continue
            write_value(zf, rel, data)
    return out_zip
