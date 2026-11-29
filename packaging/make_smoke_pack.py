#!/usr/bin/env python3
"""Build a CC0 synthetic desktop fixture: one supported gun + one blocked gun.

It reuses the repository's generated probe, never a local/reference gun pack.
Both ZIP and directory candidates are left beside the copied desktop binary.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import runpy
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    pack = root / 'ToMeshProbe'
    zip_path = root / 'ToMeshDesktopSmoke.zip'
    if pack.exists() or zip_path.exists():
        raise FileExistsError('Use a fresh smoke-test directory; existing fixtures are never overwritten.')
    factory = runpy.run_path(str(ROOT / 'tests' / 'make_probe_pack.py'))
    factory['main'](root)
    namespace = 'tomeshprobe'
    display = json.loads((pack / 'assets' / namespace / 'display' / 'guns' / 'probe_display.json').read_text(encoding='utf-8'))
    display['model'] = f'{namespace}:gun/intentionally_missing'
    (pack / 'assets' / namespace / 'display' / 'guns' / 'blocked_display.json').write_text(
        json.dumps(display, indent=2), encoding='utf-8')
    index = {'name': 'Desktop missing-dependency fixture', 'display': f'{namespace}:blocked_display',
             'data': f'{namespace}:probe_data', 'type': 'pistol'}
    (pack / 'data' / namespace / 'index' / 'guns' / 'blocked.json').write_text(
        json.dumps(index, indent=2), encoding='utf-8')
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(pack.rglob('*')):
            if path.is_file():
                archive.write(path, path.relative_to(pack).as_posix())
    (root / 'fixture.json').write_text(json.dumps({
        'fixture': 'ToMeshDesktopSmoke', 'license': 'CC0-1.0',
        'zip': str(zip_path), 'sha256': hashlib.sha256(zip_path.read_bytes()).hexdigest(),
        'expected_supported': 1, 'expected_blocked': 1,
        'purpose': 'Convert a healthy gun without a missing dependency in another gun aborting the batch.'
    }, indent=2) + '\n', encoding='utf-8')
    print(zip_path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
