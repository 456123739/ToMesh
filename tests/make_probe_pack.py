#!/usr/bin/env python3
"""Create a tiny, valid TaCZ gun pack used as ToMesh's format probe.

It intentionally mixes box UV, per-face UV, a rotated cube, several cubes in
one bone, and two hand bones that must stay cuboids.
"""
from __future__ import annotations
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tomesh.jsonio import write_json  # noqa: E402

from PIL import Image, ImageDraw  # noqa: E402


def make_texture(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGBA', (64, 64), (28, 30, 36, 255))
    d = ImageDraw.Draw(img)
    colors = [(220, 70, 70, 255), (70, 160, 220, 255), (90, 200, 110, 255),
              (230, 200, 70, 255), (190, 90, 210, 255), (70, 210, 200, 255)]
    for i, color in enumerate(colors):
        x = (i % 3) * 21; y = (i // 3) * 21
        d.rectangle([x, y, x + 20, y + 20], fill=color, outline=(255, 255, 255, 255))
    # Distinct top/bottom bands so a V flip is visible.
    d.rectangle([0, 0, 63, 3], fill=(255, 255, 255, 255))
    d.rectangle([0, 60, 63, 63], fill=(0, 0, 0, 255))
    img.save(path)


def main(out: Path):
    ns = 'tomeshprobe'
    pack = out / 'ToMeshProbe'
    (pack / 'assets' / ns / 'geo_models' / 'gun').mkdir(parents=True, exist_ok=True)
    (pack / 'assets' / ns / 'display' / 'guns').mkdir(parents=True, exist_ok=True)
    (pack / 'assets' / ns / 'animations').mkdir(parents=True, exist_ok=True)
    (pack / 'assets' / ns / 'textures' / 'gun' / 'uv').mkdir(parents=True, exist_ok=True)
    (pack / 'data' / ns / 'index' / 'guns').mkdir(parents=True, exist_ok=True)
    (pack / 'data' / ns / 'data' / 'guns').mkdir(parents=True, exist_ok=True)
    write_json(pack / 'gunpack.meta.json', {'namespace': ns})
    write_json(pack / 'assets' / ns / 'gunpack_info.json', {
        'version': '1.0.0', 'name': 'pack.tomeshprobe.name',
        'desc': 'pack.tomeshprobe.desc', 'license': 'CC0-1.0',
        'authors': ['ToMesh'], 'date': '2026-11-29',
        'url': 'https://example.invalid/tomesh-probe',
    })
    write_json(pack / 'assets' / ns / 'lang' / 'en_us.json', {
        f'{ns}.gun.probe.name': 'ToMesh Probe',
        'pack.tomeshprobe.name': 'ToMesh Probe Pack',
        'pack.tomeshprobe.desc': 'Minimal offline conversion fixture',
    })
    geo = {
        'format_version': '1.12.0',
        'minecraft:geometry': [{
            'description': {
                'identifier': 'geometry.tomeshprobe.probe',
                'texture_width': 64, 'texture_height': 64,
                'visible_bounds_width': 3, 'visible_bounds_height': 2,
                'visible_bounds_offset': [0, 0.5, 0],
            },
            'bones': [
                {'name': 'root', 'pivot': [0, 24, 0]},
                {'name': 'body', 'parent': 'root', 'pivot': [0, 24, 0], 'cubes': [
                    {'origin': [0, 20, 0], 'size': [8, 4, 12], 'uv': [0, 0]},
                    {'origin': [3, 21, 12], 'size': [2, 2, 8], 'uv': [0, 32]},
                    {'origin': [2, 22, 3], 'size': [4, 2, 2], 'uv': [24, 0],
                     'rotation': [0, 25, 0], 'pivot': [4, 24, 4]},
                ]},
                {'name': 'panel', 'parent': 'body', 'pivot': [0, 24, 6], 'cubes': [
                    {'origin': [8, 21, 4], 'size': [0.5, 2, 4], 'pivot': [8, 24, 6],
                     'rotation': [0, 0, 20],
                     'uv': {
                         'east': {'uv': [0, 42], 'uv_size': [6, 6]},
                         'west': {'uv': [8, 42], 'uv_size': [6, 6]},
                         'up': {'uv': [16, 42], 'uv_size': [6, 6]},
                         'down': {'uv': [24, 42], 'uv_size': [6, 6]},
                         'north': {'uv': [32, 42], 'uv_size': [6, 6]},
                         'south': {'uv': [40, 42], 'uv_size': [6, 6]},
                     }},
                ]},
                {'name': 'righthand_pos', 'parent': 'root', 'pivot': [1, 23, 2],
                 'cubes': [{'origin': [0, 22, 1], 'size': [2, 2, 2], 'uv': [48, 0]}]},
                {'name': 'lefthand_pos', 'parent': 'root', 'pivot': [7, 23, 2],
                 'cubes': [{'origin': [6, 22, 1], 'size': [2, 2, 2], 'uv': [48, 8]}]},
            ],
        }],
    }
    write_json(pack / 'assets' / ns / 'geo_models' / 'gun' / 'probe_geo.json', geo)
    display = {
        'model': f'{ns}:gun/probe_geo',
        'texture': f'{ns}:gun/uv/probe',
        'animation': f'{ns}:probe',
        'use_default_animation': 'rifle',
        'transform': {'scale': {'thirdperson': [0.6, 0.6, 0.6],
                                'ground': [0.6, 0.6, 0.6],
                                'fixed': [1.2, 1.2, 1.2]}},
        'muzzle_flash': {'texture': 'tacz:flash/common_muzzle_flash', 'scale': 0.5},
    }
    write_json(pack / 'assets' / ns / 'display' / 'guns' / 'probe_display.json', display)
    anim = {
        'format_version': '1.8.0',
        'animations': {
            'static_idle': {'animation_length': 0.1, 'bones': {
                'root': {'rotation': [0, 0, 0], 'position': [0, 0, 0]},
                'body': {'rotation': [0, 0, 0]},
            }},
            'draw': {'animation_length': 0.4, 'bones': {
                'root': {'rotation': {'0.0': [10, -20, 30], '0.2': [4, -8, 12],
                                      '0.4': [0, 0, 0]},
                         'position': {'0.0': [0, -2, 0], '0.4': [0, 0, 0]}},
                'body': {'rotation': {'0.0': [0, 15, 0], '0.2': [0, 5, 0], '0.4': [0, 0, 0]}},
                'panel': {'rotation': {'0.0': [0, 0, 10], '0.4': [0, 0, 0]}},
            }},
            'shoot': {'animation_length': 0.2, 'bones': {
                'root': {'rotation': {'0.0': [0, 0, 0], '0.05': [-4, 0, 0], '0.2': [0, 0, 0]}},
            }},
        },
    }
    write_json(pack / 'assets' / ns / 'animations' / 'probe.animation.json', anim)
    write_json(pack / 'data' / ns / 'index' / 'guns' / 'probe.json', {
        'name': f'{ns}.gun.probe.name',
        'display': f'{ns}:probe_display',
        'data': f'{ns}:probe_data',
        'type': 'pistol',
    })
    write_json(pack / 'data' / ns / 'data' / 'guns' / 'probe_data.json', {
        'allow_ammo_unload': True, 'ammo': 'tacz:9mm', 'rpm': 400,
        'bullet': {'life': 0.8, 'bullet_amount': 1, 'damage': 6,
                   'tracer_count_interval': 0,
                   'extra_damage': {'armor_ignore': 0, 'head_shot_multiplier': 1.5,
                                    'damage_adjust': [{'distance': 18, 'damage': 7},
                                                      {'distance': 45, 'damage': 5},
                                                      {'distance': 'infinite', 'damage': 4}]},
                   'speed': 150, 'gravity': 0.15, 'knockback': 0,
                   'friction': 0.025, 'ignite': False, 'pierce': 1},
        'ammo_amount': 17, 'extended_mag_ammo_amount': [20, 25, 30],
        'bolt': 'closed_bolt',
        'reload': {'type': 'magazine',
                   'feed': {'empty': 1.63, 'tactical': 1.05},
                   'cooldown': {'empty': 1.88, 'tactical': 1.5}},
        'draw_time': 0.32, 'put_away_time': 0.35, 'aim_time': 0.16,
        'sprint_time': 0.05, 'weight': 1,
        'movement_speed': {'base': 0.0, 'aim': 0, 'reload': 0.1},
        'crawl_recoil_multiplier': 0.75, 'fire_mode': ['semi'],
        'allow_attachment_types': ['scope', 'muzzle', 'extended_mag', 'laser'],
        'recoil': {'pitch': [{'time': 0, 'value': [1, 1]},
                             {'time': 0.1, 'value': [1, 1]},
                             {'time': 0.25, 'value': [0.1, 0.1]},
                             {'time': 0.3, 'value': [0.05, 0.05]},
                             {'time': 0.35, 'value': [0, 0]}],
                   'yaw': [{'time': 0, 'value': [-0.5, 0.5]},
                           {'time': 0.2, 'value': [0, 0]},
                           {'time': 0.3, 'value': [0, 0]}]},
        'inaccuracy': {'stand': 2, 'move': 2.5, 'sneak': 1.5,
                       'lie': 0.75, 'aim': 0.2},
    })
    make_texture(pack / 'assets' / ns / 'textures' / 'gun' / 'uv' / 'probe.png')
    print(pack)


if __name__ == '__main__':
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'build' / 'probe_pack')
