from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from evplayer_unlocker.core import Cancelled, ExportError
from evplayer_unlocker.runner import export_batch, mp4_duration_us, provider_for, verify
from evplayer_unlocker.selftest import PUBLIC_MASTER


class ProviderTests(unittest.TestCase):
    def test_file_provider_rejects_pid_together(self):
        with self.assertRaises(ExportError):
            provider_for("/tmp/whatever.json", pid=123)

    @unittest.skipIf(os.name == "nt", "non-Windows provider selection only")
    def test_non_windows_without_file_selects_player_provider(self):
        if sys.platform == "darwin":
            self.assertTrue(callable(provider_for(None, None)))
        else:
            with self.assertRaises(ExportError) as caught:
                provider_for(None, None)
            self.assertIn("参数文件", str(caught.exception))

    def test_file_provider_reads_candidates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "params.json"
            path.write_text(json.dumps({"sessions": [{"master_hex": PUBLIC_MASTER.hex(), "operations": "+-*/"}]}), encoding="utf-8")
            self.assertEqual(len(provider_for(path)(lambda: False)), 1)


class BatchWithKeyFileTests(unittest.TestCase):
    def setUp(self):
        from evplayer_unlocker.selftest import fixture
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.source, self.plain = fixture(self.folder)
        self.keys = self.folder / "params.json"
        self.keys.write_text(json.dumps({"sessions": [{"master_hex": PUBLIC_MASTER.hex(), "operations": "+-*/"}]}), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_batch_export_from_key_file(self):
        out = self.folder / "out"
        messages = []
        results = export_batch([str(self.source)], str(out), key_file=self.keys, notify=messages.append)
        self.assertTrue(results and results[0]["success"])
        self.assertTrue((out / "synthetic.mp4").read_bytes() == self.plain)
        reports = list(out.glob("转换记录-*.json"))
        self.assertEqual(len(reports), 1)
        self.assertNotIn(PUBLIC_MASTER.hex(), reports[0].read_text(encoding="utf-8"))
        self.assertTrue(any("播放参数" in m for m in messages))

    def test_batch_wrong_key_reports_failure_without_output(self):
        self.keys.write_text(json.dumps({"sessions": [{"master_hex": ("a" * 32).encode().hex(), "operations": "+-*/"}]}), encoding="utf-8")
        out = self.folder / "out"
        results = export_batch([str(self.source)], str(out), key_file=self.keys)
        self.assertFalse(results[0]["success"])
        self.assertFalse((out / "synthetic.mp4").exists())


class DefaultFfmpegTests(unittest.TestCase):
    def test_source_run_has_no_bundled_ffmpeg(self):
        from evplayer_unlocker import cli
        if getattr(sys, "frozen", False):
            self.skipTest("running frozen")
        self.assertIsNone(cli.default_ffmpeg())

    def test_frozen_uses_ffmpeg_next_to_engine(self):
        from evplayer_unlocker import cli
        with tempfile.TemporaryDirectory() as folder:
            ffmpeg = Path(folder) / "ffmpeg"
            ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")
            ffmpeg.chmod(0o755)
            engine = Path(folder) / "EVPlayerUnlockerCLI"
            engine.write_text("", encoding="utf-8")
            old_executable = sys.executable
            had_frozen = hasattr(sys, "frozen")
            old_frozen = getattr(sys, "frozen", None)
            sys.frozen = True
            sys.executable = str(engine)
            try:
                self.assertEqual(cli.default_ffmpeg(), str(ffmpeg.resolve()))
            finally:
                sys.executable = old_executable
                if had_frozen:
                    sys.frozen = old_frozen
                else:
                    del sys.frozen


FFMPEG = shutil.which("ffmpeg")


class DurationTests(unittest.TestCase):
    def test_reads_mvhd_duration(self):
        import struct
        mvhd_payload = struct.pack(">4sIIII", b"\x00\x00\x00\x00", 0, 0, 1000, 57000)
        mvhd = struct.pack(">I4s", 8 + len(mvhd_payload), b"mvhd") + mvhd_payload
        moov = struct.pack(">I4s", 8 + len(mvhd), b"moov") + mvhd
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.mp4"
            path.write_bytes(b"\x00\x00\x00\x08ftyp" + moov)
            self.assertEqual(mp4_duration_us(path), 57_000_000)

    def test_missing_moov_returns_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.mp4"
            path.write_bytes(b"\x00\x00\x00\x08ftyp")
            self.assertEqual(mp4_duration_us(path), 0)


@unittest.skipIf(os.name == "nt", "POSIX shell script fixture")
class VerifyCancellationTests(unittest.TestCase):
    def test_cancelled_after_ffmpeg_died_is_not_reported_as_broken_video(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "ffmpeg"
            script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            script.chmod(0o755)
            target = Path(folder) / "clip.mp4"
            target.write_bytes(b"")
            with self.assertRaises(Cancelled):
                verify(target, script, lambda: True)

    def test_cancel_stops_a_running_verifier(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "ffmpeg"
            script.write_text("#!/bin/sh\nsleep 30\nexit 0\n", encoding="utf-8")
            script.chmod(0o755)
            target = Path(folder) / "clip.mp4"
            target.write_bytes(b"")
            started = time.monotonic()
            with self.assertRaises(Cancelled):
                verify(target, script, lambda: True)
            self.assertLess(time.monotonic() - started, 5)


@unittest.skipUnless(FFMPEG, "ffmpeg not installed")
class FullDecodeVerificationTests(unittest.TestCase):
    def test_verify_command_accepts_a_real_mp4(self):
        """Regression for FFmpeg >= 9 rejecting "-enc_time_base:v -1"."""
        from evplayer_unlocker.runner import verify
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "clip.mp4"
            made = subprocess.run(
                [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=1",
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-shortest", str(target)], capture_output=True)
            if made.returncode != 0:
                self.skipTest("local ffmpeg lacks lavfi/libx264/aac: " + made.stderr.decode(errors="replace")[:120])
            self.assertTrue(verify(target, FFMPEG, lambda: False))


if __name__ == "__main__":
    unittest.main()
