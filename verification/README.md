# TML 0.1.8 CPU bake probe

This optional verification harness directly exercises the TML `PolyMesh` constructor. It is independent of the converter and has no Minecraft, Forge or OpenGL runtime. It does not implement cube conversion.

Two modes use the same harness and fixture loader:

- `source` compiles the **unchanged** original `PolyMesh.java` from commit `a3faaaf45ed956351278a5b6f86b4140f48439ea` (`Update 0.1.8`). Its SHA-256 is pinned to `d38e5b86e87e580bfa0eae208ced2d009af386136f7d3731543f15a746852c92`.
- `official-jar` loads the original `PolyMesh.class` from the published Forge 1.20.1 0.1.8 JAR. Its SHA-256 is pinned to `fcded6b5a1d688e910218f0d81a266fcb4bd937ff0a359075653765c4f98a9eb`. The CurseForge file ID is `9014965`; Modrinth version ID is `PGQI9VTN`. SHA-1 and SHA-512 from the Modrinth release were independently checked against this JAR.

The real local dependencies are Gson 2.10, JOML 1.10.5 and Log4j API/Core 2.19.0. They are read from `/home/admin/.gradle/caches`; the probe never changes that cache and never downloads dependencies. Missing Minecraft symbols have narrow stubs. Their rendering methods throw `UnsupportedOperationException` so accidental render or GL use fails. The executed constructor contains the actual Gson parsing, Java float arithmetic, triangle expansion, flat normals and UV conversion.

Run from any directory:

```sh
python3 verification/run_probe.py INPUT.geo.json
python3 verification/run_probe.py INPUT.geo.json --mode official-jar
python3 verification/run_probe.py INPUT.geo.json \
  --output verification/results/NEW.json
```

Output files must be new files under `verification/`; existing files are not overwritten. Compilation output stays in `verification/build/<mode>/classes`. The original checkout and reference sources are not modified. `--jdk` overrides the local Java 17 installation; `--cache` overrides the local Gradle dependency cache. No full Forge build is used.

The JSON result contains one entry for each named bone with a `poly_mesh` object in the **first** `minecraft:geometry` entry, matching TML's raw JSON selection. Each row in `vertices` is:

```text
[x, y, z, u, v, nx, ny, nz]
```

Positions are baked bone-local block units, before bone rotation, parent transforms, animation and outer render matrices. Normals are the stored `bakedN*` values used by the VBO upload. The original `compileConsumer` negates all three normal components before applying `pose.normal()`. The loader keeps empty meshes in the dump with `registeredByPolyMeshModel=false`; the original model registration discards them.

Run the repeatable fixture checks with `python3 verification/check_probe.py`.

The input selection and per-bone extraction in `MeshBakeProbe` reproduce `PolyMeshModel.parsePolyMeshes` but **do not** load the full game bone graph or invoke `PolyMeshModel`. This is a constructor verification, not a complete gunpack loader. A successful run proves constructor acceptance and the resulting CPU arrays. It does not validate display routing, TaCZ POJO acceptance, bone graph structure, functional hand renderers, animation, shaders, VBO upload, OpenGL, transparent culling or actual game appearance.

Checked fixtures and persisted results:

- `pixel_quad.geo.json`: nonzero pivot, bone rotation, pixel UVs, deliberately incorrect supplied normal and out-of-range normal index. The expected baked square is `(0,0,0),(1,0,0),(1,-1,0),(0,-1,0)`; UVs are `(0,1),(1,1),(1,0),(0,0)`; stored normal is `(0,0,1)`. Bone rotation is intentionally not baked by this constructor.
- `normalized_triangle.geo.json`: normalized UVs and no normals array. It emits exactly four vertices, with the final corner duplicated: `0,1,2,2`.
- `degenerate.geo.json`: first three positions are collinear. It produces a zero normal, without rejecting the face.

All three fixtures gave identical arrays from the unchanged source and the official published JAR. `results/` retains both modes' output, including the class origin used. Fixtures are authored diagnostic inputs, not official model examples.

## ToMesh cross-checks added on top of the probe

- `python3 compare_geo.py OUT.geo.json` — runs both probe modes on a converted
  geometry, asserts the original-source and official-JAR arrays are identical,
  then compares every `[x,y,z,u,v,nx,ny,nz]` with ToMesh's independent Python
  float32 baker. This is the check used for `db_long_*` and `ak47_safe`.
- `python3 check_tacz_cube.py` — compiles the actual TaCZ 1.2.0
  `BedrockCubeBox`, `BedrockCubePerFace` and `BedrockPart` bytecode against
  narrow MC stubs, then compares their polygon arrays with the converter's
  cube baker. It covers box UV, per-face UV (including TaCZ's east/west and
  up/down swap), mirror, inflate and a 45-degree cube rotation/pivot.

Neither check launches Minecraft. A pass means the CPU geometry arrays agree;
display routing, the full bone graph, animation, OpenGL and actual appearance
still require the in-game checklist in `../README.md`.

Reference sources and the pinned 0.1.8 JAR are third-party and not committed; re-create them with `python3 tools/fetch_dev_assets.py tml` (pinned commit and hashes).
