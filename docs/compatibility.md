# 兼容性与验证范围

## 已适配构建

- 系统：Windows x64（直接读取播放器进程）；macOS 13 及以上（读取 EVPlayer 副本进程或 JSON 参数文件；原生界面和随包 CLI 已在 macOS 15.8.4 arm64 上验证）。
- 播放器：EVPlayer 3.4.9.1，32 位播放器组件（Windows）。
- macOS 播放器：EVPlayer 1.4.9（本机安装，x86_64，经 Rosetta 运行）和 1.5.2（官方 DMG）的 `libPlayerLibRender56_vs.dylib` 均包含 `Decryptor_V4A`，已核对 vtable 符号及对象布局（libc++ `std::string`）。原版受 Hardened Runtime 保护，需使用本工具重新签名的本地副本（加 `get-task-allow`）播放后才能读取其内存。
- 组件：`PlayerLibRender56_vs.dll`。
- SHA-256：`40285804d2aea4e911c282e6f421d5b90baa8c2338158ddcf8fc6d5a25fb58bb`。
- 数据模式：`Decryptor_V4A`，模式值 110；内层 MP4。
- 安装包：包含上述组件的 Inno Setup 安装包；实际验证过 Inno Setup 5.5.7 Unicode 格式。

Windows 上，工具在读取运行中解码对象之前核对组件指纹。未知指纹直接停止，不尝试套用地址。安装包检查仅用于版本诊断，不安装或启动播放器。

macOS 上，原版 EVPlayer 的 Hardened Runtime 会让 `task_for_pid` 失败，工具无法直接读取它的内存。`prepare-player` / 界面上的“准备 EVPlayer 副本”会把已安装的 EVPlayer 复制到 `~/Library/Application Support/EVPlayer Unlocker/EVPlayer Reader.app`，加上 `get-task-allow` 后做本地 ad-hoc 重新签名并启动；工具再从该副本进程内存中按与 Windows 相同的对象结构读取 `Decryptor_V4A` 参数（校验 32 字节 master 与 1–32 个 `+-*/` operations）。原版 EVPlayer 不会被修改。也支持改用 JSON 参数文件（`{"sessions": [{"master_hex": "...", "operations": "..."}]}`，`master_hex` 也接受 `master`）。

## 验证证据与边界

导出算法曾用于 34 个已授权视频，共 58,339.8 秒；所有输出通过 FFmpeg 7.1 的完整音视频解码，并记录了文件 SHA-256。公开项目不包含这些课程文件或授权数据。

源码回归测试使用公开的合成数据，覆盖跨分块还原、错误参数、中文路径、文件覆盖、取消、源文件变化和不支持的构建。发行包另做自检与安装包解析验证。

图形界面有隐藏窗口构造检查。未把该检查等同于真实桌面的完整人工验收；最初课程验证中，用户中止了普通播放器界面操作，后续使用独立解码器验证。

macOS 上用合成的真实 MP4 走通了完整流程：由 `EVPlayer Unlocker.app` 内的 CLI 引擎在 FFmpeg 9.1 下完成完整解码验证，输出与原文件逐字节一致，转换记录和日志中不含播放参数；原生 Swift/AppKit 界面完成启动和窗口截图检查（窗口、按钮、日志区正常显示）。此外已在 macOS 15.8.4 arm64 上用一份 57 分钟 4K 60fps 的真实授权课程验证：从 EVPlayer 1.4.9 副本进程读取参数、导出 MP4，并用 FFmpeg 9.1 完整解码（约 210 秒、0 错误）；界面验证了启动、进度显示与停止流程，未做逐一菜单点击的完整人工验收。macOS 参数读取另做了单元与进程级验证：Mach-O 符号解析、libc++ 字符串解码、合成内存扫描、对重新签名 EVPlayer 副本的 `task_for_pid` / 内存读取 / 全量扫描，以及对原版 EVPlayer 正确提示需要副本。应用内置 FFmpeg 9.1 静态 arm64 构建（GPLv3，约 64 MB，来源与 SHA-256 固定在构建脚本中），未指定外部 FFmpeg 时自动使用内置版本。构建使用 Python 3.15.2、PyInstaller 6.22.3、PyCryptodome 3.23.0 与 Command Line Tools 的 Swift 编译器。

## 限制

- 同版本号的其他构建、其他加密模式或非 MP4 内层格式不在当前支持范围内。
- 仅有安装包、激活码或文件，不保证可以导出；原播放器必须已正常授权播放。
- Windows 上当前仅处理一个明确选定的 EVPlayer 进程，命令行可用 `--pid` 指定多个实例中的一个。
- macOS 上必须使用本工具准备的 EVPlayer 副本（重新签名并加 `get-task-allow`）播放课程，或提供 JSON 参数文件；原版 EVPlayer 的内存无法被读取。
- EVPlayer 副本与官方应用共享标识与本地数据；已在 EVPlayer 1.4.9 副本上用一份真实授权课程验证可激活/播放并导出，其他课程或其他版本未逐一验证。若副本无法激活或播放，可改用课程提供方给出的参数，或换回原版播放器后用 Windows 版工具导出。
- macOS 参数读取仅验证了 EVPlayer 1.4.9 与 1.5.2 的组件结构；其他 Mac 版 EVPlayer 若符号/布局不同会给出“尚未适配”提示。
- 多个课程可能使用不同参数，需要分课程在原播放器中正常播放后再导出。
- 不覆盖已有输出；停止转换会清理本次未完成的临时文件，保留源文件及此前已完成的输出。
- 未选择 FFmpeg 时只证明容器结构已通过检查，不代表全片音视频解码已验证。
- 完整解码验证耗时随分辨率与时长增长（4K 60fps 课程视频约为实时速度的 15 倍，1 小时视频大约 3–4 分钟）；验证时界面会显示进度并可随时停止。
- 含长度为零的 MP4 顶层数据块或超出已验证范围的文件尾会被拒绝。
- macOS 应用为 ad-hoc 签名、未公证，首次启动可能需要在 Finder 中右键选择“打开”；构建只针对当前机器架构，本次只验证了 arm64。
- macOS 上 `inspect-installer` 不可用（依赖 Windows 的 innoextract.exe）。
- macOS 应用内置 FFmpeg 9.1 静态构建（GPLv3，仅 arm64）；Windows 发行包不捆绑 FFmpeg。
