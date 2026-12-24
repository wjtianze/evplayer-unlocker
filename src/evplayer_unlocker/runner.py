from pathlib import Path
import json
import os
import signal
import struct
import subprocess
import sys
import tempfile
import threading
from .core import ExportError, Cancelled, choose_session, convert
from .windows import sessions, low_priority

def collect(inputs):
    files = []
    for name in inputs:
        path = Path(name).resolve()
        if not path.exists():
            raise ExportError("输入路径不存在。")
        candidates = sorted(path.rglob("*.ev4a")) if path.is_dir() else [path]
        files.extend(p for p in candidates if p.is_file() and not p.is_symlink() and p.suffix.lower() == ".ev4a")
    files = list(dict.fromkeys(files))
    if not files:
        raise ExportError("没有找到 .ev4a 文件。")
    return files

def _format_duration(microseconds):
    seconds = max(0, int(microseconds // 1_000_000))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def mp4_duration_us(path):
    """Best-effort duration from the MP4 mvhd box; 0 when unavailable."""
    try:
        with open(path, "rb") as stream:
            size = os.fstat(stream.fileno()).st_size

            def boxes(start, end):
                position = start
                while position + 8 <= end:
                    stream.seek(position)
                    header = stream.read(8)
                    if len(header) < 8:
                        return
                    box_size, box_type = struct.unpack(">I4s", header)
                    header_size = 8
                    if box_size == 1:
                        extra = stream.read(8)
                        if len(extra) < 8:
                            return
                        box_size = struct.unpack(">Q", extra)[0]
                        header_size = 16
                    elif box_size == 0:
                        box_size = end - position
                    if box_size < header_size or position + box_size > end:
                        return
                    yield box_type, position, box_size, header_size
                    position += box_size

            for box_type, position, box_size, header_size in boxes(0, size):
                if box_type != b"moov":
                    continue
                for child, child_pos, child_size, child_header in boxes(position + header_size, position + box_size):
                    if child != b"mvhd":
                        continue
                    stream.seek(child_pos + child_header)
                    data = stream.read(min(child_size - child_header, 40))
                    if len(data) < 20:
                        return 0
                    if data[0] == 1:
                        if len(data) < 32:
                            return 0
                        timescale, duration = struct.unpack_from(">IQ", data, 20)
                    else:
                        timescale, duration = struct.unpack_from(">II", data, 12)
                    if not timescale:
                        return 0
                    return duration * 1_000_000 // timescale
    except (OSError, struct.error, ValueError):
        return 0
    return 0


def _stop_process(process):
    """Stop FFmpeg and anything it started; used on cancel and cleanup."""
    if os.name == "nt":
        process.terminate()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
        process.wait()


def verify(path, ffmpeg, cancelled, notify=lambda message: None):
    # FFmpeg 7.1 accepted "-enc_time_base:v -1"; FFmpeg 9.x rejects it with
    # "Invalid time base: -1" and would fail every file.  A concrete ratio
    # keeps the same passthrough verification on both lines.
    # Do not cap FFmpeg's decode threads: 4K course videos take several times
    # longer with -threads 2, which made verification look hung.
    duration = mp4_duration_us(path)
    with tempfile.TemporaryFile() as log:
        args = [str(ffmpeg), "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1",
                "-v", "error", "-xerror", "-err_detect", "explode", "-i", str(path),
                "-map", "0:v:0", "-map", "0:a:0", "-enc_time_base:v", "1:90000",
                "-fps_mode:v", "passthrough", "-f", "null", "-"]
        options = {"stdout": subprocess.PIPE, "stderr": log, "stdin": subprocess.DEVNULL}
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            # Own process group: a group signal aimed at the engine must not
            # kill FFmpeg mid-decode, and stopping must not leave it behind.
            options["start_new_session"] = True
        process = subprocess.Popen(args, **options)
        state = {"out_time_us": 0}

        def pump():
            try:
                for raw in iter(process.stdout.readline, b""):
                    if raw.startswith(b"out_time_us="):
                        try:
                            state["out_time_us"] = int(raw.split(b"=", 1)[1])
                        except ValueError:
                            pass
            except (OSError, ValueError):
                pass

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        last_reported = -5
        try:
            while True:
                try:
                    code = process.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if cancelled():
                        raise Cancelled("验证已取消；已转换的文件仍保留。")
                    if duration > 0:
                        percent = min(99, state["out_time_us"] * 100 // duration)
                        if percent >= last_reported + 5:
                            last_reported = percent
                            notify("正在完整验证画面和音轨…… "
                                   f"{percent}%（已处理 {_format_duration(state['out_time_us'])}"
                                   f" / {_format_duration(duration)}）")
        finally:
            if process.poll() is None:
                _stop_process(process)
            try:
                process.stdout.close()
            except OSError:
                pass
            reader.join(timeout=1)
        # A stop request can kill the engine's process group (and thus FFmpeg)
        # before the loop notices; report cancellation, not a broken video.
        if cancelled():
            raise Cancelled("验证已取消；已转换的文件仍保留。")
        log.seek(0)
        errors = log.read(65536)
        if code != 0 or errors.strip():
            raise ExportError("完整解码验证未通过；请检查文件，勿将其视为已验证结果。")
    return True

def sessions_from_file(key_file: str | Path):
    """A key provider that reads candidate SessionKey values from JSON."""
    from .keys import load_sessions_from_file

    def load(cancelled=lambda: False):
        return load_sessions_from_file(key_file)

    return load


def provider_for(key_file=None, pid=None):
    """Pick the parameter source: explicit file first, otherwise the player."""
    if key_file is not None:
        if pid is not None:
            raise ExportError("同一批导出只能选择一种参数来源：播放器进程或参数文件。")
        return sessions_from_file(key_file)
    if os.name == "nt":
        return lambda cancelled: sessions(pid, cancelled)
    if sys.platform == "darwin":
        from . import macplayer
        return lambda cancelled: macplayer.sessions(pid, cancelled)
    raise ExportError(
        "此系统无法直接读取 EVPlayer 的播放参数。请导入播放参数文件（JSON），"
        "或在 Windows / macOS 上运行以读取已授权播放的播放器。"
    )


def export_batch(inputs, output, pid=None, ffmpeg=None, notify=lambda message: None,
                 progress=lambda done, total: None, cancelled=lambda: False,
                 key_file=None, key_provider=None):
    files = collect(inputs)
    output = Path(output).resolve()
    if output.exists() and not output.is_dir():
        raise ExportError("输出位置必须是文件夹。")
    if ffmpeg is not None and not Path(ffmpeg).is_file():
        raise ExportError("指定的 FFmpeg 不存在。")
    if key_provider is None:
        key_provider = provider_for(key_file, pid)
    low_priority()
    notify("正在检查已授权播放的 EVPlayer……" if key_file is None else "正在载入播放参数……")
    # Key providers are called with the cancel callback so long scans can stop.
    keys = key_provider(cancelled)
    common = Path(os.path.commonpath([str(p.parent) for p in files]))
    results = []
    for index, source in enumerate(files, 1):
        if cancelled():
            break
        destination = output/source.relative_to(common).with_suffix(".mp4")
        notify(f"[{index}/{len(files)}] {source.name}")
        try:
            key = choose_session(source, keys)
            result = convert(source, destination, key, progress, cancelled)
            result["output"] = str(destination.relative_to(output))
            result["full_decode_verified"] = False
            if ffmpeg:
                notify("正在完整验证画面和音轨……")
                result["full_decode_verified"] = verify(destination, ffmpeg, cancelled, notify)
            result["success"] = True
            notify("完成（完整解码已验证）" if ffmpeg else "完成（MP4 结构已验证）")
        except Cancelled:
            notify("已停止，原文件和已完成结果保留。")
            break
        except (ExportError, OSError) as error:
            result = {"name": source.name, "success": False, "error": str(error)}
            notify("失败：" + str(error))
        results.append(result)
    if results:
        output.mkdir(parents=True, exist_ok=True)
        # Never overwrite a previous run's report.
        report = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix="转换记录-", suffix=".json", dir=output, delete=False)
        with report:
            json.dump({"expected": len(files), "processed": len(results), "files": results}, report, ensure_ascii=False, indent=2)
    return results
