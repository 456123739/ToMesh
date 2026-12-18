# ToMesh 开发续接（DEV-RESUME）

给下一次会话/下一个人看的交接说明：仓库当前状态、已验证证据、如何从零重建环境、如何拿到真实测试包、还剩什么没做。

## 当前状态

- 版本 **v0.5.5**，`main`；代码与文档都在本仓库。
- Releases：<https://github.com/456123739/ToMesh/releases>
  - `v0.5.5`：最新 Windows 单文件 exe + `ToMesh-v0.5.5-Windows-x64.zip`（含 BUILD-INFO/VERIFICATION/截图）。
  - `archive-local-2026-12`：旧版本 zip/Linux 构建归档。
  - 更早的 `v0.4.1` … `v0.5.4` 为历史版本，保留 Release，仅供复现。
- 仓库**不包含** TaCZ/TML 源码、二进制或第三方枪包（见 README 政策）。它们用 `tools/fetch_dev_assets.py` 按固定哈希重新获取。

## 已实现并通过实际软件操作验证（不要只信单测）

用真实 exe + 外部 X11 点击 + 磁盘报告验证（脚本 `verification/gui_external.py`）：

| 场景 | 结果 |
|---|---|
| 真实 EMX 1.1.5（25 枪，含跨包 `tacz:glock_17` 动画） | 25/25，2,954 项检查 0 失败，约 32.5 s |
| 真实 `tacz_default_gun`（70 枪，ZIP 104 MB） | 70/70，8,531 项检查 0 失败，81.76 s；最终验证 1.93 s |
| 32 个合成枪包批量 | 32/32 安装，1.98 s（小包，仅验证流程） |
| EMX + 默认包批量（跨包） | 95/95，两包均成功 |
| 单包模式 | 2 个候选中只转换 1 个，另一个原包不变 |
| Windows 原生 exe | CI `47598848174`（tag v0.5.5）真实 Tk smoke 通过 |

单元测试：35 项（34 通过 + 1 项 Windows 回收站跨平台跳过）；桌面契约 5/5。

关键实现点（改代码前先看）：

- 跨包解析在 `tomesh/model.py` 的 `Pack.resource_roots` / `path_for`；`tomesh/service.py` 的 `ProviderWorkspace` 把所有候选包 materialize 成只读 provider。
- 依赖预检在 `tomesh/inventory.py`，GUI 在扫描后显示「N 个跨包引用」。
- 验证：`tomesh/verify.py`。standard 走 staged 检查 + 最终 changed-entry 哈希；strict 才做全量 bake 回放。UV 允许 `[-0.02, 1.02]`（TaCZ 边界 UV）。重复 JSON 键按 Gson「最后值生效」并记警告（`tomesh/jsonio.py`、`Pack.read_json`）。
- GUI：CustomTkinter（`tomesh/gui.py`），默认批量；`--smoke-test` 是真实 Tk 窗口自测入口。

## 从零重建开发环境

```bash
git clone https://github.com/456123739/ToMesh.git tacz
cd tacz
python3 -m venv packaging/.venv
packaging/.venv/bin/pip install -r packaging/requirements.txt   # customtkinter/darkdetect/numpy/pillow/pyinstaller
packaging/.venv/bin/python -m unittest discover -s tests -q
packaging/.venv/bin/python -m unittest discover -s packaging -p 'test_*.py' -q
```

Linux 上 GUI 测试需要 X 显示（无显示器可用 Xvfb 起一个，例如 `:99`）。Windows 上直接跑 exe。

构建原生单文件程序：

```bash
packaging/.venv/bin/python packaging/build_desktop.py \
    --dist-dir dist/desktop --work-dir build/desktop
```

GUI 冒烟（真实 Tk 窗口，自动扫描/转换/安装/截图）：

```bash
packaging/.venv/bin/python packaging/make_smoke_pack.py /tmp/tomesh-smoke
cp dist/desktop/ToMesh /tmp/tomesh-smoke/ToMesh
/tmp/tomesh-smoke/ToMesh --smoke-test /tmp/tomesh-smoke
```

外部点击验收（Linux；Xvfb + xwininfo；不需要应用内部 hook）：

```bash
python3 verification/gui_external.py --exe /tmp/x/ToMesh --root /tmp/x --display :99
# 加 --single 先点「只处理单个枪包…」
```

Windows 发布：打 tag `vX.Y.Z` 触发 `.github/workflows/release.yml`（构建 + Windows-only PATH 的真实 Tk smoke + 上传 Release）。

## 真实测试资源（第三方，按哈希重取）

```bash
python3 tools/fetch_dev_assets.py tml    # TML 0.1.8 / 0.2.1-hotfix 源码 + 0.1.8 Forge JAR → reference/
python3 tools/fetch_dev_assets.py tacz   # TaCZ 1.2.0 JAR → test-packs/，并抽出 tacz_default_gun
python3 tools/fetch_dev_assets.py emx    # EMX 1.1.5 原包 → test-packs/EMX-Arms-1.1.5.zip
```

- TML 仓库：<https://github.com/VellEagle/TacZMeshLoader>（GPL-3.0；0.1.8 = `a3faaaf…`，0.2.1-hotfix = `507adf5…`）。`verification/run_probe.py` 需要 `reference/TML-0.1.8-a3faaaf45ed9` 与 pin 住的 jar。
- EMX 1.1.5：CurseForge 文件 `6519193`，sha256 `1f75d0ba2c22ff9c74b7a477d2fc15ab42a1a8f4fe5733a34fa7ce52fe82d444`（脚本内已固定）。
- `tacz_default_gun`：从 Modrinth 的 `tacz-forge-1.20.1-1.2.0.jar`（version id `QGCbNkTy`，sha256 `1c2f2915…`）里抽出 `assets/tacz/custom/tacz_default_gun/`。
- `reference/`、`test-packs/` 已在 `.gitignore`，不要提交。

如果 `verification/` 的 Java 探针报缺依赖：它读 `/home/admin/.gradle/caches` 里的 Gson 2.10 / JOML 1.10.5 / Log4j 2.19.0，需要本机有这些缓存（`--cache` 可覆盖）。

## 尚未完成（下一轮该做什么）

1. **Minecraft 实机 A/B**：GL/VBO、光影、透明排序、动画控制器、手部渲染必须游戏内确认；离线 2,954/8,531 项通过不能替代。
2. **性能目标**：1000–2000 把枪 + 4 核/16GB 的 3 分钟目标没在目标机器实测；现有 70 枪 81.76 s、合成 1000 枪 11 s 只作参考。
3. Windows 未做外部点击自动化（只有真实 Tk smoke）；Linux 用 X11 外部点击。
4. 跨包解析目前覆盖 model/texture/animation；sound/script 等仍由原 provider 包提供（转换器不改写）。
5. exe 未签名，SmartScreen 会提示。

## 备查

- 下载加速：`https://v4.gh-proxy.org/https://github.com/456123739/ToMesh/releases/download/vX.Y.Z/ToMesh.exe`
- 当前 `ToMesh.exe`（v0.5.5）SHA-256：`2d0a9d5b7638a92624ba39baa8704342307a093a013ae8f80b7e9f6c813f7c97`
- 主要报告：`CONVERSION-REPORT.md`、`PERFORMANCE-OPTIMIZATION-REPORT.md`、`README.md`
