import argparse
import json
import os
import sys
from pathlib import Path
from . import __version__
from .core import ExportError


def default_ffmpeg():
    """The FFmpeg bundled with the packaged app, when running frozen."""
    if not getattr(sys, "frozen", False):
        return None
    candidate = Path(sys.executable).resolve().parent / "ffmpeg"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def main():
    parser = argparse.ArgumentParser(description="EVPlayer Unlocker：将已授权播放的 V4A 视频导出为 MP4")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")
    exp = sub.add_parser("export", help="批量导出视频或文件夹")
    exp.add_argument("inputs", nargs="+")
    exp.add_argument("--out-dir", required=True)
    exp.add_argument("--pid", type=int)
    exp.add_argument("--key-file", help="可选：JSON 参数文件（master_hex + operations）；macOS 未提供时读取正在运行的 EVPlayer")
    exp.add_argument("--ffmpeg", help="可选：完整解码验证所用的 ffmpeg 可执行文件；发行包未指定时使用内置 FFmpeg")
    ins = sub.add_parser("inspect-installer", help="解析安装包并核对版本，不运行安装程序")
    ins.add_argument("path")
    ins.add_argument("--extractor", help=argparse.SUPPRESS)
    vid = sub.add_parser("inspect", help="查看视频格式候选信息")
    vid.add_argument("path")
    chk = sub.add_parser("check-keys", help="只验证播放参数文件格式，不输出参数内容")
    chk.add_argument("path")
    player = sub.add_parser("prepare-player", help="macOS：准备可读取播放器参数的 EVPlayer 副本（不改动原应用）")
    player.add_argument("--launch", action="store_true", help="准备后启动该副本")
    player.add_argument("--app", help=argparse.SUPPRESS)
    check_player = sub.add_parser("check-player", help="macOS：读取正在运行的 EVPlayer 并报告候选参数数量")
    check_player.add_argument("--pid", type=int)
    sub.add_parser("self-test", help="运行不需要播放器的合成数据自检")
    args = parser.parse_args()
    try:
        if args.command is None:
            from .gui import main as gui_main
            gui_main()
            return 0
        if args.command == "export":
            import signal
            import threading
            from .runner import export_batch
            stop = threading.Event()
            def request_stop(signum, frame):
                stop.set()
            for name in ("SIGTERM", "SIGINT", "SIGHUP"):
                sig = getattr(signal, name, None)
                if sig is not None:
                    try:
                        signal.signal(sig, request_stop)
                    except (ValueError, OSError):
                        pass
            last = [-1]
            def report(done, total):
                percent = 100 * done // max(1, total)
                if percent != last[0]:
                    last[0] = percent
                    print(f"PROGRESS {percent}", flush=True)
            ffmpeg = args.ffmpeg if args.ffmpeg is not None else default_ffmpeg()
            results = export_batch(args.inputs, args.out_dir, args.pid, ffmpeg,
                                   notify=lambda msg: print(msg, flush=True), progress=report,
                                   cancelled=stop.is_set, key_file=args.key_file)
            return 0 if results and all(r["success"] for r in results) else 1
        if args.command == "inspect-installer":
            from .inspect import inspect_installer
            print(json.dumps(inspect_installer(args.path, args.extractor), ensure_ascii=False, indent=2))
        elif args.command == "inspect":
            from .inspect import inspect_video
            print(json.dumps(inspect_video(args.path), ensure_ascii=False, indent=2))
        elif args.command == "check-keys":
            from .keys import load_sessions_from_file
            loaded = load_sessions_from_file(args.path)
            print(f"参数文件有效：共 {len(loaded)} 组候选参数（内容不显示）。")
        elif args.command == "prepare-player":
            from .macplayer import prepare_reader_copy, launch_path
            path = prepare_reader_copy(args.app)
            print(f"EVPlayer 副本已就绪：{path}")
            if args.launch:
                launch_path(path)
                print("已启动 EVPlayer 副本。请在该窗口中播放已授权课程，然后回到本工具开始导出。")
        elif args.command == "check-player":
            if sys.platform != "darwin":
                raise ExportError("check-player 仅支持 macOS。")
            from . import macplayer
            found = macplayer.sessions(args.pid)
            print(f"已读取 EVPlayer 播放参数：共 {len(found)} 组候选参数（内容不显示）。")
        elif args.command == "self-test":
            from .selftest import run
            run(); print("Self-test passed")
        return 0
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130
    except (ExportError, OSError, ValueError) as error:
        print("失败：" + str(error), file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
