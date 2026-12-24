"""Which playback-parameter provider is available on this system."""
import os
import sys


def is_windows() -> bool:
    return os.name == "nt"


def is_macos() -> bool:
    return sys.platform == "darwin"


def parameter_source_description() -> str:
    if is_windows():
        return "读取当前已授权播放的 EVPlayer 进程（Windows 只读检查）"
    if is_macos():
        return "读取正在授权播放的 EVPlayer 副本（macOS 只读检查），或导入播放参数文件（JSON）"
    return "导入播放参数文件（JSON）；本系统无法直接读取 EVPlayer 进程"
