# ToMesh

<p align="center"><img src="tomesh/assets/logo-header.png" alt="ToMesh" width="360"></p>

把 TaCZ 普通枪包（Bedrock cube 几何）转换为 **TML（TaCZ Mesh Loader）** 可直接加载的 `poly_mesh` 格式。工具只改模型几何和枪械 display 的路由字段；动画、贴图、index/data、骨骼名字、pivot、父子关系全部保持原样。

当前版本：`0.5.5`。详细决策与证据见 [CONVERSION-REPORT.md](CONVERSION-REPORT.md)。目标格式同时对照：

| 运行组合 | TML | TaCZ | 用途 |
|---|---|---|---|
| 组合 A | **0.1.8**（commit `a3faaaf45ed956351278a5b6f86b4140f48439ea`，官方 Forge 1.20.1 JAR SHA256 `fcded6b5…a9eb`） | 1.1.x（0.1.8 的 `mods.toml` 声明 `[1.1.0,)`） | 格式契约基准、官方 JAR 探针 |
| 组合 B | **0.2.1-hotfix**（commit `507adf5`） | **1.2.0** | 实际游玩推荐组合 |

> 重要：0.1.8 的几何解析在 0.2.1 中仍然相同，但 **0.1.8 的 mod 本体不能宣称兼容 TaCZ 1.2.0**。0.2.0 的更新说明才加入 TaCZ 1.2.0 支持。游戏内测试请使用组合 B；0.1.8 只用于格式/官方 JAR 对照。

## 快速开始

工具放在 `tacz` 目录即可运行，不需要安装依赖：

### 桌面版（推荐给最终用户）

1. 把 `ToMesh.exe`（Windows）放到 `.minecraft/tacz/`，与枪包 ZIP 同级。
2. 双击 `ToMesh.exe`，程序自动扫描同目录全部枪包，并显示「已发现 N 个枪包」。
   - 处理前会读取全部枪包的 ID/namespace，统计枪数和跨包资源引用；有依赖时会显示类似「1 个跨包引用」。
   - ZIP 和文件夹形式的枪包都支持，文件夹结构必须与 ZIP 根目录一致（含 `gunpack.meta.json`）。
   - 转换时其他枪包会被当作只读资源提供者：贴图、动画、模型引用可以跨包解析；不会把 donor 包资源复制进成品。
3. 点击 **一键转换全部枪包**。程序按顺序转换、验证并安装全部枪包，不需要逐个选择，也不需要先审计。
4. 只有想处理单个枪包时，才点右上角「只处理单个枪包…」；只有想转换部分枪械时，才点「只转换部分枪械…」。
5. 转换并验证成功后，成品自动安装为 `tacz/<枪包名>-mesh.zip`，原枪包移到 `tacz/ToMesh-originals/`。失败的枪包会保留原包并在批量报告中列出，不影响其他枪包安装。
6. 勾选「完成后把原枪包放入回收站」后，本次全部原枪包以及 `ToMesh-originals` 中已有的旧原枪包都会移入系统回收站；回收站不可用时自动改为归档。

Windows 可执行文件由 GitHub Actions 的 Windows runner 用 PyInstaller 构建，内置 Python 运行时，不需要用户安装 Python。Linux 可执行文件可用同一脚本构建。源码运行仍支持命令行：

> 性能版默认不生成视觉 A/B；使用快速审计、最多 4 个有界 CPU worker、staging JSON、流式 ZIP 和 standard 回读验证，GUI 显示阶段进度条并写入 `gui.log`。GPU 不作为依赖，因为 JSON/几何/ZIP 主要是 CPU 与 I/O 工作。详细策略、实测 EOS 数据和目标机器基准脚本见 [`PERFORMANCE-OPTIMIZATION-REPORT.md`](PERFORMANCE-OPTIMIZATION-REPORT.md)。

```bash
# 1) 只审计，不写任何转换产物
python3 ToMesh.py audit /path/to/YourPack.zip --gun db_long

# 2) 先做最小转换：只转一个安全骨骼，保留其它 cube
python3 ToMesh.py convert /path/to/YourPack.zip --gun db_long \
    --strategy minimal --out dist/db_long_minimal.zip

# 3) 最小转换确认能加载后，再转全部安全骨骼
python3 ToMesh.py convert /path/to/YourPack.zip --gun db_long \
    --strategy safe --out dist/db_long_safe.zip

# 4) 可选：离线视觉 A/B（需要 numpy + Pillow，工具本身不需要）
python3 ToMesh.py convert /path/to/YourPack.zip --gun db_long \
    --strategy safe --out dist/db_long_safe.zip --visual
```

`--visual` 只是可选的离线渲染，不参与转换。若用系统 Python 没有 numpy/Pillow，可安装到虚拟环境后用它运行 `ToMesh.py`。

也可以直接使用单文件 zipapp，不依赖当前目录里的 `tomesh/`：

```bash
python3 ToMesh.pyz convert /path/to/YourPack.zip --gun db_long --strategy safe
```

### 常用参数

| 参数 | 说明 |
|---|---|
| `--gun <id>` | 选择枪；可用 index id（`db_long`）、display id（`tacz:db_long_display`）或模型 stem。可重复。 |
| `--strategy minimal` | 自动选择 cube 最多的一个安全骨骼转换，其它保持 cube。 |
| `--strategy safe`（默认） | 转换所有非手部、非功能语义骨骼。 |
| `--strategy all` | 转换所有非手部骨骼，包括 `bullet/muzzle/ocular/...` 等功能骨骼。 |
| `--bone <name>` | 只转换指定骨骼（可重复），用于逐骨骼灰度。 |
| `--skip-bone <name>` | 明确保留某个骨骼为 cube。 |
| `--convert-special` | 在 `safe` 下也转换功能语义骨骼；**手部永远不会被转换**。 |
| `--no-reverse-winding` | 保留 TaCZ 原始绕序；TML VBO 的平面法线会朝内。默认反向绕序，使 VBO 法线朝外。 |
| `--dry-run` | 只出报告，不写包。 |
| `--no-verify` | 显式跳过转换后离线验证，仅兼容旧脚本/性能测试；默认不要使用。 |
| `--install` | 验证通过后安装到枪包所在 tacz 目录，并把原包归档到 `ToMesh-originals/`。 |
| `--install-dir <dir>` | 指定 tacz 安装目录（默认源枪包父目录）。 |
| `--trash-original` | 安装后把原枪包及旧归档放入系统回收站；必须通过验证，不能与 `--no-verify` 同用。 |
| `--visual` | 额外生成辅助 A/B 三联图；默认关闭，不参与通过/失败判定。 |
| `--workers 4` | 最多使用 4 个有界 CPU worker；worker 启动失败自动串行回退。 |
| `--verify-mode standard/strict` | standard 做实际 ZIP 回读结构验证；strict 追加完整 bake 与未修改文件哈希。 |
| `--full-audit` | 完整动画/骨骼审计，较慢；常规批处理不需要。 |
| `--report-dir` / `--verify-dir` / `--visual-dir` | 报告和图片目录。 |

## 硬约束如何落实

1. **只输出 TML 真正读取的 poly_mesh**
   - 每个骨骼下写一个 `poly_mesh` **对象**：`normalized_uvs`、`positions`、`normals`、`uvs`、`polys`。
   - `polys` 的 corner 是 `[positionIndex, normalIndex, uvIndex]`，全部 0-based、独立索引。
   - 不把 mesh 写进 `models/*.json`，也不依赖 TaCZ 原生加载器。

2. **每个骨骼单一网格**
   - 同一骨骼的所有 cube 合并成一个 `poly_mesh`；已有 `poly_mesh` 也合并进去，绝不写数组。
   - 不跨骨骼合并。理由见“策略决策”。

3. **只输出三角形/四边形**
   - cube 的每个面输出四边形；已有 n-gon 在输出前按平面 ear-clipping 三角化。
   - 输出端再次强制检查 `len(poly) ∈ {3,4}`；三角形在 TML 中会按 `0,1,2,2` 扩展为 QUADS。

4. **手部保持 cube**
   - 手部节点及其子树（`righthand_pos`、`lefthand_pos`、`rightHand`、`leftHand`、`thirdperson_hand` 等）保留原 cube，不生成 `poly_mesh`。
   - 使用词边界匹配，`handguard`、`armature` 不会被误判为手。
   - 若手部原本已有 `poly_mesh`，工具直接报错，不会写出手部 mesh。

5. **枪械 display 写 `model_type: "mesh"`**
   - 只对 `display/guns/*.json` 写；配件 display 不动。
   - 0.2.1 虽可自动探测，仍写入该字段以兼容 0.1.8。

## 转换策略与判断依据

### 全量转换还是选择性转换

默认 **safe：转换所有非手部、非功能语义骨骼**，而不是“只转 cube 多的骨骼”。依据：

- cube 和 mesh 的顶点量在几何层面相同：每个 cube 仍是 6 个四边形、24 个顶点；转换不会让顶点膨胀。真正变化的是 draw 路径（每骨骼一个 VBO/一个 mesh 对象），不是面数。
- 少转骨骼只减少 mesh 对象数，却让更多 cube 继续走 TaCZ 的逐 cube 提交；对 VBO 缓存收益有限。
- 因此“选择性”主要用于**风险控制**，不是省顶点：
  - 手部/功能骨骼必须保留 cube；
  - 共面/穿插严重的骨骼可先用 `--bone` 逐个转，观察 z-fighting；
  - 2/70 个默认包模型因负尺寸暂不支持，会被判 `BLOCKED`。

### 是否合并驱动相同变换的骨骼

**默认不合并。** 即使两个骨骼在所有包内动画中的通道签名相同，也不合并：

- 合并会改变骨骼名字、pivot、父子路径；TaCZ 的动画通道、配件挂点、`ocular/division/additional_magazine` 功能、可见性切换都按名字查找。
- 静态骨骼（包内动画未引用）也不合并；它们可能被内置默认动画、配件或运行时逻辑引用。
- 报告会列出“通道签名相同”的骨骼组，但明确 `建议合并=否`。要减少 mesh 对象，应优先用 `--strategy minimal` 做灰度，而不是改骨骼树。

### 顶点精度

- 每个 native 坐标取 **最短的 1–9 位十进制表示**，保证重新解析为 float32 后逐比特一致；而不是固定写 9 位。
- 因为 TML 会做 `(position - pivot) / 16`，编码时会搜索相邻 float32，选择**实际减完 pivot 后误差最小**的值；UV 的 `1-v` 也做同样处理。
- 实测逐 corner 误差：DB Long `2.1e-8` blocks，AK47 `3.0e-8` blocks，最大 `6e-8` blocks；UV 误差为 0。
- 这比“固定 9 位”更小，且不产生可观测视觉差异。

## 审计报告

`audit` 和 `convert` 都会在写包之前输出 Markdown 报告（同时写 `.json`）。报告包含：

- 包/命名空间、枪 display/model/texture/animation 路径与哈希；
- 骨骼数、cube 数、手部/特殊 cube 数；
- cube-only / mesh-only / mixed / empty 比例；
- 每个骨骼：父级、cube 数、动画通道、是否转换、旋转/逐面 UV/mirror/inflate/分数尺寸标记、是否静态；
- 预计转换的骨骼数、mesh 对象数、顶点数、面数；
- 动画引用但几何中不存在的骨骼（TaCZ 会忽略，作为说明而非阻断）；
- 合并候选组（仅分析，不建议合并）；
- 风险与决策依据；
- 判定：`READY` / `CAUTION` / `BLOCKED`。

判定规则：

- `BLOCKED`：模型无法解析、贴图缺失、转换报错（例如负 cube 尺寸）。不会写包。
- `CAUTION`：存在需要人工确认的结构风险（已有 mixed mesh、缺失文件等）。
- `READY`：可转换。

### 默认 TaCZ 1.2.0 包的审计结果

对 70 把枪跑 `--strategy safe`：

- **68 READY**
- **2 BLOCKED**：`minigun`、`spas_12`，原因是负 cube 尺寸（当前版本明确拒绝，未静默产出错误几何）。

## 开发续接

接手开发或换新会话时，先读 [`DEV-RESUME.md`](DEV-RESUME.md)：当前状态、已验证证据、环境重建、真实测试包获取方式和剩余待办。

## 历史构建归档

旧版本的 Windows/Linux 二进制不在仓库里，也不再占用本地磁盘；需要时从归档 Release 取：

<https://github.com/456123739/ToMesh/releases/tag/archive-local-2026-12>

包含 `ToMesh-v0.4.1/v0.4.2-Windows-x64.zip`、`ToMesh-linux-x64-v0.4.2/v0.5.0/v0.5.1`、`ToMesh-linux-x64-pre-ctk`。
各版本正式发布仍在对应 `vX.Y.Z` Release；当前版本请用最新 Release 的 `ToMesh.exe`。

## 下载加速

Release 的 `ToMesh.exe` 如果 GitHub 直连较慢，可使用第三方 gh-proxy 加速链接。把 GitHub 原链接直接拼在代理地址后面：

```text
https://v4.gh-proxy.org/https://github.com/456123739/ToMesh/releases/download/v0.4.1/ToMesh.exe
```

通用格式（以后版本只替换版本号）：

```text
https://v4.gh-proxy.org/https://github.com/456123739/ToMesh/releases/download/vX.Y.Z/ToMesh.exe
```

也可以使用 `https://gh-proxy.com/` 前缀。加速站是第三方服务，可用性不由 ToMesh 保证；下载后必须用 Release 页面或 `SHA256SUMS.txt` 核对 SHA-256，再运行。

## 验证链

转换后默认执行 standard 离线检查，任一失败返回码 3；standard 会实际回读输出 ZIP，不把临时 staging 文件当成最终结果。完整逐字节/几何取证使用 `--verify-mode strict`：

1. **包结构**：zip CRC、根 `gunpack.meta.json`、`assets/`、display 的 `model_type`/model/texture/animation 字段。
2. **standard 路由与 schema**：最终 ZIP 中的 display/model 路由、骨骼不变量、mesh schema、索引、UV、三角形/四边形、手部/特殊骨骼保护。
3. **strict 逐字节不变**：所有未修改文件（动画 JSON、贴图、index/data、lang、其它枪）与源包 SHA256 比对。
4. **骨骼不变量**：骨骼名字集合、顺序、parent、pivot、rotation、mirror 与源模型一致。
5. **每骨骼单 mesh**：恰好一个 `poly_mesh` 对象、无 cubes、无 n-gon、索引不越界、UV 在 `[0,1]`、无零面积面、无 NaN。
6. **strict 几何等价**：把最终 ZIP 中的输出 `poly_mesh` 按 TML 的 float32 规则 bake，逐 corner 对比 TaCZ cube bake；报告最大位置/UV/法线误差。
7. **独立 Java 探针**（可选但已随仓库提供）：
   - `python3 verification/compare_geo.py OUT.geo.json`：直接编译 **未修改的 TML 0.1.8 `PolyMesh.java`**，并加载 **官方 0.1.8 JAR**；两者数组必须完全一致，再与 Python bake 对比。
   - `python3 verification/check_tacz_cube.py`：编译 **TaCZ 1.2.0 的 `BedrockCubeBox` / `BedrockCubePerFace` / `BedrockPart` 字节码**，与转换器的 cube 面逐顶点对比；覆盖 box UV、逐面 UV（含 TaCZ 的 east/west、up/down 互换）、mirror、inflate、45° cube 旋转/pivot。
8. **视觉 A/B**（`--visual`）：用同一套骨骼/动画变换、同一张纹理、同一相机，分别渲染原 cube 模型和转换后模型，输出 `原版 | 转换后 | 放大差异` 三联图；报告 MAE、差异像素比例、内部差异和轮廓 IoU。该结果仅用于人工辅助检查，不是几何正确性证明，也不模拟 Minecraft 的 GL、光影或透明排序。

### 已实测结果

| 产物 | 转换 | 结构/几何 | Java 探针 | 视觉 A/B（辅助） |
|---|---|---|---|---|
| `dist/ToMeshProbe_mesh.zip` | 2 骨骼 / 96 顶点 / 24 面 | 28/28 通过 | source==official，最大 `2.4e-8` | 全部 `0.00000`，IoU 1.0 |
| `dist/db_long_minimal.zip` | 1 骨骼 / 748 顶点 / 187 面 | 24/24 通过 | source==official，最大 `3.0e-8` | 全部 `0.00000`，IoU 1.0 |
| `dist/db_long_safe.zip` | 9 骨骼 / 4012 顶点 / 1003 面 | 80/80 通过 | source==official，最大 `5.6e-8` | 全部 `0.00000`，IoU 1.0 |
| `dist/ak47_safe.zip` | 33 骨骼 / 8264 顶点 / 2066 面 | 265/265 通过 | source==official，最大 `5.0e-8` | 全部 `0.00000`，IoU 1.0 |

### EOS 复杂模型独立回归

对 EOS 包内 **24 个可读模型、21,851 个 cube** 逐个运行 **TaCZ 1.2.0 编译字节码 oracle**：

- 全部 cube 面与 `BedrockCubeBox`/`BedrockCubePerFace`/`BedrockPart` 逐顶点一致；
- 最大位置误差 `2.1e-6` block，最大 UV 误差 `2.5e-8`，最大法线误差 `8.1e-6`，`bad=0`；
- 其中 `chasing_light`（1704 cubes/44 mesh）、`eos_helenas_nail`（3053 cubes/47 mesh，含负尺寸）、`wa2000`（496 cubes/8 mesh）转换后再对 TML bake 做 **signed normal** 对比：signed-normal bad faces 均为 **0**。

> 这些是离线 CPU/字节码证据，不是 Minecraft 渲染证明。视觉 A/B 是离线软件渲染，不等于 Minecraft 实机。它负责拦截几何、UV、法线、骨骼变换和贴图采样错误；GL 状态、光影、VBO 上传、动画控制器仍必须在游戏内 A/B。

## 游戏内测试（必须做）

推荐组合：**TaCZ 1.2.0 + TML 0.2.1-hotfix**。

> 测试包注意：`db_long_safe.zip`、`ak47_safe.zip` 是从 TaCZ **内置默认包**复制后转换的，命名空间仍是 `tacz`。测试时请把原默认包/原自定义包移出 `tacz` 目录（或改名为 `.zip.bak`），只保留转换后的一个 zip，避免同名 index 冲突。真实使用时请转换你自己的自定义枪包，而不是内置默认包。

1. 备份原枪包并移出 `tacz`；把 `dist/<pack>_mesh.zip` 放入 `.minecraft/tacz/`。
2. 启动游戏，确认枪包被识别；进创造模式取出对应枪。
3. 第一轮只看“能不能看见、贴图是否对”：
   - 第一人称手持、第三人称、地面掉落物、展示框；
   - 枪身/枪托/护木/枪管/握把的贴图方向，尤其是逐面 UV 的左右/上下；
   - 手部是否仍是原版 cuboid，手臂皮肤/第一人称手是否正常。
4. 第二轮看动画：
   - `draw` / `put_away` / `idle` / `shoot` / 换弹 / ADS / 近战；
   - 枪机、拉机柄、弹匣、子弹、抛壳、瞄具、激光、muzzle flash 是否在正确骨骼上运动；
   - 与未转换的原包逐把对比（同一把枪、同一视角、同一动画帧）。
5. 第三轮看性能路径：
   - TML 的 VBO 开关切换；GUI/物品栏/展示框/第三人称；
   - 光影包开关（Oculus/Iris）；透明骨骼（名字含 `translucent`）是否正常；
   - 观察日志是否有 `[MeshyLoader] Loaded poly_mesh` 和 VBO upload 记录。
6. 若只有某些骨骼出错：用 `--bone` 逐骨骼转换，缩小到具体骨骼；若整体不可见：优先查 display `model_type`、模型逻辑 ID、`geo_models/<path>.json` 路径、`poly_mesh` 是否对象。

## 已知限制

- **未在真实 Minecraft 中运行**：本工作区没有可启动的 Minecraft 客户端；离线验证只覆盖格式/结构/CPU bake/软件渲染。
- **负 cube 尺寸**：v0.2.1 已按 TaCZ `BedrockCubeBox` 行为支持，并对每个面自适应选择绕序，使 TML VBO 的法线朝外。EOS 的 14 个负尺寸 cube 已通过独立 TaCZ 字节码 oracle。
- **LOD / 配件**：默认只转枪主体 display；`lod` 模型和配件 display 保持原样。4 个未被 index 引用的 EOS display 会按 TaCZ 行为忽略并在报告里提示。
- **功能骨骼子树**：`safe` 默认保留 `magazine`、`additional_magazine`、`ocular`、`division`、`muzzle_flash` 等整个功能子树为 cube；`--convert-special` / `--strategy all` 才 mesh 化。
- **0 mesh**：转换结果为 0 个 `poly_mesh` 时直接 `BLOCKED`，不会写 `model_type:"mesh"` 骗过验证。
- **已有 `poly_mesh`**：会合并并做结构检查；几何等价对比会标记为“仅结构检查”，因为缺少独立的 TaCZ cube 参考。
- **逐面 UV 的 TaCZ 怪癖**：TaCZ 1.1.6/1.2.0 的 `FaceUVsItem.getFace` 对 `east/west`、`up/down` 实际互换读取。转换器**刻意复现**该行为，否则游戏内贴图会错位。这一点已用 TaCZ 字节码探针验证。
- **VBO / Consumer 法线不一致**：TML 0.1.8 的 VBO 使用 `bakedN`，Consumer 路径又对法线取负；两条路径本身符号相反。默认反向绕序让 **VBO 法线朝外**；如果某些光影/GUI 路径依赖 Consumer 法线，可用 `--no-reverse-winding` 翻转，但 VBO 法线会朝内。
- **共面/穿插**：转换后位置与 cube 有 ~1e-8 blocks 的 float32 差异；共面深度平局可能让离线 MAE 出现局部差异；本工具不再用深度偏置掩盖它。游戏内仍可能出现极细 z-fighting，需按实机 A/B。
- **display JSON 注释**：修改过的 display 会用标准 JSON 重写，原 JSONC 注释不保留；字段值不变。
- **`normal_type` / 多材质**：0.1.8 不读取 `meshy:materials`；本工具保持单默认纹理。0.2.x 的多材质扩展不在本版本范围。

## 目录

```
tacz/
  ToMesh.py                 # 命令行入口
  ToMeshDesktop.py          # 桌面入口（PyInstaller 使用）
  tomesh/gui.py             # 原生 Tk 界面
  tomesh/service.py         # GUI/CLI 共享的服务层
  tomesh/anim.py            # 动画 keyframe/pre-post 采样
  tomesh/                   # 转换器、审计、验证、视觉渲染
  packaging/                # PyInstaller 构建、冒烟 fixture、Windows smoke
  .github/workflows/desktop.yml
  tests/
    make_probe_pack.py      # 生成最小合法测试枪包
    test_tomesh.py          # 单元测试
  verification/
    run_probe.py            # 原始 0.1.8 PolyMesh / 官方 JAR 探针
    compare_geo.py          # 探针 vs Python bake
    check_tacz_cube.py      # TaCZ 字节码 cube 面 vs 转换器
    check_probe.py          # 探针 fixture 自检
    fixtures/               # 探针输入
  reference/                # 本地只读参考，.gitignore 排除，不入库
    TML-0.1.8-a3faaaf45ed9/ # 只读源码快照
    TML-0.2.1-hotfix-507adf5/
    tacz-mesh-loader-forge-1.20.1-0.1.8.jar
    TML-0.1.8-contract-audit.md
  build/                    # 中间产物、报告、视觉图
  dist/                     # 本地交付：ToMesh.pyz、测试包、报告；桌面 exe 在 CI artifact
  CONVERSION-REPORT.md      # 本次转换/验证/决策汇总
```

## 源与许可

- 本仓库**不包含** TaCZ/TML 的源码、二进制或第三方枪包；`reference/` 是本地只读参考，已在 `.gitignore` 中排除。
- 官方 0.1.8 JAR 来源：CurseForge file 9014965 / Modrinth version `PGQI9VTN`；SHA256 已固定，探针会校验，拒绝未固定文件。
- TaCZ 参考字节码来自 TaCZ 1.2.0 Forge 1.20.1；只用于离线探针，不修改 TaCZ。
- ToMesh 自有代码采用 MIT；`tests/make_probe_pack.py` 生成的合成探针包采用 CC0。详见 `LICENSE`、`NOTICE.md`。
