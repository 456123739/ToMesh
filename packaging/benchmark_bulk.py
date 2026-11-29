#!/usr/bin/env python3
"""Generate and benchmark a synthetic bulk TaCZ pack.

This is an offline stress harness, not a claim that every real pack has the
same geometry. It exercises the exact service path with N indexed guns,
bounded CPU workers, compact audit, staged conversion, streamed ZIP output,
standard verification, progress events, and peak RSS reporting where
resource.getrusage is available.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import resource
import shutil
import sys
import time
import zipfile
import struct
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tomesh.jsonio import write_json
from tomesh.service import convert_pack


def _png_rgba(width=64, height=64):
    rows = b''.join(b'\x00' + bytes((80, 120, 180, 255)) * width for _ in range(height))
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' +
            chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows, 1)) + chunk(b'IEND', b''))


def make_pack(root: Path, guns: int):
    pack = root / 'BulkBench'
    ns = 'bulkbench'
    (pack / 'assets' / ns / 'geo_models' / 'gun').mkdir(parents=True)
    (pack / 'assets' / ns / 'display' / 'guns').mkdir(parents=True)
    (pack / 'assets' / ns / 'textures' / 'gun').mkdir(parents=True)
    (pack / 'data' / ns / 'index' / 'guns').mkdir(parents=True)
    write_json(pack / 'gunpack.meta.json', {'namespace': ns})
    for i in range(guns):
        gid = f'gun_{i:05d}'
        geo = {'format_version': '1.12.0', 'minecraft:geometry': [{
            'description': {'texture_width': 64, 'texture_height': 64},
            'bones': [{'name': 'root', 'pivot': [0, 24, 0]},
                      {'name': 'body', 'parent': 'root', 'pivot': [0, 24, 0],
                       'cubes': [
                           {'origin': [0, 20, 0], 'size': [8, 4, 12], 'uv': [0, 0]},
                           {'origin': [1, 21, 12], 'size': [6, 2, 4], 'uv': [0, 8]},
                           {'origin': [2, 22, -3], 'size': [-2, 2, 3], 'uv': [8, 0]},
                       ]}],
        }]}
        write_json(pack / 'assets' / ns / 'geo_models' / 'gun' / f'{gid}.json', geo)
        write_json(pack / 'assets' / ns / 'display' / 'guns' / f'{gid}.json', {
            'model': f'{ns}:gun/{gid}', 'texture': f'{ns}:gun/{gid}'})
        (pack / 'assets' / ns / 'textures' / 'gun' / f'{gid}.png').write_bytes(_png_rgba())
        write_json(pack / 'data' / ns / 'index' / 'guns' / f'{gid}.json', {
            'name': f'bulkbench.{gid}', 'display': f'{ns}:gun_{i:05d}',
            'data': f'{ns}:{gid}_data', 'type': 'pistol'})
    return pack


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--guns', type=int, default=1000)
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--root', type=Path, default=Path('/tmp/tomesh-bulk-benchmark'))
    ap.add_argument('--keep', action='store_true')
    args = ap.parse_args(argv)
    root = args.root.resolve()
    if root.exists(): shutil.rmtree(root)
    root.mkdir(parents=True)
    pack = make_pack(root, args.guns)
    output = root / 'out'
    events = []
    started = time.perf_counter()
    def progress(message, current, total):
        if not events or current == total or current - events[-1][1] >= max(1, args.guns // 20):
            events.append((message, current, total))
    result = convert_pack(pack, output, workers=args.workers, visual=False,
                          verify_mode='standard', progress=progress)
    elapsed = time.perf_counter() - started
    peak_parent = getattr(resource.getrusage(resource.RUSAGE_SELF), 'ru_maxrss', 0)
    peak_children = getattr(resource.getrusage(resource.RUSAGE_CHILDREN), 'ru_maxrss', 0)
    report = {'guns': args.guns, 'workers': args.workers, 'elapsed_seconds': round(elapsed, 3),
              'peak_rss_parent_kib': peak_parent, 'peak_rss_children_kib': peak_children, 'ok': result['ok'], 'converted_guns': result['converted_guns'],
              'checks': len(result['checks']), 'timings': result.get('timings'),
              'output_zip': result['output_zip'], 'progress_events': len(events),
              'first_events': events[:3], 'last_event': events[-1] if events else None,
              'note': 'Synthetic 3-cube/gun workload; use real packs for final capacity planning.'}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not args.keep:
        shutil.rmtree(root, ignore_errors=True)
    return 0 if result['ok'] else 3

if __name__ == '__main__':
    raise SystemExit(main())
