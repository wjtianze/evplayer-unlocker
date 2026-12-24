from pathlib import Path
import json
import tempfile
import unittest

from evplayer_unlocker.core import ExportError, SessionKey
from evplayer_unlocker.keys import load_sessions_from_file, parse_master, parse_session
from evplayer_unlocker.selftest import PUBLIC_MASTER


class KeyFileTests(unittest.TestCase):
    def write(self, document, *, text=None):
        folder = tempfile.mkdtemp()
        path = Path(folder) / "params.json"
        path.write_text(text if text is not None else json.dumps(document), encoding="utf-8")
        return path

    def test_hex_master_round_trip(self):
        path = self.write({"sessions": [{"master_hex": PUBLIC_MASTER.hex(), "operations": "+-*/"}]})
        loaded = load_sessions_from_file(path)
        self.assertEqual(loaded, [SessionKey(PUBLIC_MASTER, b"+-*/")])

    def test_ascii_master_round_trip(self):
        path = self.write({"sessions": [{"master": PUBLIC_MASTER.decode(), "operations": "+-*/"}]})
        self.assertEqual(load_sessions_from_file(path), [SessionKey(PUBLIC_MASTER, b"+-*/")])

    def test_arbitrary_binary_master(self):
        master = bytes(range(32))
        self.assertEqual(parse_master(master.hex()), master)
        self.assertEqual(parse_master(" ".join(master.hex().upper()[i:i+2] for i in range(0, 64, 2))), master)

    def test_multiple_candidates_preserved(self):
        first = SessionKey(b"a" * 32, b"+")
        second = SessionKey(PUBLIC_MASTER, b"+-*/")
        path = self.write({"sessions": [
            {"master_hex": first.master.hex(), "operations": "+"},
            {"master_hex": second.master.hex(), "operations": "+-*/"},
        ]})
        loaded = load_sessions_from_file(path)
        self.assertEqual(loaded, [first, second])
        # A secret must never leak through repr.
        self.assertNotIn(PUBLIC_MASTER.decode(), repr(loaded))

    def test_missing_or_malformed_file(self):
        with self.assertRaises(ExportError):
            load_sessions_from_file("/definitely/not/here.json")
        with self.assertRaises(ExportError):
            load_sessions_from_file(self.write(None, text="{not json"))
        with self.assertRaises(ExportError):
            load_sessions_from_file(self.write({"sessions": []}))
        with self.assertRaises(ExportError):
            load_sessions_from_file(self.write({"sessions": [{"operations": "+"}]}))

    def test_invalid_entries_name_the_index_not_the_secret(self):
        secret = "not-a-valid-master-but-32-chars!!"
        with self.assertRaises(ExportError) as caught:
            parse_session(secret, "+")
        self.assertNotIn(secret, str(caught.exception))
        path = self.write({"sessions": [
            {"master_hex": PUBLIC_MASTER.hex(), "operations": "+-*/"},
            {"master_hex": "abcd", "operations": "+"},
        ]})
        with self.assertRaises(ExportError) as caught:
            load_sessions_from_file(path)
        self.assertIn("第 2 项", str(caught.exception))
        self.assertNotIn("abcd", str(caught.exception))

    def test_unsupported_operations_rejected(self):
        with self.assertRaises(ExportError):
            parse_session(PUBLIC_MASTER.hex(), "?+")
        with self.assertRaises(ExportError):
            parse_session(PUBLIC_MASTER.hex(), "")


if __name__ == "__main__":
    unittest.main()
