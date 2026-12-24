"""Read V4A playback parameters from a running macOS EVPlayer process.

The Mac EVPlayer (1.4.9 and 1.5.2 were checked) ships
``libPlayerLibRender56_vs.dylib`` with the same ``Decryptor_V4A`` /
``BackParseValue`` classes as the Windows player.  A live decryptor object holds
a pointer to its ``BackParseValue`` helper, which stores the 32-byte master and
the operations string as libc++ ``std::string`` members (+0x10 and +0x28).

The original EVPlayer is signed with the Hardened Runtime and has no
``get-task-allow`` entitlement, so macOS refuses ``task_for_pid`` on it.
``prepare_reader_copy`` makes a user-local copy of the installed EVPlayer with
that entitlement added (the original application is never modified).  Playing
the authorised course in that copy lets this module read the parameters from
memory, just like the Windows reader.
"""
from __future__ import annotations

import ctypes
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from .core import Cancelled, ExportError, SessionKey

DYLIB_NAME = "libPlayerLibRender56_vs.dylib"
VTABLE_SYMBOL = b"__ZTV13Decryptor_V4A"
VPTR_OFFSET = 0x10          # Itanium ABI: vptr points past offset-to-top/typeinfo
HELPER_OFFSET = 0x8         # Decryptor_V4A::helper (BackParseValue*)
MASTER_OFFSET = 0x10        # BackParseValue master std::string
OPERATIONS_OFFSET = 0x28    # BackParseValue operations std::string
MASTER_SIZE = 32
STRING_LIMIT = 40
REGION_CHUNK = 4 * 1024 * 1024
READER_APP_ENV = "EVPLAYER_READER_APP"

VM_REGION_BASIC_INFO_64 = 9
VM_PROT_READ = 1
VM_PROT_WRITE = 2
VM_PROT_EXECUTE = 4
KERN_SUCCESS = 0


# --------------------------------------------------------------------------- #
# Pure helpers (no Mach calls; unit-testable anywhere)
# --------------------------------------------------------------------------- #

def macho_symbol_value(data: bytes, symbol: bytes = VTABLE_SYMBOL) -> int | None:
    """Return the n_value of a defined external symbol in a 64-bit Mach-O."""
    if len(data) < 32 or struct.unpack_from("<I", data, 0)[0] != 0xFEEDFACF:
        return None
    ncmds, _ = struct.unpack_from("<II", data, 16)
    offset, symtab = 32, None
    for _ in range(ncmds):
        if offset + 8 > len(data):
            return None
        cmd, size = struct.unpack_from("<II", data, offset)
        if size < 8:
            return None
        if cmd == 0x2 and offset + 24 <= len(data):  # LC_SYMTAB
            symtab = struct.unpack_from("<IIII", data, offset + 8)
            break
        offset += size
    if symtab is None:
        return None
    symoff, nsyms, stroff, strsize = symtab
    strings_end = stroff + strsize
    if symoff + nsyms * 16 > len(data) or strings_end > len(data):
        return None
    for index in range(nsyms):
        strx, ntype, _sect, _desc, value = struct.unpack_from("<IBBHQ", data, symoff + index * 16)
        if not value or (ntype & 0x0E) != 0x0E:  # N_SECT | N_EXT
            continue
        start = stroff + strx
        if start >= strings_end:
            continue
        end = data.find(b"\0", start, strings_end)
        if end < 0:
            continue
        if data[start:end] == symbol:
            return value
    return None


def decode_libcxx_string(read, address: int, limit: int = STRING_LIMIT) -> bytes | None:
    """Decode a libc++ std::string (24 bytes) using ``read(addr, size)``."""
    header = read(address, 24)
    if len(header) != 24:
        return None
    flag = header[0]
    if flag & 1:  # long form: {cap|1, size, data pointer}
        size, pointer = struct.unpack_from("<QQ", header, 8)
        if size > limit or pointer < 0x1000 or pointer >= (1 << 47):
            return None
        value = read(pointer, size)
        return value if len(value) == size else None
    size = flag >> 1  # short form: size<<1 in byte 0, chars inline
    if size > 22 or size > limit:
        return None
    return header[1:1 + size]


def _valid_candidate(master: bytes | None, operations: bytes | None) -> bool:
    return (isinstance(master, bytes) and len(master) == MASTER_SIZE
            and isinstance(operations, bytes) and 1 <= len(operations) <= 32
            and all(char in b"+-*/" for char in operations))


def scan_regions(regions, read, vptr: int, cancelled=lambda: False) -> list[SessionKey]:
    """Scan writable memory regions for Decryptor_V4A objects.

    ``regions`` yields ``(start, size, protection)`` triples and ``read``
    returns up to ``size`` bytes from the target at ``address``.  Results are
    de-duplicated while preserving discovery order.
    """
    needle = struct.pack("<Q", vptr)
    found: list[SessionKey] = []
    seen: set[tuple[bytes, bytes]] = set()

    def inspect(address: int) -> None:
        obj = read(address, 0x30)
        if len(obj) != 0x30 or obj[:8] != needle:
            return
        helper, = struct.unpack_from("<Q", obj, HELPER_OFFSET)
        if helper < 0x1000 or helper >= (1 << 47):
            return
        master = decode_libcxx_string(read, helper + MASTER_OFFSET)
        operations = decode_libcxx_string(read, helper + OPERATIONS_OFFSET)
        if not _valid_candidate(master, operations):
            return
        key = (master, operations)
        if key in seen:
            return
        try:
            session = SessionKey(master, operations)
        except ExportError:
            return
        seen.add(key)
        found.append(session)

    for start, size, protection in regions:
        if size <= 0 or (protection & 1) == 0:
            continue
        # Decryptor_V4A instances are heap objects; only writable memory can
        # hold one, which also keeps the scan short.
        if (protection & (VM_PROT_READ | VM_PROT_WRITE)) != (VM_PROT_READ | VM_PROT_WRITE):
            continue
        position, end = start, start + size
        while position < end:
            if cancelled():
                raise Cancelled("检查已取消。")
            length = min(REGION_CHUNK, end - position)
            data = read(position, length)
            if data:
                index = data.find(needle)
                while index >= 0:
                    inspect(position + index)
                    index = data.find(needle, index + 1)
            if position + length >= end:
                break
            # Keep enough overlap so a pointer split across chunks is seen.
            position += max(1, length - 7)
    return found


# --------------------------------------------------------------------------- #
# Mach / libproc bindings (Darwin only)
# --------------------------------------------------------------------------- #

class _RegionInfo(ctypes.Structure):
    # <mach/vm_region.h> is compiled with 4-byte packing: sizeof is 36, not 40.
    _pack_ = 4
    _fields_ = [
        ("protection", ctypes.c_int),
        ("max_protection", ctypes.c_int),
        ("inheritance", ctypes.c_int),
        ("shared", ctypes.c_int),
        ("reserved", ctypes.c_int),
        ("offset", ctypes.c_uint64),
        ("behavior", ctypes.c_int),
        ("user_wired_count", ctypes.c_uint16),
    ]


_lib = None


def _system():
    if sys.platform != "darwin":
        raise ExportError("读取播放器参数仅支持 macOS 与 Windows。")
    global _lib
    if _lib is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.proc_listallpids.restype = ctypes.c_int
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        lib.proc_pidpath.restype = ctypes.c_int
        lib.proc_regionfilename.argtypes = [ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_uint32]
        lib.proc_regionfilename.restype = ctypes.c_int
        lib.mach_task_self_ = ctypes.c_uint.in_dll(lib, "mach_task_self_")
        lib.task_for_pid.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        lib.task_for_pid.restype = ctypes.c_int
        lib.mach_vm_region.argtypes = [
            ctypes.c_uint, ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64),
            ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.mach_vm_region.restype = ctypes.c_int
        lib.mach_vm_read_overwrite.argtypes = [
            ctypes.c_uint, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint64),
        ]
        lib.mach_vm_read_overwrite.restype = ctypes.c_int
        lib.mach_port_deallocate.argtypes = [ctypes.c_uint, ctypes.c_uint]
        lib.mach_port_deallocate.restype = ctypes.c_int
        _lib = lib
    return _lib


def _list_pids(lib) -> list[int]:
    count = lib.proc_listallpids(None, 0)
    if count <= 0:
        return []
    array = (ctypes.c_int * count)()
    found = lib.proc_listallpids(array, ctypes.sizeof(array))
    return [int(pid) for pid in array[:max(0, found)]]


def _pid_path(lib, pid: int) -> str:
    buffer = ctypes.create_string_buffer(4096)
    length = lib.proc_pidpath(pid, buffer, 4096)
    if length <= 0:
        return ""
    return buffer.value.decode("utf-8", "replace")


def find_evplayer_pids() -> list[int]:
    """PIDs whose executable is the macOS EVPlayer application binary."""
    lib = _system()
    result = []
    for pid in _list_pids(lib):
        path = _pid_path(lib, pid)
        if path and os.path.basename(path) == "EVPlayer" and "/Contents/MacOS/" in path:
            result.append(pid)
    return result


def _open_task(pid: int):
    lib = _system()
    task = ctypes.c_uint()
    kr = lib.task_for_pid(lib.mach_task_self_.value, pid, ctypes.byref(task))
    if kr != KERN_SUCCESS:
        return lib, None
    return lib, task.value


def _close_task(lib, task) -> None:
    if task:
        lib.mach_port_deallocate(lib.mach_task_self_.value, task)


def _region_path(lib, pid: int, address: int) -> str:
    buffer = ctypes.create_string_buffer(1024)
    length = lib.proc_regionfilename(pid, address, buffer, 1024)
    if length <= 0:
        return ""
    return buffer.value.decode("utf-8", "replace")


def _regions(lib, pid: int, task: int):
    address = 0
    while True:
        base = ctypes.c_uint64(address)
        size = ctypes.c_uint64(0)
        info = _RegionInfo()
        count = ctypes.c_uint32(ctypes.sizeof(info) // 4)
        object_name = ctypes.c_uint32(0)
        kr = lib.mach_vm_region(task, ctypes.byref(base), ctypes.byref(size), VM_REGION_BASIC_INFO_64,
                                ctypes.byref(info), ctypes.byref(count), ctypes.byref(object_name))
        if kr != KERN_SUCCESS or size.value == 0:
            return
        start = base.value
        yield start, size.value, info.protection, info.offset
        end = start + size.value
        if end <= address:
            return
        address = end


def _reader(task: int, lib):
    def read(address: int, size: int) -> bytes:
        if size <= 0:
            return b""
        buffer = ctypes.create_string_buffer(size)
        got = ctypes.c_uint64(0)
        kr = lib.mach_vm_read_overwrite(task, address, size, ctypes.addressof(buffer), ctypes.byref(got))
        if kr != KERN_SUCCESS or got.value == 0:
            return b""
        return buffer.raw[:got.value]
    return read


def _hardened_message() -> str:
    return ("无法读取正在运行的 EVPlayer：它受 macOS 硬化运行时保护。"
            "请在 EVPlayer Unlocker 中点击“准备 EVPlayer 副本”，在该副本中播放已授权课程后再导出"
            "（原版 EVPlayer 不会被修改）。")


def _attach(pid: int):
    lib, task = _open_task(pid)
    if task is None:
        raise ExportError(_hardened_message())
    return lib, task


def _parameters_from_pid(pid: int, cancelled=lambda: False) -> list[SessionKey]:
    lib, task = _attach(pid)
    try:
        read = _reader(task, lib)
        base = dylib_path = None
        for start, _size, protection, offset in _regions(lib, pid, task):
            path = _region_path(lib, pid, start)
            if not path.endswith("/" + DYLIB_NAME):
                continue
            dylib_path = path
            # The __TEXT mapping (r-x, file offset 0) starts at the image base;
            # other regions may carry the same path (guard / split mappings).
            if (protection & VM_PROT_EXECUTE) and offset == 0:
                base = start
                break
        if base is None or not dylib_path:
            raise ExportError("未找到 EVPlayer 的播放器解码组件；请在 EVPlayer 中打开并播放同一课程视频后再试。")
        try:
            data = Path(dylib_path).read_bytes()
        except OSError:
            raise ExportError("无法读取 EVPlayer 播放器组件文件。") from None
        symbol = macho_symbol_value(data)
        if symbol is None:
            raise ExportError("当前 EVPlayer 版本尚未适配读取播放参数；请使用已适配的 EVPlayer Mac 版。")
        vptr = base + symbol + VPTR_OFFSET
        regions = [(start, size, protection) for start, size, protection, _ in _regions(lib, pid, task)]
        return scan_regions(regions, read, vptr, cancelled)
    finally:
        _close_task(lib, task)


def sessions(pid=None, cancelled=lambda: False) -> list[SessionKey]:
    """Read candidate V4A SessionKey values from a running macOS EVPlayer."""
    pids = find_evplayer_pids()
    if pid is not None:
        if pid not in pids:
            raise ExportError("指定进程不是正在运行的 EVPlayer。")
        candidates = [pid]
    else:
        candidates = pids
    if not candidates:
        raise ExportError("未找到正在运行的 EVPlayer。请先打开 EVPlayer（或本工具准备的参数读取副本）并播放已授权课程。")

    readable = []
    for candidate in candidates:
        lib, task = _open_task(candidate)
        if task is not None:
            _close_task(lib, task)
            readable.append(candidate)
    if not readable:
        raise ExportError(_hardened_message())
    if len(readable) > 1:
        raise ExportError("找到多个可读取的 EVPlayer 实例；请只保留一个正在播放的实例，或用 --pid 指定。")
    found = _parameters_from_pid(readable[0], cancelled)
    if not found:
        raise ExportError("未找到有效的 V4A 播放参数；请先在 EVPlayer 中正常播放同一课程视频，然后重试。")
    return found


# --------------------------------------------------------------------------- #
# Reader copy of the installed EVPlayer (adds get-task-allow; original intact)
# --------------------------------------------------------------------------- #

def _app_bundle_for(executable_path: str) -> Path | None:
    path = Path(executable_path)
    for parent in path.parents:
        if parent.suffix == ".app":
            return parent
    return None


def find_installed_evplayer() -> Path | None:
    for pid in find_evplayer_pids():
        app = _app_bundle_for(_pid_path(_system(), pid))
        if app and app.is_dir() and (app / "Contents/Frameworks" / DYLIB_NAME).is_file():
            return app
    for candidate in (Path("/Applications/EVPlayer.app"), Path.home() / "Applications/EVPlayer.app"):
        if candidate.is_dir() and (candidate / "Contents/Frameworks" / DYLIB_NAME).is_file():
            return candidate
    return None


def _entitlements(app: Path) -> dict:
    try:
        result = subprocess.run(["/usr/bin/codesign", "-d", "--entitlements", ":-", str(app)],
                                capture_output=True, timeout=30)
        if result.stdout.strip():
            data = plistlib.loads(result.stdout)
            if isinstance(data, dict):
                return data
    except (OSError, plistlib.InvalidFileException, subprocess.SubprocessError, ValueError):
        pass
    return {}


def _has_get_task_allow(app: Path) -> bool:
    return bool(_entitlements(app).get("com.apple.security.get-task-allow"))


def reader_copy_destination() -> Path:
    override = os.environ.get(READER_APP_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library/Application Support/EVPlayer Unlocker/EVPlayer Reader.app"


def prepare_reader_copy(source_app=None, destination=None) -> Path:
    """Create (or reuse) a re-signed EVPlayer copy that macOS allows reading.

    The original app is untouched.  Returns the path of the prepared copy.
    """
    if sys.platform != "darwin":
        raise ExportError("准备 EVPlayer 副本仅支持 macOS。")
    source = Path(source_app).expanduser() if source_app else find_installed_evplayer()
    if source is None or not source.is_dir():
        raise ExportError("未找到已安装的 EVPlayer（例如 /Applications/EVPlayer.app）。")
    source = source.resolve()
    target = Path(destination).expanduser() if destination else reader_copy_destination()
    if target.suffix != ".app":
        raise ExportError("EVPlayer 副本路径必须以 .app 结尾。")
    target = target.absolute()
    if target == source:
        raise ExportError("不能把 EVPlayer 副本写到原应用的位置。")
    if target.exists() and (target / "Contents/MacOS/EVPlayer").is_file() and _has_get_task_allow(target):
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    copied = subprocess.run(["/usr/bin/ditto", "--norsrc", "--noextattr", str(source), str(target)],
                            capture_output=True, text=True)
    if copied.returncode != 0:
        raise ExportError("复制 EVPlayer 失败：" + (copied.stderr.strip() or "ditto 返回错误。"))
    entitlements = _entitlements(source)
    entitlements["com.apple.security.get-task-allow"] = True
    handle = tempfile.NamedTemporaryFile(suffix=".plist", delete=False)
    plist_path = Path(handle.name)
    try:
        with handle:
            handle.write(plistlib.dumps(entitlements))
        signed = subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-",
                                 "--entitlements", str(plist_path), str(target)],
                                capture_output=True, text=True)
    finally:
        plist_path.unlink(missing_ok=True)
    if signed.returncode != 0:
        shutil.rmtree(target, ignore_errors=True)
        raise ExportError("重新签名 EVPlayer 副本失败：" + (signed.stderr.strip() or "codesign 返回错误。"))
    subprocess.run(["/usr/bin/xattr", "-dr", "com.apple.quarantine", str(target)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    verified = subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(target)],
                              capture_output=True, text=True)
    if verified.returncode != 0:
        raise ExportError("EVPlayer 副本签名校验失败：" + (verified.stderr.strip() or "codesign 返回错误。"))
    return target


def launch_path(app: Path) -> None:
    result = subprocess.run(["/usr/bin/open", "-n", str(app)], capture_output=True, text=True)
    if result.returncode != 0:
        raise ExportError("无法启动 EVPlayer 副本：" + (result.stderr.strip() or "open 返回错误。"))
