"""Load playback parameters supplied outside the player process.

On Windows the tool can read SessionKey values from a running EVPlayer process.
On other systems (for example macOS) the same values can be supplied by the
user as a small JSON document.  Secrets are only kept in memory and are never
included in reprs or diagnostics.
"""
from __future__ import annotations

import json
from pathlib import Path

from .core import ExportError, SessionKey


def parse_master(value: str) -> bytes:
    """Accept 64 hex digits (any case) or exactly 32 printable ASCII chars."""
    if not isinstance(value, str):
        raise ExportError("播放参数中的 master 必须是字符串。")
    text = value.strip()
    if len(text) == 32 and all(32 <= ord(ch) < 127 for ch in text):
        return text.encode("ascii")
    cleaned = "".join(text.split())
    if len(cleaned) == 64:
        try:
            return bytes.fromhex(cleaned)
        except ValueError:
            pass
    raise ExportError("播放参数中的 master 不是有效的 32 字节密钥（需要 64 位十六进制或 32 个可见 ASCII 字符）。")


def parse_session(master: str, operations: str) -> SessionKey:
    if not isinstance(operations, str):
        raise ExportError("播放参数中的 operations 必须是字符串。")
    return SessionKey(parse_master(master), operations.encode("ascii", "replace"))


def load_sessions_from_file(path: str | Path) -> list[SessionKey]:
    """Read a JSON file shaped like {"sessions": [{"master_hex": ..., "operations": ...}]}.

    Both "master_hex" and "master" are accepted so hand-written files work.
    Candidate order is preserved; choosing the right one is done by core.choose_session.
    """
    source = Path(path).expanduser()
    if not source.is_file():
        raise ExportError("找不到播放参数文件。")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise ExportError("播放参数文件不是有效的 JSON。") from None
    if not isinstance(document, dict) or not isinstance(document.get("sessions"), list) or not document["sessions"]:
        raise ExportError("播放参数文件缺少非空的 sessions 列表。")
    result: list[SessionKey] = []
    for index, entry in enumerate(document["sessions"], 1):
        if not isinstance(entry, dict):
            raise ExportError(f"播放参数第 {index} 项格式不正确。")
        master = entry.get("master_hex", entry.get("master"))
        operations = entry.get("operations")
        if master is None or operations is None:
            raise ExportError(f"播放参数第 {index} 项缺少 master_hex 或 operations。")
        try:
            result.append(parse_session(master, operations))
        except ExportError as error:
            raise ExportError(f"播放参数第 {index} 项无效：{error}") from None
    return result
