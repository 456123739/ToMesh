"""Optional offline visual A/B renderer (numpy + Pillow).

Renders the original cube model and the converted mesh with the same bone
matrices, texture, camera and animation keyframe, then reports pixel/edge
differences. This is a software check, not a Minecraft renderer.
"""
from __future__ import annotations
import math
from pathlib import Path

try:
    import numpy as np
    from PIL import Image
except Exception as exc:  # pragma: no cover - optional dependency
    np = None
    Image = None
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None

from .geometry import bake_mesh, cube_faces, f32, protected_bones


def _mat():
    return np.eye(4, dtype=np.float64)


def T(x, y, z):
    m = _mat(); m[0,3]=x; m[1,3]=y; m[2,3]=z; return m


def Rx(deg):
    a=math.radians(deg); c,s=math.cos(a),math.sin(a)
    m=_mat(); m[1,1]=c; m[1,2]=-s; m[2,1]=s; m[2,2]=c; return m


def Ry(deg):
    a=math.radians(deg); c,s=math.cos(a),math.sin(a)
    m=_mat(); m[0,0]=c; m[0,2]=s; m[2,0]=-s; m[2,2]=c; return m


def Rz(deg):
    a=math.radians(deg); c,s=math.cos(a),math.sin(a)
    m=_mat(); m[0,0]=c; m[0,1]=-s; m[1,0]=s; m[1,1]=c; return m


def S(x,y,z):
    m=_mat(); m[0,0]=x; m[1,1]=y; m[2,2]=z; return m


def quat_euler(v):
    """TaCZ MathUtil.toQuaternion(pitch,yaw,roll) -> matrix."""
    if len(v) == 4:
        x,y,z,w = v
        n=math.sqrt(x*x+y*y+z*z+w*w) or 1
        x,y,z,w=x/n,y/n,z/n,w/n
        return np.array([
            [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w), 0],
            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w), 0],
            [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y), 0],
            [0,0,0,1]], dtype=np.float64)
    pitch,yaw,roll = [float(x) for x in v]
    return Rz(roll) @ Ry(yaw) @ Rx(pitch)


def bone_local(bone, parent, channels):
    pivot = [float(x) for x in bone.get('pivot',[0,0,0])]
    if parent:
        pp = [float(x) for x in parent.get('pivot',[0,0,0])]
        tx,ty,tz = (pivot[0]-pp[0])/16.0, (pp[1]-pivot[1])/16.0, (pivot[2]-pp[2])/16.0
    else:
        tx,ty,tz = pivot[0]/16.0, (24.0-pivot[1])/16.0, pivot[2]/16.0
    rot = [float(x) for x in bone.get('rotation',[0,0,0])]
    # TaCZ BedrockPart translates by offsetX/Y/Z BEFORE rotating. The old
    # renderer composed animation translation after rotation, so the gun and
    # the mesh were both previewed in the wrong place.
    ap = channels.get('position')
    ox, oy, oz = (float(ap[0])/16.0, -float(ap[1])/16.0, float(ap[2])/16.0) if ap else (0.0, 0.0, 0.0)
    m = T(tx + ox, ty + oy, tz + oz) @ Rz(rot[2]) @ Ry(rot[1]) @ Rx(rot[0])
    if channels.get('rotation') is not None:
        m = m @ quat_euler(channels['rotation'])
    if channels.get('scale') is not None:
        s = [float(x) for x in channels['scale']]
        m = m @ S(s[0],s[1],s[2])
    return m


def world_matrices(info, anim_bones=None):
    anim_bones = anim_bones or {}
    by = info['by_name']; memo = {}
    def get(name):
        if name in memo:
            return memo[name]
        b = by[name]; parent = by.get(b.get('parent'))
        m = (get(parent['name']) if parent else _mat()) @ bone_local(b, parent, anim_bones.get(name, {}))
        memo[name] = m
        return m
    for name in by:
        get(name)
    return memo


def _triangulate_quad(pts):
    return [(0,1,2), (0,2,3)]


def collect_geometry(info, worlds, side, ignore_bones=None):
    """side='original' uses cubes; 'converted' prefers poly_mesh.

    ignore_bones defaults to TaCZ hand markers: those are drawn by TaCZ's
    functional player-arm renderer, not with the gun texture. Including them
    made the preview look like a gun-textured block stuck to the weapon.
    """
    tw, th = info['texture_width'], info['texture_height']
    ignore_bones = set(ignore_bones) if ignore_bones is not None else protected_bones(info['bones'])
    tris = []
    seq = 0
    for bone in info['bones']:
        if bone['name'] in ignore_bones:
            continue
        world = worlds[bone['name']]
        normal_mat = np.linalg.inv(world[:3,:3]).T if abs(np.linalg.det(world[:3,:3])) > 1e-12 else np.eye(3)
        use_mesh = side == 'converted' and bone.get('poly_mesh') is not None
        if use_mesh:
            baked = bake_mesh(bone['poly_mesh'], bone.get('pivot',[0,0,0]), tw, th)
            cursor = 0
            for poly in bone['poly_mesh']['polys']:
                n = 4 if len(poly) == 3 else len(poly)
                verts = baked[cursor:cursor+n]; cursor += n
                if len(poly) == 3:
                    verts = verts[:3]
                if len(verts) < 3:
                    continue
                pts = [world @ np.array([v['pos'][0],v['pos'][1],v['pos'][2],1.0]) for v in verts]
                uvs = [(v['uv'][0], v['uv'][1]) for v in verts]
                nrm = normal_mat @ np.array(baked[cursor-n]['normal'], dtype=np.float64)
                for a,b,c in _triangulate_quad(pts):
                    tris.append((pts[a][:3],pts[b][:3],pts[c][:3],uvs[a],uvs[b],uvs[c],nrm,seq))
                seq += 1
        else:
            for cube in bone.get('cubes', []) or []:
                for face in cube_faces(cube, bone, tw, th):
                    pts = []
                    for p in face['local']:
                        v = np.array([p[0]/16.0,p[1]/16.0,p[2]/16.0,1.0])
                        pts.append(world @ v)
                    uvs = [(u,v) for u,v in face['uvs']]
                    nrm = normal_mat @ np.array(face['normal'], dtype=np.float64)
                    for a,b,c in _triangulate_quad(pts):
                        tris.append((pts[a][:3],pts[b][:3],pts[c][:3],uvs[a],uvs[b],uvs[c],nrm,seq))
                    seq += 1
    return tris


def load_texture(path):
    img = Image.open(path).convert('RGBA')
    return np.asarray(img, dtype=np.float64) / 255.0


def camera_matrix(yaw=25, pitch=-12):
    return Ry(yaw) @ Rx(pitch)


def frame_for(tris, yaw, pitch, W, H):
    cam = camera_matrix(yaw,pitch)
    pts = []
    for t in tris:
        for p in t[:3]:
            pts.append(p)
    if not pts:
        return (0.0,0.0,1.0)
    pc = (cam @ np.c_[np.array(pts), np.ones(len(pts))].T).T[:,:3]
    minx,miny = pc[:,0].min(), pc[:,1].min()
    maxx,maxy = pc[:,0].max(), pc[:,1].max()
    cx,cy = (minx+maxx)/2, (miny+maxy)/2
    span = max(maxx-minx, maxy-miny, 1e-6)
    return (cx,cy,0.86*min(W,H)/span)


def render(tris, texture, size=480, yaw=25, pitch=-12, bg=(0.10,0.11,0.13), frame=None, stabilize=False):
    ss = 2
    W = H = size*ss
    color = np.empty((H,W,3), dtype=np.float64); color[:] = bg
    zbuf = np.full((H,W), np.inf, dtype=np.float64)
    cam = camera_matrix(yaw,pitch)
    if frame is None:
        frame = frame_for(tris,yaw,pitch,W,H)
    cx,cy,scale = frame
    # Headlight in camera space: keeps the preview readable from every view
    # while still making an inverted normal visibly dark.
    light = cam[:3,:3] @ np.array([0.35, 0.45, 1.0])
    light /= np.linalg.norm(light)
    tex_h,tex_w = texture.shape[:2]
    for tri in tris:
        p = [cam @ np.array([q[0],q[1],q[2],1.0]) for q in tri[:3]]
        P = np.array([[ (q[0]-cx)*scale + W/2, -(q[1]-cy)*scale + H/2, q[2]] for q in p])
        uvs = tri[3:6]
        n = tri[6]
        if np.linalg.norm(n) > 1e-12:
            n = n/np.linalg.norm(n)
        # Signed lighting: an inverted normal becomes visibly dark instead of
        # being hidden by abs(). No depth-bias trick is applied to the report.
        d = float(np.dot(n, light))
        shade = 0.45 + 0.55*max(0.0, d)
        xs = P[:,0]; ys = P[:,1]
        minpx,maxpx = int(max(0,math.floor(xs.min()))), int(min(W-1,math.ceil(xs.max())))
        minpy,maxpy = int(max(0,math.floor(ys.min()))), int(min(H-1,math.ceil(ys.max())))
        if minpx > maxpx or minpy > maxpy:
            continue
        area = (xs[1]-xs[0])*(ys[2]-ys[0])-(xs[2]-xs[0])*(ys[1]-ys[0])
        if abs(area) < 1e-12:
            continue
        gx,gy = np.meshgrid(np.arange(minpx,maxpx+1)+0.5, np.arange(minpy,maxpy+1)+0.5)
        w0 = ((xs[1]-gx)*(ys[2]-gy)-(xs[2]-gx)*(ys[1]-gy))/area
        w1 = ((xs[2]-gx)*(ys[0]-gy)-(xs[0]-gx)*(ys[2]-gy))/area
        w2 = 1-w0-w1
        mask = (w0>=-1e-7)&(w1>=-1e-7)&(w2>=-1e-7)
        if not mask.any():
            continue
        z = w0*P[0,2]+w1*P[1,2]+w2*P[2,2]
        if stabilize:
            z = z + tri[7]*1e-9
        u = w0*uvs[0][0]+w1*uvs[1][0]+w2*uvs[2][0]
        v = w0*uvs[0][1]+w1*uvs[1][1]+w2*uvs[2][1]
        tx = np.clip((u*tex_w).astype(np.int64),0,tex_w-1)
        ty = np.clip((v*tex_h).astype(np.int64),0,tex_h-1)
        rgba = texture[ty,tx]
        alpha = rgba[...,3]
        mask &= alpha > 0.35
        if not mask.any():
            continue
        sub_z = zbuf[minpy:maxpy+1,minpx:maxpx+1]
        take = mask & (z < sub_z)
        if not take.any():
            continue
        rgb = rgba[...,:3]*shade
        sub_c = color[minpy:maxpy+1,minpx:maxpx+1]
        sub_c[take] = rgb[take]
        sub_z[take] = z[take]
    # downsample
    color = color.reshape(size,ss,size,ss,3).mean(axis=(1,3))
    return np.clip(color,0,1), zbuf


def _dilate(mask):
    out = mask.copy()
    for dy in (-1,0,1):
        for dx in (-1,0,1):
            shifted = np.roll(np.roll(mask, dy, axis=0), dx, axis=1)
            out |= shifted
    return out


def diff_metrics(a, b):
    d = np.abs(a-b)
    mae = float(d.mean())
    mismatch = float((d.max(axis=2) > 8/255).mean())
    # silhouette relative to background: use corner color
    bg = a[0,0]
    sa = np.linalg.norm(a-bg,axis=2) > 0.04
    sb = np.linalg.norm(b-bg,axis=2) > 0.04
    inter = np.logical_and(sa,sb).sum(); union = np.logical_or(sa,sb).sum()
    iou = float(inter/union) if union else 1.0
    ta, tb = _dilate(sa), _dilate(sb)
    tinter = np.logical_and(ta,tb).sum(); tunion = np.logical_or(ta,tb).sum()
    iou_t = float(tinter/tunion) if tunion else 1.0
    inner = sa & sb
    # Erode (the old code dilated, which made the "interior" metric looser).
    inner = ~_dilate(~inner)
    inner = ~_dilate(~inner)
    inner_mismatch = float((d.max(axis=2)[inner] > 8/255).mean()) if inner.any() else 0.0
    return {'mae':mae,'mismatch_fraction':mismatch,'silhouette_iou':iou,
            'silhouette_iou_tolerant':iou_t,'interior_mismatch':inner_mismatch}


def render_ab(original_info, converted_info, texture_path, out_dir, *,
              poses=None, views=None, size=480, ignore_bones=None):
    if np is None:
        raise RuntimeError(f'visual verification needs numpy and Pillow: {_IMPORT_ERROR}')
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    tex = load_texture(texture_path)
    poses = poses or [('rest', None)]
    views = views or [('threequarter',25,-12),('side',90,-8),('front',0,-8)]
    results = []
    for pose_name, anim in poses:
        ow = world_matrices(original_info, anim)
        cw = world_matrices(converted_info, anim)
        ot = collect_geometry(original_info, ow, 'original', ignore_bones)
        ct = collect_geometry(converted_info, cw, 'converted', ignore_bones)
        for view_name,yaw,pitch in views:
            frame = frame_for(ot+ct, yaw, pitch, size*2, size*2)
            oimg,_ = render(ot,tex,size=size,yaw=yaw,pitch=pitch,frame=frame)
            cimg,_ = render(ct,tex,size=size,yaw=yaw,pitch=pitch,frame=frame)
            met = diff_metrics(oimg,cimg)
            # Visual comparison is advisory. It must not be reported as a
            # correctness proof: the renderer is not Minecraft, and a shared
            # simulation error would look identical on both sides.
            met['advisory'] = True
            # Composite: original | converted | amplified diff
            diff = np.clip(np.abs(oimg-cimg)*6,0,1)
            strip = np.concatenate([oimg,np.ones((size,4,3))*0.2,cimg,
                                    np.ones((size,4,3))*0.2,diff],axis=1)
            name = f'{pose_name}_{view_name}'
            Image.fromarray((np.clip(strip,0,1)*255).astype(np.uint8)).save(out_dir/f'{name}.png')
            results.append({'pose':pose_name,'view':view_name,**met,
                            'image':str(out_dir/f'{name}.png')})
    return results
