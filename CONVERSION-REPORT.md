# ToMesh v0.2.1 复审与验证报告

日期：2026-11-29  
目标：TaCZ 枪包 cube 几何 → TML `poly_mesh`  
输入回归：TaCZ 1.2.0 默认包 + EOS_Dawn Goddess Lab ver1.1.1-hotfix1

> 本报告记录本地验证环境。`reference/`、`build/`、TaCZ 默认包/EOS 的转换产物属于本地只读参考或第三方资产衍生品，已从公开仓库排除。仓库只发布 ToMesh 自有代码、合成探针和打包产物。

## 1. 结论

v0.2.1 修复了 v0.1.0 中会导致“模型错乱/不可见”的多个真实缺陷，并用独立 TaCZ 字节码 oracle 重新验证了复杂 EOS 模型。

- TaCZ 1.2.0 默认包：**70 READY / 0 BLOCKED**（v0.1.0 曾把 2 个负尺寸模型误判为 BLOCKED）。
- EOS：**24 READY / 1 BLOCKED**；唯一 BLOCKED 是 `eos_chaos` 引用了包内不存在的 `setsentinel` 模型，按依赖缺失隔离，不影响其余枪。
- EOS 24 个可读模型、21,851 个 cube 的 cube 面全部与 TaCZ 编译字节码一致：最大位置误差 `2.1e-6` block、UV `2.5e-8`、法线 `8.1e-6`、`bad=0`。
- `chasing_light` 44 mesh / 3639 faces、`eos_helenas_nail` 47 mesh / 4449 faces（含负尺寸）、`wa2000` 8 mesh / 2304 faces 的转换输出，对 TML bake 的 **signed normal bad faces = 0**。
- 原生桌面程序：Linux 单文件可执行（PyInstaller，42 MB）已在真实 Tk 窗口中通过 smoke、截图、源包不变、1 supported + 1 blocked 部分转换；运行时 `PATH=/usr/bin:/bin`，不依赖 Python。Windows `.exe` 由 GitHub Actions `windows-latest` 用同一脚本构建并做同样的真实窗口 smoke。

## 2. v0.1.0 的实际缺陷与修复

| 严重度 | v0.1.0 缺陷 | v0.2.1 修复 | 回归证据 |
|---|---|---|---|
| P0 | `gun_and_hand` / `gun_and_righthand` 被当成手部，整棵枪身子树被保护，EOS 6 把枪 0 mesh，却仍写 `model_type:"mesh"` 且验证通过 | 只保护精确 hand marker（`lefthand_pos`/`righthand_pos`/`thirdperson_hand`，以及确实有 cube 的 `lefthand`/`righthand`）；复合父节点不传播 | `chasing_light` 0 → 44 mesh / 14556 verts；`clover_cross` 0 → 36；markers 仍是 cube |
| P0 | 0 mesh 仍写 mesh 路由，verify PASS | audit 将 0 mesh 判 BLOCKED；CLI 拒绝写；verify 断言 `converted>0`、至少 1 个 mesh、每预期骨骼一个 mesh | `chasing_light` 44 mesh / 328 项 PASS；合成 0-mesh 负例被拒绝 |
| P0 | 负尺寸 cube 被拒绝 | 移除 guard；按每个面的 `cross · declared_normal` 自适应决定是否反向绕序 | EOS 14 个负尺寸 cube 与 TaCZ oracle 全匹配；Helena signed-normal bad=0（v0.1.0 有 6 个面 -1） |
| P0 | `uv_rotation` 被过度拒绝 | TaCZ `FaceItem` 不读取该字段；转换器按 Gson 行为忽略并报告 | EOS 541 面 / 9 枪不再 BLOCKED |
| P0 | 一把缺失外部模型的枪让整包 audit 中止 | `_audit` 逐枪 try/except，写完整 BLOCKED 记录继续 | EOS 24 READY + `eos_chaos` BLOCKED，报告完整生成 |
| P1 | verify 用 `abs(dot)`，法线反向也 PASS | signed normal；`min_normal_signed_dot > 0.999` | TML vs TaCZ oracle signed bad=0 |
| P1 | mixed existing mesh 直接 `ok=True skipped` | 先逐面比较原 `poly_mesh`，再比较 cube；n-gon 参考按同一 ear-clipping 三角化 | 合成 mixed/n-gon 测试通过 |
| P1 | 视觉模拟把动画平移放在旋转后；手部 marker 用枪贴图绘制；`abs` 光照；stable depth bias 抹平差异 | 平移并入骨骼 T；忽略 hand marker；signed headlight；删除 stable 通过判定；视觉只作 advisory | WA2000/Chasing 预览不再出现手部贴图块和错位；A/B 指标原样报告 |
| P1 | 动画采样忽略 `pre`/`post`/`lerp_mode` | 新增 `tomesh/anim.py`，按 TaCZ `writeBedrock*` 语义处理块单位、度数、`pre`/`post`、linear/Catmull-Rom | EOS `pre` 1832 / `post` 16204 / catmullrom 15148 不再静默丢失 |
| P1 | 合并分析只比较通道类型集合 | `audit._signature` 序列化完整 keyframe payload | 不同关键帧的骨骼不再被误报为同组 |
| P2 | 资源 id 可 `..` 逃逸；zip 无预算；`write_pack` 可写回源内 | 校验 namespace/path、拒绝绝对/`..`、zip 4 GiB/单文件/压缩比预算、拒绝输出在源包内 | 路径/zip 单元测试 |
| P2 | 4 个未被 index 引用的 EOS display 未说明 | 扫描并警告“按 TaCZ 行为忽略”，不误转 | EOS 扫描警告 |

## 3. 独立验证链

1. **TaCZ 1.2.0 编译字节码 cube oracle**  
   `build/eos-review/oracle/full_geo_check.py <gun>`：直接实例化 TaCZ 的 `BedrockCubeBox` / `BedrockCubePerFace` / `BedrockPart`，比较每个 cube 的 6 个面、UV、native 法线。  
   EOS 24 个模型全部 `bad=0`。
2. **三轴负尺寸最小 fixture**  
   `python3 verification/check_negative_cube.py` 生成/转换单个 `size:[-2,-3,-4]` cube，强制检查 6 个四边形、24 个合法 corner、signed XYZ、TaCZ UV、面位置与法线方向；该检查明确证明负尺寸不被拒绝、不取绝对值、不跳过。
3. **TML 0.1.8 构造器探针**  
   `verification/compare_geo.py`：未修改的 `PolyMesh.java` 与官方 0.1.8 JAR 数组必须完全一致，再与 Python bake 比较。  
   `verification/check_tacz_cube.py`：box/mirror/per-face UV/45° 旋转与 TaCZ 字节码一致。
4. **转换输出 signed-normal oracle**  
   `build/eos-review/oracle/compare_output.py <gun>`：把转换后的 TML bake 与 TaCZ oracle 逐面比较，`signed_normal_bad_faces` 必须为 0。  
   WA2000 / Chasing Light / Helena 均为 0。
5. **结构/几何/字节不变**  
   转换命令内置：zip CRC、`model_type`、模型/贴图/动画字段、未修改文件 SHA256、骨骼名字/pivot/parent、单个 `poly_mesh`、三角/四边、索引/UV、手部/功能骨骼、0 mesh、signed normal。
6. **桌面真实窗口 smoke**  
   `--smoke-test` 启动真实 Tk mainloop，扫描合成 ZIP（1 supported + 1 blocked），审计、选择支持枪、转换、截图，并校验源包未变。  
   Linux 原生 exe 已通过；Windows exe 由 CI 运行同一 smoke。

## 4. 仍然存在的限制

- **没有真实 Minecraft 启动**：以上是 CPU/字节码/软件渲染证据，不是游戏内 GL/VBO/光影/动画控制器证明。必须做游戏内 A/B。
- **Windows exe 尚未本地验证**：Linux 原生 exe 已实测；Windows 由 GitHub Actions 构建并 smoke，需以该 workflow 的 artifact 为准。
- **视觉 A/B 只是辅助**：软件渲染与 Minecraft 不同；它用于发现几何/UV/法线/动画采样的大错，不能证明实机画面。
- **外部命名空间依赖**：如 EOS `eos_chaos` 的 `setsentinel` 模型缺失，工具会隔离并报告，不能凭空转换。
- **LOD、配件 display** 默认不转；功能子树默认保留 cube。
- **未索引 display** 按 TaCZ 行为忽略并警告。
- 公开仓库不包含 TaCZ/TML 参考源码、JAR、默认包/EOS 转换产物。

## 5. 复现命令

```bash
python3 -m unittest discover -s tests -v
python3 verification/check_tacz_cube.py
python3 verification/check_probe.py
python3 ToMesh.py audit <pack.zip> --strategy safe
python3 ToMesh.py convert <pack.zip> --gun wa2000 --visual
# EOS 开发环境（需要本地 /tmp/tacz120/all）：
python3 <local>/build/eos-review/oracle/full_geo_check.py wa2000
python3 <local>/build/eos-review/oracle/compare_output.py wa2000
```
