"""TaCZ cube baker -> TML 0.1.8/0.2.x Bedrock poly_mesh.

The cube path mirrors TaCZ's BedrockCubeBox / BedrockCubePerFace and
BedrockPart transform order.  All emitted positions are in Bedrock's native
model space (Y down); TML subtracts the bone pivot and flips Y at load time.
Bone transforms are not baked and bone names/pivots/parents are preserved.
"""
from __future__ import annotations
import math
import re
import struct

from .jsonio import ConversionError, number, vector


def f32(x):
    try:
        value = struct.unpack('<f', struct.pack('<f', x))[0]
    except (OverflowError, struct.error) as exc:
        raise ConversionError('Value cannot be represented as float32') from exc
    if not math.isfinite(value):
        raise ConversionError('Nonfinite float32 value')
    return value


def compact_float(x):
    """Shortest decimal (1..9 significant digits) that reloads as this f32."""
    x = f32(x)
    if x == 0:
        return 0
    bits = struct.pack('<f', x)
    if x.is_integer() and abs(x) < 2**53:
        # Prefer a plain integer when it round-trips; JSON parsers read it as
        # a double and cast to float exactly for all f32 magnitudes.
        i = int(x)
        if struct.pack('<f', float(i)) == bits:
            return i
    for digits in range(1, 10):
        y = float(format(x, f'.{digits}g'))
        if struct.pack('<f', y) == bits:
            return y
    raise AssertionError('9 significant digits must round trip binary32')


FACE_VERTICES = {
    'east': (5, 1, 2, 6), 'west': (0, 4, 7, 3),
    'down': (5, 4, 0, 1), 'up': (2, 3, 7, 6),
    'north': (1, 0, 3, 2), 'south': (4, 5, 6, 7),
}
FACE_NORMALS = {'east': [1,0,0], 'west': [-1,0,0], 'down': [0,-1,0],
                'up': [0,1,0], 'north': [0,0,-1], 'south': [0,0,1]}
# TaCZ 1.1.6/1.2.0 FaceUVsItem.getFace() really returns the opposite
# FaceItem for east/west and up/down. Reproduce the quirk exactly.
FACE_UV_LOOKUP = {'east':'west','west':'east','up':'down','down':'up',
                  'north':'north','south':'south'}
# TaCZ registers functional hand renderers for these exact marker nodes.
# Do NOT protect arbitrary ancestors such as `gun_and_hand`: EOS uses those as
# compound gun+hand roots and protecting their subtree would disable the gun.
HAND_MARKER_RE = re.compile(r'^(left|right|thirdperson)[_ ]?hand(?:_pos)?$', re.IGNORECASE)
HAND_BODY_RE = re.compile(r'^(left|right)[_ ]?hand$', re.IGNORECASE)
SPECIAL_TOKENS = ('ocular', 'division', 'scope', 'lens', 'muzzle', 'magazine',
                  'bullet', 'shell', 'attachment', 'camera', 'view', 'laser',
                  'illuminated', 'translucent', 'thirdperson')
# Functional roots whose whole subtree is owned by a TaCZ FunctionalRenderer.
# Keep them as cubes in the conservative `safe` strategy; --convert-special /
# --strategy all opts into meshing them.
SPECIAL_SUBTREE_ROOTS = ('additional_magazine', 'magazine', 'magazine_bullet',
                         'ocular', 'ocular_ring', 'division', 'muzzle_flash')


def protected_bones(bones, extra=()):
    """Protect only real hand markers, never compound `*_and_hand` roots."""
    by_name = {b['name']: b for b in bones}
    roots = set()
    for b in bones:
        name = b['name']
        if name in extra:
            roots.add(name); continue
        if HAND_MARKER_RE.match(name):
            # `*_pos` markers are always hand anchors; other hand nodes only
            # if they actually carry hand geometry.
            if name.lower().endswith('_pos') or b.get('cubes') or b.get('poly_mesh'):
                roots.add(name)
        elif HAND_BODY_RE.match(name) and b.get('cubes'):
            roots.add(name)
    protected = set(roots)
    while True:
        children = {b['name'] for b in bones if b.get('parent') in protected}
        new = children - protected
        if not new:
            return protected
        protected.update(new)


def cross(a, b):
    return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]


def subtract(a, b):
    return [x-y for x, y in zip(a, b)]


def unit(v):
    length = math.sqrt(sum(x*x for x in v))
    return [x/length for x in v] if length > 1e-12 else [0,0,0]


def rotate_yup(v, degrees):
    """TaCZ BedrockPart applies Rz * Ry * Rx with JOML positive angles."""
    x, y, z = v
    for axis, deg in enumerate(degrees):
        angle = f32(float(deg)*math.pi/180.0)
        c, s = math.cos(angle), math.sin(angle)
        if axis == 0:
            y, z = c*y-s*z, s*y+c*z
        elif axis == 1:
            x, z = c*x+s*z, -s*x+c*z
        else:
            x, y = c*x-s*y, s*x+c*y
    return [f32(x), f32(y), f32(z)]


def _flip_to_native(local_yup, pivot):
    return [f32(local_yup[0]+pivot[0]), f32(pivot[1]-local_yup[1]), f32(local_yup[2]+pivot[2])]



def cube_faces(cube, bone, tex_width, tex_height):
    """TaCZ-faithful faces in bone-local Y-up space.

    Returns dicts with:
      local: 4 TaCZ-space positions, in TaCZ polygon order (outward winding)
      native: 4 absolute Bedrock positions for poly_mesh (same order)
      uvs: 4 normalized TaCZ UVs (u, v)
      normal: outward Y-up normal
    """
    if not isinstance(cube, dict):
        raise ConversionError('cube must be an object')
    unknown = set(cube) - {'origin','size','pivot','rotation','uv','inflate','mirror','name','color'}
    if unknown:
        raise ConversionError(f'Unsupported cube fields: {sorted(unknown)}')
    origin = [f32(x) for x in vector(cube.get('origin'), where='cube.origin')]
    size = [f32(x) for x in vector(cube.get('size'), where='cube.size')]
    # Negative dimensions are legal in TaCZ/Bedrock; BedrockCubeBox handles
    # them by reversing the box. Do not reject them.
    pivot = [f32(x) for x in vector(bone.get('pivot',[0,0,0]), where='bone.pivot')]
    rotated = cube.get('rotation') is not None
    rotation = vector(cube['rotation'], where='cube.rotation') if rotated else [0.0,0.0,0.0]
    cp = [f32(x) for x in vector(cube.get('pivot'), where='rotated cube.pivot')] if rotated else pivot
    delta = f32(number(cube.get('inflate',0), 'cube.inflate'))
    uv = cube.get('uv')
    if not isinstance(uv, (list, dict)):
        raise ConversionError('cube.uv must be box [u,v] or per-face object')
    box_uv = isinstance(uv, list)
    mirror = bool(cube.get('mirror', bone.get('mirror', False))) if box_uv else False

    # BedrockCubeBox local origin in TaCZ's Y-up, pivot-relative space.
    x0 = f32(origin[0] - cp[0])
    y0 = f32(f32(cp[1] - origin[1]) - size[1])
    z0 = f32(origin[2] - cp[2])
    x1 = f32(f32(x0 + size[0]) + delta)
    y1 = f32(f32(y0 + size[1]) + delta)
    z1 = f32(f32(z0 + size[2]) + delta)
    x0, y0, z0 = f32(x0-delta), f32(y0-delta), f32(z0-delta)
    if mirror:
        x0, x1 = x1, x0
    # Index order follows BedrockCubeBox exactly (v1..v8, 1-based).
    vertices = [[x0,y0,z0],[x1,y0,z0],[x1,y1,z0],[x0,y1,z0],
                [x0,y0,z1],[x1,y0,z1],[x1,y1,z1],[x0,y1,z1]]

    if box_uv:
        u, v = [f32(x) for x in vector(uv, 2, 'cube.uv')]
        dx, dy, dz = [int(x) for x in size]
        p1=f32(u+dz); p2=f32(p1+dx); p3=f32(p2+dx)
        p4=f32(p2+dz); p5=f32(p4+dx); p6=f32(v+dz); p7=f32(p6+dy)
        rects = {'down':(p1,v,p2,p6), 'up':(p2,p6,p3,v),
                 'west':(u,p6,p1,p7), 'north':(p1,p6,p2,p7),
                 'east':(p2,p6,p4,p7), 'south':(p4,p6,p5,p7)}
    else:
        if set(uv) - set(FACE_VERTICES):
            raise ConversionError(f'Unsupported UV face(s): {sorted(set(uv)-set(FACE_VERTICES))}')
        authored = {}
        for name, face in uv.items():
            if not isinstance(face, dict):
                raise ConversionError(f'Per-face UV {name!r} must be an object')
            # TaCZ's FaceItem only reads uv/uv_size; Gson silently ignores
            # extra authoring fields such as uv_rotation. Match that behavior.
            unsupported = set(face) - {'uv','uv_size','material_instance','uv_rotation'}
            if unsupported:
                raise ConversionError(f'Unsupported per-face UV properties on {name}: {sorted(unsupported)}')
            if face.get('material_instance') not in (None, '', 'default'):
                raise ConversionError('Per-face material_instance is not supported')
            a, b = [f32(x) for x in vector(face.get('uv'), 2, 'face.uv')]
            w, h = [f32(x) for x in vector(face.get('uv_size'), 2, 'face.uv_size')]
            authored[name] = (a, b, f32(a+w), f32(b+h))
        rects = {name: authored[FACE_UV_LOOKUP[name]] for name in FACE_VERTICES
                 if FACE_UV_LOOKUP[name] in authored}

    offset = [f32(cp[0]-pivot[0]), f32(pivot[1]-cp[1]), f32(cp[2]-pivot[2])]
    result = []
    for name, indices in FACE_VERTICES.items():
        if name not in rects:
            continue
        a,b,c,d = rects[name]
        uvs = [[f32(c/tex_width), f32(b/tex_height)],
               [f32(a/tex_width), f32(b/tex_height)],
               [f32(a/tex_width), f32(d/tex_height)],
               [f32(c/tex_width), f32(d/tex_height)]]
        local = [vertices[i][:] for i in indices]
        normal = FACE_NORMALS[name][:]
        if mirror:
            local.reverse(); uvs.reverse(); normal[0] = -normal[0]
        if rotated:
            local = [[f32(x+y) for x,y in zip(rotate_yup(v, rotation), offset)] for v in local]
            normal = rotate_yup(normal, rotation)
        else:
            local = [[f32(x+y) for x,y in zip(v, offset)] for v in local]
        # Drop zero-area side faces (e.g. a flat plane). Per-face UV EMPTY is
        # represented by TaCZ as four zero vertices, which is also dropped.
        if sum(x*x for x in cross(subtract(local[1],local[0]), subtract(local[2],local[0]))) < 1e-18:
            continue
        native = [_flip_to_native(v, pivot) for v in local]
        result.append({'local':local, 'native':native, 'uvs':uvs, 'normal':normal, 'face':name})
    return result


def _encode_position(target, pivot, axis):
    """Pick an f32 p with f32(p - pivot) closest to target (TML's math)."""
    desired = f32(-target if axis == 1 else target)
    candidate = f32(desired + pivot)
    options = [candidate]
    if candidate != 0:
        bits = struct.unpack('<I', struct.pack('<f', candidate))[0]
        for step in (-2,-1,1,2):
            n = bits + step
            if 0 < n < 0xff800000:
                options.append(struct.unpack('<f', struct.pack('<I', n))[0])
    return compact_float(min(options, key=lambda v: abs(f32(v-pivot)-desired)))


def _encode_uv_v(target):
    """Pick an f32 v with 1-v (computed in f32) closest to target."""
    desired = f32(target)
    candidate = f32(1.0 - desired)
    options = [candidate]
    if candidate != 0:
        bits = struct.unpack('<I', struct.pack('<f', candidate))[0]
        for step in (-2,-1,1,2):
            n = bits + step
            if 0 <= n < 0xff800000:
                options.append(struct.unpack('<f', struct.pack('<I', n))[0])
    return compact_float(min(options, key=lambda v: abs(f32(1.0-v)-desired)))


class MeshBuilder:
    def __init__(self, reverse_winding=True):
        self.mesh = {'normalized_uvs':True,'positions':[],'normals':[],'uvs':[],'polys':[]}
        self.indices = {key:{} for key in ('positions','normals','uvs')}
        self.reverse_winding = reverse_winding

    def index(self, key, values):
        values = tuple(compact_float(v) for v in values)
        table = self.indices[key]
        if values not in table:
            table[values] = len(self.mesh[key])
            self.mesh[key].append(list(values))
        return table[values]

    def face(self, positions, uvs, normal, reverse=None):
        if len(positions) not in (3,4):
            raise ConversionError('Internal error: polygon must be triangulated first')
        if reverse is None:
            reverse = self.reverse_winding
        if reverse and len(positions) >= 3:
            # TML's forced flat normal is F(cross(native)). TaCZ's cube
            # winding has outward cross in Y-up, so reverse it to make the
            # VBO normal outward. entityCutoutNoCull ignores winding.
            positions = list(reversed(positions)); uvs = list(reversed(uvs))
        ni = self.index('normals', normal)
        self.mesh['polys'].append([[self.index('positions',p), ni, self.index('uvs',uv)]
                                   for p,uv in zip(positions,uvs)])

    def add_cube(self, cube, bone, width, height):
        pivot = [f32(x) for x in bone.get('pivot',[0,0,0])]
        for face in cube_faces(cube, bone, width, height):
            positions = [[_encode_position(p[i],pivot[i],i) for i in range(3)] for p in face['local']]
            uvs = [[u, _encode_uv_v(v)] for u,v in face['uvs']]
            # Supply the native (Y-down) normal. TML ignores it while
            # FORCE_FLAT_SHADING is on, but keep it meaningful.
            normal = [face['normal'][0], -face['normal'][1], face['normal'][2]]
            # TaCZ face winding is not guaranteed outward for negative-size or
            # mirrored/rotated boxes. TML computes its VBO normal as
            # -cross(TaCZ winding). Reverse only when the raw winding is
            # outward, so the resulting VBO normal always matches the declared
            # outward normal. This is per-face, not unconditional.
            raw = cross(subtract(face['local'][1], face['local'][0]),
                        subtract(face['local'][2], face['local'][0]))
            if self.reverse_winding:
                reverse = sum(raw[i] * face['normal'][i] for i in range(3)) > 0
            else:
                reverse = False
            self.face(positions, uvs, normal, reverse=reverse)

    def add_existing(self, mesh, width, height):
        validate_mesh(mesh)
        source = mesh
        for poly in source['polys']:
            corners = [list(c) for c in poly]
            if len(corners) == 4 and corners[2] == corners[3]:
                corners = corners[:3]
            positions = [source['positions'][c[0]] for c in corners]
            uvs = [source['uvs'][c[2]] for c in corners]
            if not source.get('normalized_uvs', False):
                uvs = [[f32(f32(u)/width), f32(f32(v)/height)] for u,v in uvs]
            normal = [0.0,1.0,0.0]
            if len(positions) >= 3:
                n = cross(subtract(positions[1],positions[0]), subtract(positions[2],positions[0]))
                if sum(x*x for x in n) > 1e-18:
                    normal = unit(n)
            for tri in triangulate(positions):
                self.face([positions[i] for i in tri], [uvs[i] for i in tri], normal,
                          reverse=False)


def triangulate(points):
    """Ear-clip a planar n-gon; triangles/quads keep their corner order."""
    n = len(points)
    if n in (3,4):
        return [list(range(n))]
    if n < 3:
        raise ConversionError('Polygon has fewer than 3 corners')
    normal = [0.0,0.0,0.0]
    for p,q in zip(points, points[1:]+points[:1]):
        normal[0] += (p[1]-q[1])*(p[2]+q[2])
        normal[1] += (p[2]-q[2])*(p[0]+q[0])
        normal[2] += (p[0]-q[0])*(p[1]+q[1])
    normal = unit(normal)
    if normal == [0,0,0]:
        raise ConversionError('Cannot triangulate degenerate n-gon')
    scale = max(1.0, max(abs(x) for p in points for x in p))
    if any(abs(sum(a*b for a,b in zip(subtract(p,points[0]),normal))) > 1e-5*scale for p in points):
        raise ConversionError('Cannot triangulate non-planar n-gon')
    axis = max(range(3), key=lambda i: abs(normal[i]))
    pts = [[p[i] for i in range(3) if i != axis] for p in points]
    area = sum(p[0]*q[1]-q[0]*p[1] for p,q in zip(pts, pts[1:]+pts[:1]))
    sign = 1 if area > 0 else -1
    def orient(a,b,c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    remaining, result = list(range(n)), []
    guard = 0
    while len(remaining) > 3:
        guard += 1
        if guard > n*n:
            raise ConversionError('Ear clipping did not converge')
        for j,b in enumerate(remaining):
            a,c = remaining[j-1], remaining[(j+1)%len(remaining)]
            if sign*orient(pts[a],pts[b],pts[c]) <= 1e-12:
                continue
            if any(all(sign*orient(pts[u],pts[v],pts[k]) >= -1e-12
                       for u,v in ((a,b),(b,c),(c,a)))
                   for k in remaining if k not in (a,b,c)):
                continue
            result.append([a,b,c]); remaining.pop(j)
            break
        else:
            raise ConversionError('Cannot ear-clip n-gon (self-intersection or repeated vertices)')
    result.append(remaining)
    return result


def validate_mesh(mesh, *, output=False):
    if not isinstance(mesh, dict):
        raise ConversionError('poly_mesh must be a single object, never an array')
    if set(mesh) - {'normalized_uvs','positions','normals','uvs','polys'}:
        raise ConversionError('Unknown poly_mesh fields: %s' % sorted(set(mesh)-{'normalized_uvs','positions','normals','uvs','polys'}))
    if 'normalized_uvs' in mesh and not isinstance(mesh['normalized_uvs'], bool):
        raise ConversionError('normalized_uvs must be a boolean')
    for key,dim in [('positions',3),('normals',3),('uvs',2)]:
        if not isinstance(mesh.get(key), list) or not mesh[key]:
            raise ConversionError(f'poly_mesh.{key} must be a nonempty indexed array')
        for value in mesh[key]:
            for x in vector(value, dim, key):
                f32(x)
    if not isinstance(mesh.get('polys'), list) or not mesh['polys']:
        raise ConversionError('poly_mesh.polys must be a nonempty array')
    for poly in mesh['polys']:
        if not isinstance(poly, list) or len(poly) < 3 or (output and len(poly) > 4):
            raise ConversionError('Output polygons must have exactly 3 or 4 corners')
        for corner in poly:
            if not isinstance(corner, list) or len(corner) != 3:
                raise ConversionError('Polygon corner must be [position,normal,uv] indices')
            for key,idx in zip(('positions','normals','uvs'), corner):
                if isinstance(idx,bool) or not isinstance(idx,int) or not 0 <= idx < len(mesh[key]):
                    raise ConversionError(f'Out-of-bounds {key} index: {idx}')
    return sum(4 if len(p)==3 else len(p) for p in mesh['polys'])


def bake_mesh(mesh, pivot, width, height, *, allow_ngons=False):
    """Float32 mirror of TML 0.1.8/0.2.x PolyMesh; for offline comparison."""
    validate_mesh(mesh, output=not allow_ngons)
    positions = [[f32(v) for v in p] for p in mesh['positions']]
    result = []
    for poly in mesh['polys']:
        a,b,c = [positions[x[0]] for x in poly[:3]]
        u = [f32(b[i]-a[i]) for i in range(3)]
        v = [f32(c[i]-a[i]) for i in range(3)]
        n = [f32(f32(u[1]*v[2])-f32(u[2]*v[1])),
             f32(f32(u[2]*v[0])-f32(u[0]*v[2])),
             f32(f32(u[0]*v[1])-f32(u[1]*v[0]))]
        length = f32(math.sqrt(f32(f32(f32(n[0]*n[0])+f32(n[1]*n[1]))+f32(n[2]*n[2]))))
        if length > 1e-6:
            n = [f32(x/length) for x in n]
        for corner in poly + ([poly[2]] if len(poly) == 3 else []):
            p = positions[corner[0]]
            uv = [f32(x) for x in mesh['uvs'][corner[2]]]
            xyz = [f32(f32(p[0]-f32(pivot[0]))/16),
                   f32(-f32(p[1]-f32(pivot[1]))/16),
                   f32(f32(p[2]-f32(pivot[2]))/16)]
            if not mesh.get('normalized_uvs', False):
                uv = [f32(uv[0]/width), f32(uv[1]/height)]
            result.append({'pos':xyz, 'uv':[uv[0], f32(1-uv[1])],
                           'normal':[n[0], f32(-n[1]), n[2]], 'poly':poly})
    return result
