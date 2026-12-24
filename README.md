# EVPlayer Unlocker

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE "MIT + NO CLAUDE (MITNC-1.0)")

**EVPlayer 加密视频导出工具（macOS 移植版）**

> **本项目基于原项目 [wjtianze/evplayer-unlocker](https://github.com/wjtianze/evplayer-unlocker) 的代码修改而来。**
> 原始 Windows 版的导出算法、命令行、Windows 进程读取与安装包检查等代码来自原作者（Copyright (c) 2026 wjtianze，MITNC-1.0）。本分支在同一许可证下增加了 macOS 原生界面与 macOS 播放参数读取等修改，原项目的 Windows 功能保留不变。修改内容见[本分支改动](#本分支改动基于原项目)。

把已获授权、能够在 EVPlayer 中正常播放的 `.ev4a` 视频导出为普通 MP4，用自己习惯的播放器观看和离线学习。直接还原音视频数据，不通过录屏，也不重新压制。

## 本分支改动（基于原项目）

- **macOS 原生界面**：`macos/EVPlayerUnlockerApp/` 使用 Swift + AppKit 纯代码实现，不引入第三方 GUI 库；`scripts/build-macos.py` 将其与内嵌 Python CLI 引擎打包为 `EVPlayer Unlocker.app`。
- **macOS 读取播放参数**：EVPlayer Mac 版（1.4.9 / 1.5.2）的 `libPlayerLibRender56_vs.dylib` 含同源 `Decryptor_V4A` 引擎。原版 EVPlayer 启用 Hardened Runtime，macOS 不允许读取它的内存；工具会创建一份用户目录下的本地副本（加 `get-task-allow` 后重新签名并启动，原版应用不改动），再从副本进程内存只读提取参数。新增 `prepare-player`、`check-player` 命令与“准备 EVPlayer 副本”按钮。
- **JSON 参数文件**：新增 `--key-file` / “导入参数文件…” / `check-keys`，可用 `{"sessions":[{"master_hex":"…","operations":"…"}]}` 提供参数；Windows 也支持。
- **内置 FFmpeg**：macOS 应用内置 FFmpeg 9.1 静态 arm64 构建（GPLv3，固定来源与 SHA-256），导出后默认进行音视频完整解码验证，界面显示进度，可停止；同时修复 FFmpeg 9 拒绝 `-enc_time_base:v -1` 的问题。
- **验证稳定性**：验证不再限制 2 线程（4K 60fps 约为实时 15 倍）；FFmpeg 使用独立进程组，停止时不会残留进程，也不会把用户停止误报为“完整解码验证未通过”；界面在停止或进程退出后会自动恢复。
- **测试与文档**：新增 `tests/test_keys.py`、`tests/test_macplayer.py`、`tests/test_runner_macos.py`，共 50 项测试；更新兼容性文档与第三方许可。
- 未修改 `.github/`、Windows `scripts/build.py`、`windows.py` 等原有 Windows 流程。

## 怎么用（macOS，不需要 Windows）

1. 使用 `dist/EVPlayer Unlocker.app`（或按下文从源码构建）。首次打开若被 Gatekeeper 拦截，右键选择“打开”（ad-hoc 签名、未公证）。
2. 点击 **“准备 EVPlayer 副本”**。工具会把 `/Applications/EVPlayer.app`（或正在运行的 EVPlayer 应用）复制到 `~/Library/Application Support/EVPlayer Unlocker/EVPlayer Reader.app`，只给副本增加 `get-task-allow` 后做本地签名并启动。原版 EVPlayer 不会被修改。
3. 在 **EVPlayer 副本** 中打开课程并用你的激活码正常播放。
4. 回到 EVPlayer Unlocker，选择 `.ev4a` 视频或文件夹、设置输出文件夹，点击“开始导出”。**无需导入参数文件**：工具会从正在运行的 EVPlayer 副本读取参数（只读）。若同时有多个可读取的 EVPlayer 实例，请只保留正在播放的那一个。
5. 导出完成后会自动用内置 FFmpeg 完整验证画面和音轨，日志显示百分比与已处理时长，可随时“停止”。原文件保留，不覆盖同名输出；已有输出需先移走才能重新导出。

说明：

- EVPlayer 副本与官方应用共享应用标识和本地数据，激活信息通常由两者共用；已在 EVPlayer 1.4.9 副本上用真实授权课程验证可播放、可导出。若你的课程在副本中无法激活/播放，可改用 JSON 参数文件，或使用 Windows 版。
- 要删除副本与本地数据：`rm -rf "$HOME/Library/Application Support/EVPlayer Unlocker"`。
- 转换后的 MP4 若在完整验证时被停止，转换结果会保留；验证失败或取消时界面会明确提示。

### 可选：JSON 参数文件

如果你从课程提供方或其他途径拿到播放参数，也可以在界面点“导入参数文件…”而不使用 EVPlayer 副本：

```json
{
  "sessions": [
    {
      "master_hex": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "operations": "+-*/"
    }
  ]
}
```

- `master_hex`（也接受 `master`）：64 位十六进制或 32 个可见 ASCII 字符；`operations`：`+-*/` 组成的 1–32 个字符。
- `sessions` 可列出多组候选参数，工具会逐一与视频匹配。
- 上面示例是公开的合成测试值，只对合成数据有效，不匹配任何真实课程。
- 只校验文件格式：`EVPlayerUnlockerCLI check-keys <文件>`。
- **播放参数就是解密凭据**：不要分享、上传或提交到仓库；放在仅自己可读的位置（例如 `chmod 600`），用后删除。

### Windows 用法（沿用原项目）

1. 下载 Releases 中的 Windows 压缩包并完整解压。
2. 使用自己的 EVPlayer **3.4.9.1** 正常打开并播放同一课程的一段视频，保持播放器运行。
3. 双击 **EVPlayer Unlocker.exe**；若提示 Windows 拒绝读取播放器，请以管理员身份运行。
4. 点击“选择视频”或“选择文件夹”，设置输出文件夹，再点击“开始导出”。支持多选与递归批量处理。
5. Windows 版界面可点击“检查安装包”（macOS 版不提供此功能），解析 Inno Setup 安装包并检查 SHA-256 指纹；安装包本身不提供播放授权。

## 支持范围与限制

- 导出格式：Windows 上 EVPlayer 3.4.9.1 的 V4A 模式 110、内层 MP4（组件 `PlayerLibRender56_vs.dll`，SHA-256 `40285804d2aea4e911c282e6f421d5b90baa8c2338158ddcf8fc6d5a25fb58bb`；读取进程前核对指纹）。
- macOS：EVPlayer Mac 1.4.9 / 1.5.2 的 `libPlayerLibRender56_vs.dylib`（x86_64，经 Rosetta 运行）已核对 `Decryptor_V4A` 符号与对象布局（libc++ `std::string`）；其他 Mac 版本若布局不同会提示未适配。macOS 版不读取 Windows 播放器进程，也不需要 Windows。
- 仅支持已正常授权播放的课程；本工具不负责激活、续期或登录，不修改原播放器或防截屏设置。
- 不同课程可能使用不同参数：换课程后请先在播放器中播放对应视频再导出。
- 不覆盖已有输出；停止会清理本次未完成的临时文件，已完成的输出与转换结果保留。
- 未选择 FFmpeg（清空界面 FFmpeg 栏）时只验证 MP4 容器结构，不代表完成全片解码。完整解码耗时随分辨率与时长增长（4K 60fps 约 15 倍实时速度，1 小时约 3–4 分钟）。
- 含长度为零的 MP4 顶层数据块或超出已验证范围的文件尾会被拒绝。
- macOS 版：`inspect-installer` 不可用（依赖 Windows 的 innoextract.exe）；应用为 ad-hoc 签名、未公证，仅构建当前架构（本次为 arm64）；Windows 发行包不捆绑 FFmpeg。
- 更多边界见 [docs/compatibility.md](docs/compatibility.md)。

## 隐私与原文件

- Windows 上，播放参数只保存在工具进程内存中；工具仅对指定 EVPlayer 进程进行只读检查，不注入代码。
- macOS 上，工具只读检查 EVPlayer 副本进程（或读取你指定的 JSON 文件）；参数仅保存在工具进程内存中，不写入日志、转换记录、配置文件，也不上传网络；界面、`check-keys` 和错误信息均不显示参数内容。
- `prepare-player` 只修改副本的签名与权限，原版 EVPlayer 不变；副本仅用于读取播放参数，可随时删除。
- 仓库与发行包均不包含课程视频、激活码、播放参数、EVPlayer 安装包或专有播放器组件。请仅处理你有权导出的内容，并遵守适用的授权约定。

## 命令行

macOS 应用内引擎位于 `EVPlayer Unlocker.app/Contents/Resources/engine/EVPlayerUnlockerCLI`，内置 FFmpeg 位于同目录 `ffmpeg`：

```sh
ENGINE="dist/EVPlayer Unlocker.app/Contents/Resources/engine/EVPlayerUnlockerCLI"
"$ENGINE" prepare-player --launch     # 创建并启动参数读取副本
"$ENGINE" check-player                # 在副本中播放课程后，检查候选参数数量（不显示内容）
"$ENGINE" export "$HOME/课程/课程1.ev4a" --out-dir "$HOME/导出"    # 自动读取副本，默认用内置 FFmpeg 验证
"$ENGINE" export "$HOME/课程" --out-dir "$HOME/导出" --key-file "$HOME/params.json"   # 改用 JSON 参数
"$ENGINE" export "$HOME/课程/课程1.ev4a" --out-dir "$HOME/导出" --ffmpeg /opt/homebrew/bin/ffmpeg
"$ENGINE" inspect "$HOME/课程/课程1.ev4a"
"$ENGINE" check-keys "$HOME/params.json"
"$ENGINE" self-test
```

Windows 发行包命令行（与原项目相同）：`EVPlayerUnlockerCLI.exe` 支持 `inspect-installer`、`inspect`、`export`（可加 `--pid`、`--key-file`、`--ffmpeg`）、`check-keys`、`self-test`。

## 从源码运行与构建

需要 64 位 Python 3.11 或更新版本，以及 `pycryptodome==3.23.0`（`pip install -e .` 会自动安装）。

macOS 源码运行与测试：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m evplayer_unlocker.cli prepare-player --launch
.venv/bin/python -m evplayer_unlocker.cli export "$HOME/课程/课程1.ev4a" --out-dir "$HOME/导出"
.venv/bin/python -m unittest discover -s tests -v
```

构建 macOS 应用（需要 macOS 13+、Xcode Command Line Tools 提供的 `swiftc`、可用的 Python）：

```sh
.venv/bin/python -m pip install -r requirements-build.txt
.venv/bin/python scripts/build-macos.py
```

- 构建脚本用 PyInstaller 打包 CLI 引擎、用 `swiftc` 编译 Swift/AppKit 界面，并下载/校验 FFmpeg 9.1 静态 arm64 构建（固定 URL 与 SHA-256，缓存在 `macos/build/cache/`；离线时可用 `--ffmpeg-bin <本地 arm64 ffmpeg>` 指定）。
- 产物位于 `dist/`：`EVPlayer Unlocker.app`、`evplayer-unlocker-v<版本>-macos-<架构>.zip`、`dist/SHA256SUMS-macos.txt`；若 `hdiutil` 可用还会生成 DMG（受限环境会跳过并给出提示）。
- 中间文件位于 `macos/build/`（已被 `.gitignore` 忽略，可随时删除）。若 Swift 工具链存在重复的 SwiftBridging 模块映射，脚本会在 `macos/build/toolchain/` 建立影子工具链目录，不修改系统安装。
- 当前构建只针对本机架构（内置 FFmpeg 仅提供 arm64）。

Windows 构建（沿用原项目，未改动）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts\fetch-runtime.py
.\.venv\Scripts\python.exe scripts\build.py
```

## 验证情况

- 原项目：34 个已授权视频（共 58,339.8 秒）通过 FFmpeg 7.1 完整解码验证。
- 本分支：50 项单元测试通过（`python -m unittest discover -s tests`）；合成加密视频在打包应用内用 FFmpeg 9.1 完成导出与完整解码验证，输出逐字节一致。
- macOS 实机：在 macOS 15.8.4 arm64 上，用 EVPlayer 1.4.9 副本 + 真实授权课程验证了参数读取与导出；对一份 57 分钟 4K 60fps 的导出结果用 FFmpeg 9.1 完整解码（约 210 秒、0 错误）；Swift/AppKit 界面启动、布局、进度显示与停止流程均已检查。
- 其他边界见 [docs/compatibility.md](docs/compatibility.md)。

## 许可与第三方

- 原项目及本分支修改采用 [MIT + NO CLAUDE 许可证（MITNC-1.0）](LICENSE)，Copyright (c) 2026 wjtianze；本分支基于其代码修改，同样按 MITNC-1.0 分发。
- macOS 应用内置 FFmpeg 9.1 静态构建（GPLv3），来源与 SHA-256 见 [docs/third-party/SOURCES.md](docs/third-party/SOURCES.md)；许可全文打包在 `Resources/licenses/FFmpeg-LICENSE.txt`，对应源码：<https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz>。
- 发行包附有 Python、PyCryptodome、PyInstaller 及其构建依赖的许可文本（`Resources/licenses/`）；Windows 原发行包另含 innoextract 等许可说明。
- EVPlayer 属于其原权利人；本项目与原项目均与其没有隶属或背书关系。
