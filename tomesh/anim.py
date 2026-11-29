"""Small Bedrock animation sampler matching TaCZ's keyframe semantics.

TaCZ stores translation keyframes in blocks (raw pixels * 0.0625), rotation
keyframes in radians, and supports `pre`/`post` tangents plus CATMULLROM.
This module keeps rotation in degrees and divides translation at the end;
linear/spline operations commute with that constant scale.
"""
from __future__ import annotations
import math

CHANNELS = ('rotation', 'position', 'scale')


def _vec(value):
    if isinstance(value, (int, float)):
        return [float(value)] * 3
    if isinstance(value, list) and len(value) >= 3:
        return [float(value[0]), float(value[1]), float(value[2])]
    return None


def _keyframes(value):
    """Return [(time, data, pre, post, lerp)] sorted."""
    if isinstance(value, (int, float)):
        return [(0.0, [float(value)] * 3, None, None, 'linear')]
    if isinstance(value, list):
        v = _vec(value)
        return [(0.0, v, None, None, 'linear')] if v else []
    if not isinstance(value, dict):
        return []
    numeric = []
    for k, v in value.items():
        try:
            numeric.append((float(k), v))
        except (TypeError, ValueError):
            pass
    if not numeric:
        # A single keyframe object at t=0.
        numeric = [(0.0, value)]
    out = []
    for t, frame in numeric:
        if isinstance(frame, list):
            v = _vec(frame)
            if v:
                out.append((t, v, None, None, 'linear'))
        elif isinstance(frame, dict):
            pre = _vec(frame.get('pre')) if frame.get('pre') is not None else None
            post = _vec(frame.get('post')) if frame.get('post') is not None else None
            data = _vec(frame.get('data')) if frame.get('data') is not None else None
            lerp = str(frame.get('lerp_mode', 'linear')).lower()
            out.append((t, data, pre, post, lerp))
    return sorted(out, key=lambda x: x[0])


def _value(key, use_post=False):
    if use_post and key[3] is not None:
        return key[3]
    if key[2] is not None:
        return key[2]
    return key[1] or [0.0, 0.0, 0.0]


def _spline(y, alpha):
    # TaCZ MathUtil.splineCurve(y, 0.5, alpha), per component.
    t2 = alpha * alpha
    t3 = alpha * t2
    h1 = 2 * t3 - 3 * t2 + 1
    h2 = -2 * t3 + 3 * t2
    h3 = t3 - 2 * t2 + alpha
    h4 = t3 - t2
    out = []
    for i in range(3):
        v0 = (y[2][i] - y[0][i]) * 0.5
        v1 = (y[3][i] - y[1][i]) * 0.5
        out.append(h1 * y[1][i] + h2 * y[2][i] + h3 * v0 + h4 * v1)
    return out


def _sample(value, t):
    keys = _keyframes(value)
    if not keys:
        return None
    if len(keys) == 1:
        return _value(keys[0])
    if t <= keys[0][0]:
        return _value(keys[0])
    if t >= keys[-1][0]:
        return _value(keys[-1])
    for i in range(len(keys) - 1):
        a, b = keys[i], keys[i + 1]
        if not (a[0] <= t <= b[0]):
            continue
        span = b[0] - a[0]
        alpha = (t - a[0]) / span if span > 0 else 0.0
        if a[4] == 'catmullrom' or b[4] == 'catmullrom':
            prev = keys[i - 1] if i > 0 else a
            nxt = keys[i + 2] if i + 2 < len(keys) else b
            vals = [_value(prev, True), _value(a), _value(b), _value(nxt)]
            return _spline(vals, alpha)
        v0 = _value(a, True)
        v1 = _value(b, False)
        return [v0[k] + (v1[k] - v0[k]) * alpha for k in range(3)]
    return _value(keys[-1])


def sample_animation(animation, t):
    """Return {bone: {rotation: degrees, position: blocks, scale: factors}}."""
    out = {}
    if not isinstance(animation, dict):
        return out
    bones = animation.get('bones')
    if not isinstance(bones, dict):
        return out
    for bone, channels in bones.items():
        if not isinstance(channels, dict):
            continue
        item = {}
        rot = _sample(channels.get('rotation'), t) if 'rotation' in channels else None
        pos = _sample(channels.get('position'), t) if 'position' in channels else None
        scale = _sample(channels.get('scale'), t) if 'scale' in channels else None
        if rot is not None:
            item['rotation'] = rot
        if pos is not None:
            # Keep Bedrock animation positions in pixels here. visual.bone_local
            # is the single place that converts them to model blocks, matching
            # TaCZ ModelTranslateListener's /16 at application time.
            item['position'] = pos
        if scale is not None:
            item['scale'] = scale
        if item:
            out[bone] = item
    return out


def key_times(animation):
    times = set()
    if not isinstance(animation, dict):
        return []
    for channels in (animation.get('bones') or {}).values():
        if not isinstance(channels, dict):
            continue
        for key in CHANNELS:
            for t, *_ in _keyframes(channels.get(key)):
                times.add(t)
    return sorted(times)
