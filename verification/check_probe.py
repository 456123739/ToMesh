#!/usr/bin/env python3
"""Verify constructor parity and a few observable TML 0.1.8 edge cases."""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
MODES = ('source', 'official-jar')
FIXTURES = ('pixel_quad', 'normalized_triangle', 'degenerate')


def dump(fixture, mode):
    process = subprocess.run([sys.executable, str(ROOT / 'run_probe.py'),
                              str(ROOT / 'fixtures' / f'{fixture}.geo.json'), '--mode', mode],
                             check=True, stdout=subprocess.PIPE, text=True)
    data = json.loads(process.stdout)
    data.pop('meshClassLocation')
    return data


def main():
    all_results = {}
    for fixture in FIXTURES:
        by_mode = {mode: dump(fixture, mode) for mode in MODES}
        assert by_mode['source'] == by_mode['official-jar'], fixture
        all_results[fixture] = by_mode['source']['bones'][0]['vertices']
        print(f'PASS {fixture}: original source and official JAR arrays match')
    expected_quad = [[0, 0, 0, 0, 1, 0, 0, 1], [1, 0, 0, 1, 1, 0, 0, 1],
                     [1, -1, 0, 1, 0, 0, 0, 1], [0, -1, 0, 0, 0, 0, 0, 1]]
    assert all_results['pixel_quad'] == expected_quad
    assert all_results['normalized_triangle'] == expected_quad[:3] + expected_quad[2:3]
    assert all(row[5:] == [0, 0, 0] for row in all_results['degenerate'])
    print('PASS expected pivot/XYZ/UV/flat normals, ignored normal indices and bone rotation, triangle 0,1,2,2, degenerate zero normals')


if __name__ == '__main__':
    main()
