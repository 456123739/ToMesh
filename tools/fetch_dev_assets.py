#!/usr/bin/env python3
"""Re-create the read-only third-party references used by ToMesh checks.

The public ToMesh repository never redistributes TaCZ/TML sources or third-party
gun packs. This script re-fetches them at pinned commits/versions and verifies
SHA-256 so a fresh checkout can reproduce the verification evidence.

Usage:
  python3 tools/fetch_dev_assets.py tml
  python3 tools/fetch_dev_assets.py tacz
  python3 tools/fetch_dev_assets.py emx
  python3 tools/fetch_dev_assets.py all
"""
from __future__ import annotations
import argparse
import hashlib
import os
import time
import shutil
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / 'reference'
PACKS = ROOT / 'test-packs'

TML = {
    '0.1.8': ('a3faaaf45ed956351278a5b6f86b4140f48439ea', 'd38e5b86e87e580bfa0eae208ced2d009af386136f7d3731543f15a746852c92', 'a3faaaf45ed9'),
    '0.2.1-hotfix': ('507adf533f933f968817eccc984750f9b4466871', None, '507adf5'),
}
TML_FORGE_018 = ('https://cdn.modrinth.com/data/SnuAzTh0/versions/PGQI9VTN/tacz-mesh-loader-forge-1.20.1-0.1.8.jar',
                 'fcded6b5a1d688e910218f0d81a266fcb4bd937ff0a359075653765c4f98a9eb')
TACZ_JAR = ('https://cdn.modrinth.com/data/SzzJttH8/versions/QGCbNkTy/tacz-forge-1.20.1-1.2.0.jar',
            '1c2f2915f76908d396a0da577665c977564c279ccb89d459a00a29225aa45a92')
EMX_ZIP = ('https://mediafilez.forgecdn.net/files/6519/193/%5BTacz1.1.5%2B%5DEMX-Arms%20GunsPack%20ver1.1.5.zip.zip',
           '1f75d0ba2c22ff9c74b7a477d2fc15ab42a1a8f4fe5733a34fa7ce52fe82d444')


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _download(url: str, dest: Path, digest: str, attempts: int = 4):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and _sha256(dest) == digest:
        print(f'OK   {dest} (cached)')
        return
    last = None
    for attempt in range(1, attempts + 1):
        print(f'GET  {url} (attempt {attempt})')
        tmp_path = None
        try:
            with urllib.request.urlopen(url, timeout=180) as r, tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
                shutil.copyfileobj(r, tmp)
                tmp_path = Path(tmp.name)
            got = _sha256(tmp_path)
            if got != digest:
                raise SystemExit(f'hash mismatch for {url}: expected {digest}, got {got}')
            tmp_path.replace(dest)
            print(f'OK   {dest}')
            return
        except (OSError, http_incomplete()) as exc:  # type: ignore[misc]
            last = exc
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink()
            time.sleep(2 * attempt)
    raise SystemExit(f'download failed after {attempts} attempts: {url}: {last}')


def http_incomplete():
    import http.client
    return http.client.IncompleteRead


def _get(url: str, digest: str, dest: Path):
    _download(url, dest, digest)


def fetch_tml():
    for version, (commit, js_sha, label) in TML.items():
        dest = REF / f'TML-{version}-{label}'
        if dest.is_dir():
            print(f'OK   {dest} (exists)')
        else:
            url = f'https://codeload.github.com/VellEagle/TacZMeshLoader/tar.gz/{commit}'
            print(f'GET  {url}')
            REF.mkdir(parents=True, exist_ok=True)
            tgz = None
            for attempt in range(1, 5):
                with tempfile.NamedTemporaryFile(suffix='.tar.gz', delete=False) as tmp:
                    tgz = Path(tmp.name)
                try:
                    with urllib.request.urlopen(url, timeout=180) as r, tgz.open('wb') as out:
                        shutil.copyfileobj(r, out)
                    break
                except Exception as exc:
                    print(f'  attempt {attempt} failed: {exc}')
                    tgz.unlink(missing_ok=True)
                    time.sleep(2 * attempt)
                    tgz = None
            if tgz is None or not tgz.is_file():
                raise SystemExit(f'download failed: {url}')
            unpacked = None
            try:
                with tarfile.open(tgz) as tf:
                    names = {m.name.split('/', 1)[0] for m in tf.getmembers() if m.name}
                    if len(names) != 1:
                        raise SystemExit(f'unexpected tarball layout: {sorted(names)[:3]}')
                    top = names.pop()
                    unpacked = REF / top
                    if unpacked.exists():
                        shutil.rmtree(unpacked)
                    tf.extractall(REF)
                if unpacked is None or not unpacked.is_dir():
                    raise SystemExit('tarball did not contain the expected directory')
                unpacked.rename(dest)
            finally:
                tgz.unlink()
                if unpacked is not None and unpacked.exists():
                    shutil.rmtree(unpacked, ignore_errors=True)
            print(f'OK   {dest}')
        java = dest / 'src/main/java/com/example/taczmeshloader/core/PolyMesh.java'
        if not java.is_file():
            raise SystemExit(f'missing {java}; commit {commit} may be incomplete')
        if js_sha and _sha256(java) != js_sha:
            raise SystemExit(f'PolyMesh.java hash mismatch in {dest}')
    _get(*TML_FORGE_018, REF / 'tacz-mesh-loader-forge-1.20.1-0.1.8.jar')


def fetch_tacz():
    jar = PACKS / 'tacz-forge-1.20.1-1.2.0.jar'
    # Prefer an existing local copy when it matches the pinned hash; the
    # Modrinth CDN can be slow from some networks.
    local = os.environ.get('TOMESH_TACZ_JAR')
    if local and Path(local).is_file() and _sha256(Path(local)) == TACZ_JAR[1]:
        jar.parent.mkdir(parents=True, exist_ok=True)
        if not jar.is_file():
            shutil.copyfile(local, jar)
    _get(*TACZ_JAR, jar)
    dest = PACKS / 'tacz_default_gun'
    if (dest / 'gunpack.meta.json').is_file():
        print(f'OK   {dest} (exists)')
        return
    marker = 'assets/tacz/custom/tacz_default_gun/'
    with zipfile.ZipFile(jar) as zf:
        members = [n for n in zf.namelist() if n.startswith(marker)]
        if not members:
            raise SystemExit(f'jar has no {marker}')
        for name in members:
            rel = name[len(marker):]
            if not rel or name.endswith('/'):
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, target.open('wb') as out:
                shutil.copyfileobj(src, out)
    print(f'OK   {dest}')


def fetch_emx():
    _get(*EMX_ZIP, PACKS / 'EMX-Arms-1.1.5.zip')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('what', choices=['tml', 'tacz', 'emx', 'all'])
    args = ap.parse_args()
    if args.what in ('tml', 'all'):
        fetch_tml()
    if args.what in ('tacz', 'all'):
        fetch_tacz()
    if args.what in ('emx', 'all'):
        fetch_emx()


if __name__ == '__main__':
    main()
