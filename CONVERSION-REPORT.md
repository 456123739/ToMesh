# ToMesh 转换与验证报告

日期：2026-11-29  
工具版本：`0.1.0`  
目标：TaCZ 枪包 cube 几何 → TML `poly_mesh`

> 本报告记录本地验证环境。`reference/`、`build/`、DB Long/AK47 测试包是本地只读参考/第三方资产衍生品，已从公开仓库排除；仓库只发布 ToMesh 自有代码与合成探针。

## 结论

已完成一条可离线执行、可审计、可重复的转换链，并产出 4 个可直接放进 `tacz` 目录测试的枪包：

| 产物 | 用途 | 规模 | 离线验证 |
|---|---|---|---|
| `dist/ToMeshProbe_mesh.zip` | 最小合成探针，先验证 TML 能否加载 mesh | 2 mesh / 96 顶点 / 24 面 | 28 项结构/几何 + Java 探针 + 视觉 A/B |
| `dist/db_long_minimal.zip` | 真实枪 DB Long，只转一个骨骼 | 1 mesh / 748 顶点 / 187 面 | 24 项 + Java 探针 + 视觉 A/B |
| `dist/db_long_safe.zip` | DB Long，所有安全枪身骨骼 | 9 mesh / 4012 顶点 / 1003 面 | 80 项 + Java 探针 + 视觉 A/B |
| `dist/ak47_safe.zip` | 复杂枪 AK47，33 个骨骼 | 33 mesh / 8264 顶点 / 2066 面 | 265 项 + Java 探针 + 视觉 A/B |

全部产物的稳定视觉 A/B 指标为 **MAE 0.00000、内部差异 0.000%、轮廓 IoU ≈ 1.0**。原始差异只出现在共面深度平局；稳定渲染后消失。

> 离线验证不能替代 Minecraft 实机。它证明格式、索引、UV、几何 bake、骨骼/手部保护和软件渲染一致；GL 状态、VBO 上传、光影、动画控制器仍需游戏内 A/B。

## 版本基准

- **TML 0.1.8**：commit `a3faaaf45ed956351278a5b6f86b4140f48439ea`，官方 Forge 1.20.1 JAR（CurseForge 9014965 / Modrinth `PGQI9VTN`，SHA256 `fcded6b5…a9eb`）。`mods.toml` 声明 TaCZ `[1.1.0,)`。
- **TML 0.2.1-hotfix**：commit `507adf5`，对应 TaCZ 1.2.0。0.2.0 的更新说明才加入 TaCZ 1.2.0 支持；0.1.8 不能宣称兼容 TaCZ 1.2.0。
- 两个版本的 `PolyMesh` 构造/烘焙逻辑一致；0.2.1 只改了 VBO 矩阵和 Consumer 双面辅助。

## 五条硬约束的落实

1. **直接对齐 TML 读取的 `poly_mesh`**
   - 每骨骼一个对象：`normalized_uvs` / `positions` / `normals` / `uvs` / `polys`。
   - corner `[positionIndex, normalIndex, uvIndex]`，0-based、独立索引。
   - 不写 `models/*.json`，不依赖 TaCZ 原生加载器。
2. **每骨骼单一 mesh**
   - 同骨骼全部 cube 合并；已有 `poly_mesh` 也合并；绝不输出数组。
   - DB Long safe 生成 9 个 mesh 对象，AK47 生成 33 个；每个骨骼恰好一个。
3. **只输出三角形/四边形**
   - cube 面为四边形；已有 n-gon 输出前 ear-clipping 三角化；输出端强制 `len(poly) ∈ {3,4}`。
4. **手部保持 cube**
   - 手部节点及后代保留 cube；词边界匹配，`handguard` 不误判；手部已有 mesh 直接报错。
5. **枪械 display 写 `model_type: "mesh"`**
   - 只改 `display/guns/*.json`；配件不动；同时保留 0.1.8 与 0.2.1 路由。

## 关键决策

### 策略：默认全量安全骨骼，不跨骨骼合并

- cube 与 mesh 的面数/顶点量相同，转换不会造成顶点膨胀；少转骨骼只减少 mesh 对象数，收益有限。
- 选择性转换用于风险控制：手部/功能骨骼保留 cube；共面严重的骨骼可 `--bone` 灰度。
- 不合并“动画通道相同”的骨骼：会改骨骼名、pivot、父子路径，破坏 TaCZ 动画/配件/可见性查找。
- `minimal` 自动选 cube 最多的安全骨骼；`safe` 转全部非手部/非功能骨骼；`all` 连功能骨骼一起转（手部永远跳过）。

### 精度

- 最短 1–9 位十进制，保证 float32 逐比特回读；编码时搜索相邻 float32，使 TML 的 `(position - pivot)` 误差最小。
- 实测最大位置误差 `6e-8` blocks，UV 误差 0；比固定 9 位更小。

### 逐面 UV 的 TaCZ 怪癖

TaCZ 1.1.6/1.2.0 的 `FaceUVsItem.getFace` 对 `east/west`、`up/down` **互换读取**。转换器刻意复现该行为；否则游戏内贴图会左右/上下错位。已用 TaCZ 字节码探针逐顶点验证。

### 法线

TML 0.1.8 的 VBO 使用 `bakedN`，Consumer 路径又对法线取负；两条路径符号本身相反。默认反向绕序，使 **VBO 法线朝外**（性能路径正确）；`--no-reverse-winding` 可翻转，但 VBO 法线会朝内。该取舍已写入 README。

## 独立验证链

| 层 | 命令 | 结果 |
|---|---|---|
| 单元测试 | `python3 -m unittest discover -s tests` | 14/14 通过 |
| TaCZ 字节码 cube 面 | `python3 verification/check_tacz_cube.py` | box/mirror/per-face UV 完全一致；45° 旋转最大 `3.0e-8` blocks |
| TML 官方/源码构造器 | `python3 verification/compare_geo.py OUT.geo.json` | source == official；最大 `5.6e-8` |
| 结构/几何/字节不变 | 转换命令内置 | 24–265 项全过 |
| 视觉 A/B | `--visual` | 稳定 MAE 0、内部差异 0、IoU ≈ 1 |

## 默认包审计

TaCZ 1.2.0 默认包 70 把枪，`--strategy safe`：

- **68 READY**
- **2 BLOCKED**：`minigun`、`spas_12`，负 cube 尺寸；当前明确拒绝，不产出错误几何。

完整报告：`build/reports/all/tacz_default_gun-all-safe-readiness.md`（771 KB）。

## 未完成/限制

- 未在真实 Minecraft 中启动测试；必须按 README 的游戏内清单做 A/B。
- 负 cube 尺寸未支持（2/70）。
- LOD、配件 display 默认不转；已有 `poly_mesh` 只做结构检查。
- 共面/穿插骨骼可能有极细 z-fighting；建议 `--bone` 灰度。
- 修改过的 display JSON 会丢失原 JSONC 注释（字段不变）。
- 0.1.8 不读取 `meshy:materials`；多材质不在本版本范围。

## 交付目录

- 工具：`ToMesh.py`、`tomesh/`、`dist/ToMesh.pyz`
- 测试包：`dist/*.zip`、`dist/ToMeshProbe_source.zip`
- 报告：`dist/reports/`、`build/reports/`
- 视觉图：`build/visual/`
- 只读参考：`reference/`
- 使用说明：`README.md`
