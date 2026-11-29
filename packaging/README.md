# ToMesh 原生桌面版

桌面发布物是包含 Python、Tcl/Tk、numpy 和 Pillow 运行时的 PyInstaller 独立可执行文件。普通用户不需要安装 Python、解压源码或运行命令。

1. 下载 Windows 构建产物中的 `ToMesh.exe`，放到 `.minecraft/tacz/`（与枪包 ZIP 或枪包文件夹同级）。
2. 双击打开；程序自动扫描自身所在目录的 ZIP 和含 `gunpack.meta.json` 的文件夹。可刷新、手动选择 ZIP/文件夹，也可把路径拖到程序图标上启动。
3. 保持默认 `safe`，点击「1. 审计枪包」。表格列出枪械、Cube/骨骼/预计 Mesh 顶点、判定及原因。默认勾选 READY/CAUTION；BLOCKED 无法勾选，单把缺依赖不会阻断其他已选择枪械。点击选择列或按空格可逐枪调整。
4. 点击「2. 一键转换所选」。可取消；取消会等待后台当前安全步骤结束。主窗口保持可交互，日志和进度持续更新。
5. 通过「打开输出文件夹」与「打开 HTML 报告」检查结果。输出固定为程序同目录 `ToMesh-output/<packstem>-<timestamp>/`，绝不自动覆盖源包或激活副本。

默认输出位于隔离子目录，供手动审核与游戏内 A/B，不会直接替换 TaCZ 当前加载的原包。需遵循枪包/TaCZ/TML 的兼容要求自行测试；离线视觉 A/B 不代表 Minecraft 实机验证。

`minimal` 仅转换一个安全骨骼；`all` 包含功能骨骼，界面会提示风险并二次确认。策略改变后必须重新审计。手部保护由核心服务实施。视觉 A/B 默认关闭，可在界面勾选；它只是离线辅助，不是 Minecraft 正确性证明。模型含分离特效件时，默认取景可能把主体缩得很小，需结合特写或实机检查。常规转换默认使用 standard 验证；发布/取证可选择 strict。

## 构建（仅开发者）

必须在目标操作系统上使用相应 Python 构建；Windows `.exe` 由 GitHub Actions Windows runner 生成。没有跨平台伪装或 `.pyz` 替代。

```console
python -m pip install numpy pillow pyinstaller
python -m unittest discover -s tests -p "test_*.py" -v
python -m unittest discover -s packaging -p "test_*.py" -v
python packaging/build_desktop.py
```

默认产物为 `dist/desktop/ToMesh.exe`（Windows）或 `dist/desktop/ToMesh`（Linux），可用 `--dist-dir` 与 `--work-dir` 调整。Linux 产物需要桌面会话与系统图形库；支持的最低 glibc 取决于构建 runner，当前可选 CI 使用 Ubuntu 22.04。Linux 解压后可能需要 `chmod +x ToMesh`。

GitHub Actions `Native desktop build` 自动构建 Windows；手动触发时勾选 `linux` 可另建 Linux 产物。工作流只上传 artifacts，不提交、发布 release 或执行外部部署。构建通过也不等于二进制已签名：当前未提供 Authenticode 签名或安装器。

## 真实 GUI 冒烟

```console
python packaging/make_smoke_pack.py "<fresh-test-directory>"
```

把成品复制到该目录，再以其 `--smoke-test <test-directory>` 参数启动。测试会打开真实 Tk 窗口，自动扫描合成 ZIP、调用审计与转换服务，实际调用审计/转换/全选按钮，检查 BLOCKED 禁选、源包 SHA256 不变，并从实际屏幕抓取 Pillow 截图。视觉 A/B 在该快速冒烟路径和普通界面均默认关闭。合成包包含一把正常枪和一把缺模型枪，不引用本地第三方资源。

Windows CI 用 `packaging/run_windows_smoke.ps1` 启动复制后的 `.exe`，移除 Python/虚拟环境/Tcl 环境变量，将 PATH 限制为 Windows 系统目录，然后验证退出码、frozen 状态、实际窗口可见性、逐枪选择、部分成功转换与截图。它不会从源码启动后端来冒充成品测试。Linux 可选 CI 用 Xvfb 运行真正的 Tk 图形窗口并截图，同时移除 Python 环境变量。

证据写入测试目录 `smoke-output/`：

- `gui-audited.png` / `gui-final.png`：Pillow ImageGrab 实际屏幕截图，抓图失败或纯色会判失败，不生成替代图。
- `smoke-result.json`：窗口状态、Treeview 内容、按钮状态、消息循环心跳、服务审计/转换结果、源哈希、运行平台与冻结状态。
- `gui.log`：进度、错误和服务日志。
- `launcher.json`：Windows 原生执行进程退出码与收窄后的环境。

转换产物和 HTML/JSON 报告保存在同级 `ToMesh-output/`，CI 一并上传。失败返回非零退出码；无图形桌面、缺服务、缺截图依赖等均明确失败。单元测试只覆盖路径和契约，不能替代这个真实 GUI 冒烟。

## 性能优化

快速审计、4-worker 有界并行、staging JSON、流式 ZIP 和分级验证说明见仓库 `PERFORMANCE-OPTIMIZATION-REPORT.md`。默认不生成视觉对比图；CLI 可用 `--workers 4`，需要完整取证时使用 `--verify-mode strict --full-audit`。
