#!/usr/bin/env python3
"""Compile unchanged TML 0.1.8 PolyMesh plus fail-fast unused symbols, then dump arrays."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT.parent / 'reference'
SOURCE = REFERENCE / 'TML-0.1.8-a3faaaf45ed9/src/main/java/com/example/taczmeshloader/core/PolyMesh.java'
OFFICIAL_JAR = REFERENCE / 'tacz-mesh-loader-forge-1.20.1-0.1.8.jar'
SOURCE_SHA256 = 'd38e5b86e87e580bfa0eae208ced2d009af386136f7d3731543f15a746852c92'
OFFICIAL_SHA256 = 'fcded6b5a1d688e910218f0d81a266fcb4bd937ff0a359075653765c4f98a9eb'
JDK_DEFAULT = ROOT.parents[1] / 'tools/jdk-17.0.20.1+1'
CACHE_DEFAULT = Path('/home/admin/.gradle/caches')


def pinned(path, digest):
    found = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != digest:
        raise SystemExit(f'Refusing unpinned reference: {path}: sha256={found}')


def dependency(root, name, version):
    matches = sorted(root.glob(f'modules-2/files-2.1/**/{name}/{version}/**/{name}-{version}.jar'))
    if not matches:
        raise SystemExit(f'Missing local dependency {name}:{version} in {root}; no download attempted')
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--mode', choices=['source', 'official-jar'], default='source')
    parser.add_argument('--output', type=Path, help='Create JSON here, never overwrite an existing file; default stdout')
    parser.add_argument('--jdk', type=Path, default=Path(os.environ.get('TML_PROBE_JDK', str(JDK_DEFAULT))))
    parser.add_argument('--cache', type=Path, default=CACHE_DEFAULT)
    args = parser.parse_args()
    pinned(SOURCE, SOURCE_SHA256)
    if args.mode == 'official-jar':
        pinned(OFFICIAL_JAR, OFFICIAL_SHA256)
    libraries = [dependency(args.cache, 'gson', '2.10'), dependency(args.cache, 'joml', '1.10.5'),
                 dependency(args.cache, 'log4j-api', '2.19.0'), dependency(args.cache, 'log4j-core', '2.19.0')]
    classes = ROOT / 'build' / args.mode / 'classes'
    classes.mkdir(parents=True, exist_ok=True)
    assert classes.resolve().is_relative_to(ROOT)
    classpath = [str(path) for path in libraries]
    sources = sorted(ROOT.glob('stubs/**/*.java')) + sorted(ROOT.glob('java/*.java'))
    if args.mode == 'source':
        sources.append(SOURCE)
    else:
        classpath.insert(0, str(OFFICIAL_JAR))
    compile_command = [str(args.jdk / 'bin/javac'), '--release', '17', '-encoding', 'UTF-8',
                       '-cp', os.pathsep.join(classpath), '-d', str(classes)] + [str(p) for p in sources]
    print(f'Compiling {args.mode}: unchanged constructor; all build output in {classes}', file=sys.stderr)
    subprocess.run(compile_command, check=True)
    run_command = [str(args.jdk / 'bin/java'), '-Dlog4j2.disable.jmx=true',
                   '-cp', os.pathsep.join([str(classes)] + classpath), 'MeshBakeProbe', str(args.input.resolve())]
    if args.output:
        output = args.output.resolve()
        if not output.is_relative_to(ROOT):
            raise SystemExit('Probe output must stay within verification/')
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open('x', encoding='utf-8') as handle:
            subprocess.run(run_command, check=True, stdout=handle)
    else:
        subprocess.run(run_command, check=True)


if __name__ == '__main__':
    main()
