# ToMesh 性能优化更新报告

版本：ToMesh v0.5.5（CustomTkinter UI + 批量转换 + 跨包依赖）。
目标：16 GB RAM、4 核 CPU、1000–2000 把枪，常规处理尽量控制在 3 分钟内。  
默认行为：**不渲染离线对比图**；视觉 A/B 只有用户显式勾选 `--visual` 或 GUI 勾选时才运行。验证通过后默认把成品直接安装到 tacz，原枪包归档；勾选删除选项时把原枪包及旧归档移入系统回收站。

## 已完成的优化

### 1. 快速审计路径

- 默认审计不再对每把枪调用完整 `convert_geometry` 估算。
- 新增 `estimate_geometry` / `estimate_cube_faces`，只做 TaCZ 语义需要的面数、退化面、UV 存在性、保护骨骼和 mesh 数统计，不构造完整 indexed mesh。
- 快速审计不加载动画 JSON，不计算动画 keyframe 合并签名；动画文件在转换时仍原样复制，`--full-audit` 保留完整审计。
- 解析后的 geometry 使用有上限 LRU cache，避免重复 display 指向同一模型时重复 JSONC 解析，同时不把 1000–2000 个大模型永久留在内存。
- 默认快速审计结果不保留每根骨骼的详细 rows，报告只保留转换所需摘要；完整报告使用 `--full-audit`。

### 2. 有界并行转换

- 新增 `tomesh/parallel.py`。
- 4 worker 上限，默认 `min(4, CPU count)`；支持 `--workers N`，实际仍限制为 4。
- Linux/Tk 后台线程和 Windows/PyInstaller 统一使用 `spawn`；worker 启动失败自动串行回退，取消请求每 0.5s 检查一次，不会无限阻塞在等待 future。
- 每个 worker 只把一个 compact JSON 写入 staging 文件，不通过 IPC 返回完整 mesh 文档。
- 父进程只接收路径、统计和骨骼元数据，避免 1000 把枪同时堆积在 pickle 队列和 RAM。
- in-flight 队列上限为 `workers * 2`。
- 相同 geometry resource 被去重，只转换一次。
- Windows/PyInstaller 入口加入 `multiprocessing.freeze_support()`。

### 3. 流式写包和低内存

- 未修改源文件通过 `ZipFile.write()` 流式复制，不再逐文件 `read_bytes()` 后持有 bytes。
- 新 mesh 通过 staging `Path` 直接写入 ZIP，不在父进程重新保留全部 mesh dict。
- 默认 ZIP DEFLATE level 6，兼顾速度和包体。
- 输出临时 staging 在完成或异常后清理。

### 4. 分级验证

默认 `standard`（`--no-verify` 是显式例外）：

- 先由 worker 对每个转换骨骼执行 TaCZ-faithful cube bake、signed normal、位置/UV 质量检查；
- 写 ZIP 后再 materialize 最终 ZIP，检查最终 display/geo routing、骨骼和 mesh schema；
- staged geometry schema；
- 每个 mesh 的 index、triangle/quad、UV range；
- 骨骼名称、pivot、parent、rotation、mirror；
- hand/special bone 仍保持 cube；
- display routing、model_type、texture/animation 字段；
- 输出 ZIP CRC 和新增条目存在。

`--verify-mode strict` 额外执行：

- 输出 ZIP 重新 materialize；
- 每个转换骨骼完整 cube bake 对比；
- signed normal、位置和 UV 误差检查；
- 未修改文件逐文件 SHA-256。

因此普通 1000 枪处理不再为每个无关资源做完整哈希和全量二次 bake；release/取证时仍可使用 strict。旧参数 `--no-verify` 会跳过最终 ZIP 回读并在报告中标记 `verification_skipped=true`，只建议用于明确的性能测试。

### 5. 进度条和日志

GUI 现在：

- 审计、转换、写包、验证均有阶段进度；
- 显示确定性进度条，而非一直 indeterminate；
- 日志包含阶段、枪械、计数和耗时；
- 可取消，worker 安全结束，不强杀写包线程；
- 可见日志限制 2,000 行，更新频率限制为 8 Hz，避免日志窗口成为瓶颈；完整日志仍写入 `gui.log`。

CLI 现在通过 stderr 输出节流后的实时阶段日志；stdout 保留报告内容，适合重定向。

## 命令行

普通快速转换：

```bash
python ToMesh.py convert PACK.zip --workers 4
```

严格验证：

```bash
python ToMesh.py convert PACK.zip --workers 4 --verify-mode strict
```

完整审计：

```bash
python ToMesh.py audit PACK.zip --full-audit
```

视觉图默认关闭；显式启用：

```bash
python ToMesh.py convert PACK.zip --visual --visual-dir reports/visual
```

## v0.5.5：跨包依赖

处理前先读取整个 tacz 目录的枪包 ID/namespace、枪 index 和 display 资源 ID，生成依赖摘要；转换时把所有候选包作为只读 provider 解析：

- 资源按具体路径 `assets/<namespace>/<prefix>/<path>` 查找，不依赖 `gunpack.meta.json` 的 namespace（EMX meta 是 `emitech`，资源在 `emxarms`）；
- animation/texture 跨包时保留原资源 ID，不复制 donor 资源；
- model 跨包时读取 donor 几何，但把新 mesh 写回 display 自己的 namespace，避免覆盖 donor 包；
- ZIP 与文件夹 pack 使用同一套 resolver。

真实 EMX 1.1.5 + 提供 `tacz:glock_17` 动画的文件夹 provider：25/25 把枪、2,954 项检查 0 失败，`emx_pulse` 的 `tacz` 动画不再报 missing。真实 EMX + default 70 枪批量：95/95 把枪、两包均成功。

## v0.5.4：真实 EMX 1.1.5 实测

使用 CurseForge 文件 `6519193` 的原始 `[Tacz1.1.5+]EMX-Arms GunsPack ver1.1.5.zip.zip`（15.7 MB，SHA-256 `1f75d0ba2c22ff9c74b7a477d2fc15ab42a1a8f4fe5733a34fa7ce52fe82d444`）做真实 exe、外部 X11 点击测试：

| 阶段 | 时间 |
|---|---:|
| 快速审计 | 3.11 s |
| 转换 | 14.13 s |
| 写 ZIP | 1.54 s |
| 最终回读验证 | 0.60 s |
| 整包 | 32.48 s |

结果：25/25 把枪，2,954 项检查 0 失败，安装 `EMX-Arms-1.1.5-mesh.zip`（18.5 MB），原包归档。旧报告中的 5 个 `animation bytes unchanged` 失败已消失，仅保留 `animation missing` 警告；重复 `shell` 键按 Gson 兼容后，枪数从旧报告 24 增至 25。

## v0.5.2/v0.5.3：真实 70 枪包实测

工作区真实 `tacz_default_gun`（70 把 indexed 枪、109 MB）通过真实 exe、外部 X11 点击「一键转换全部枪包」测试：

| 阶段 | 时间 |
|---|---:|
| 快速审计 | 6.9 s |
| 转换 | 32.5 s |
| 写 ZIP | 5.0 s |
| 最终回读验证 | 1.9 s |
| 整包 | 80.1 s |

输出 65 MB，70 把枪全部安装，原包归档；8,531 项检查 0 失败。同一真实包以 ZIP 源再测一次，整包 81.76 s，验证 1.93 s，结果一致。这是当前 Linux 开发机结果，不是 4 核/16GB 目标机保证。

这次实测又发现并修复了两个真实包兼容问题：

1. **TaCZ 包含边界 UV**：例如 `1.0078125`（129/128）和 `1.0009766`，被旧检查以 `1+1e-7` 拒绝。TML 的 `normalized_uvs` 接受该值并按 GL 纹理重复采样；标准检查改为允许 `[-0.02, 1.02]` 的一像素级越界，只拒绝明显异常。
2. **重复 JSON 键**：TaCZ/Gson 对重复键采用后者覆盖；旧解析器直接报错并跳过整个 display。现在 `Pack.read_json` 按“最后值生效”解析，同时把 `duplicate JSON key(s)` 写入警告，不再静默丢 display。默认 `loads()` 仍严格拒绝重复键，测试保留。

## v0.5.0：真实报告暴露的两个问题

用户提供的 EMX 24 枪报告（standard）显示：

| 阶段 | 时间 |
|---|---:|
| 快速审计 | 3.47 s |
| 转换 | 11.69 s |
| 写 ZIP | 2.65 s |
| 最终回读验证 | 18.99 s |
| 总计 | 49.37 s |

其中 5 项 `animation bytes unchanged` 失败，原因是 display 引用的动画文件在源包中本来就不存在。旧验证把「源文件不存在」误判成「输出字节不一致」，导致整个包安装被拒绝。这不是模型转换错误。

v0.5.0 的处理：

1. 源动画不存在时，检查语义改为「源缺失，输出也必须缺失」，不再报字节不一致；审计仍保留 `animation missing` 警告。
2. standard 最终验证不再第二次解析全部输出几何、逐骨骼重跑 schema/UV/保护检查。写包前的 `verify_staged_conversion` 已经覆盖这些检查，最终 ZIP 的 changed-entry 哈希再证明写包没有损坏；standard 最终只检查路由、贴图/动画字节和基本统计。
3. strict 模式仍保留完整逐骨骼/法线回放和全部未修改文件哈希，作为取证模式。
4. 贴图/动画哈希按路径缓存，避免同一资源被多把枪重复计算。

合成 24 枪（每枪 80 cube）快速回归：`verify_seconds` 0.04–0.05 s，整包约 5.3 s。该数字不能替代用户真实 EMX 包复测，但证明最终验证的重复解析开销已移除。

批量模式另用 32 个合成枪包做外部点击测试：32/32 安装成功，批量服务耗时 1.886 s，原包 32 个全部归档。合成包很小，只验证批量流程和目录行为，不代表真实 32 个大枪包耗时。

## 实测证据

测试资源：EOS Dawn Goddess Lab，25 indexed guns、24 可审计、21,851 cubes；只读源包 SHA-256：
`0b490c48b3ce16c2dc15f8822fd488901bd04f46c7d647d91cffca758ec71bb3`。

Linux 本机 microbenchmark（4 workers；当前完整输出回读路径）：

| 工作 | 时间 | 峰值 RSS |
|---|---:|---:|
| EOS 快速审计 25 枪 | 1.7 s | 约 50 MiB（单独审计进程） |
| EOS 全部 24 可转换枪，standard，无视觉 | 17.8 s | 约 116 MiB |
| EOS 最大 `eos_helenas_nail`，standard，无视觉 | 约 5.8 s | 约 117 MiB |
| Helena strict，无视觉 | 9.3 s | 未单独记录 |
| EOS 25 枪完整审计 `--full-audit` | 约 27 s | 旧路径约 50 MiB |
| 合成 1000 枪、4 workers、standard | 11.1 s | 父进程约 83 MiB；子进程统计约 35 MiB |
| 合成 20 枪、2 workers | 0.21 s | 仅用于回归，不代表真实枪包 |

EOS 全量 standard 结果（优化前次测量）：

- 24 枪成功转换，1 枪因缺外部 `setsentinel` 资源 BLOCKED；
- 2,521 项 standard checks 通过；
- 视觉渲染关闭；
- standard 最终 ZIP 回读与 changed-entry 内容哈希检查通过；
- 骨骼名称列表顺序、worker 几何质量覆盖率、已有 `_mesh.json` 冲突和部分转换均有显式检查；
- 输出包约 17.77 MB；
- 过程峰值 RSS 约 116 MiB。

这些是开发机实测，不是对用户 4 核机器的保证。真实 1000–2000 枪的时间与模型复杂度、磁盘、压缩包大小、重复模型比例有关；新增 `packaging/benchmark_bulk.py` 可在目标机器做真实容量测试：

```bash
python packaging/benchmark_bulk.py --guns 1000 --workers 4 --keep
```

该脚本会生成合成 3-cube/gun 压力包、运行完整 service pipeline、输出 elapsed、RSS、checks 和 progress 事件，但不能替代真实枪包测试。

## GPU 说明

本工具没有把 JSONC 解析、Python 几何构造、ZIP 压缩搬到 GPU：这些步骤是 CPU、分支和文件 I/O 密集，GPU 通常不会带来稳定收益；强行引入 CUDA/OpenCL 会增加驱动、显存和打包依赖，反而损害“放到 tacz 文件夹双击运行”。

当前采取的加速是 4 个有界 CPU worker + 流式 I/O + staging，兼容没有 GPU 的机器，也能在有 GPU 的机器上稳定运行。GPU 更适合未来的离线视觉光栅化，但运行时已经默认不渲染视觉图，所以不把 GPU 作为普通转换依赖。

## 仍然存在的边界

- 未在用户目标 4 核/16 GB 机器上实测，因此 3 分钟目标是设计目标，不是已保证的实机结果。
- `--no-reverse-winding` 是合法兼容开关：仍检查位置/UV，法线方向检查按预期跳过；默认反向绕序仍检查 signed normal 朝外。
- strict 模式会明显慢于 standard；普通批处理使用 standard，发布前可对抽样枪或完整包再跑 strict。
- Minecraft 实机 A/B 仍需用户执行；性能优化没有改变这一验证边界。
- Windows exe 需要重新打包发布才能包含本次优化代码；当前仓库源码和测试已更新，现有 v0.2.1 release exe 仍是优化前构建。
