import ctypes
import os
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

from evplayer_unlocker import macplayer
from evplayer_unlocker.core import ExportError, SessionKey


class MachOSymbolTests(unittest.TestCase):
    def build_macho(self, symbol: bytes, value: int) -> bytes:
        # Minimal 64-bit Mach-O: header + LC_SYMTAB + one nlist_64 + string table.
        string_table = b"\x00" + symbol + b"\x00"
        header_size = 32
        symoff = header_size + 24
        stroff = symoff + 16
        symtab_command = struct.pack("<IIIIII", 0x2, 24, symoff, 1, stroff, len(string_table))
        nlist = struct.pack("<IBBHQ", 1, 0x0F, 1, 0, value)
        return struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 0x2, 1, 24, 0, 0) + symtab_command + nlist + string_table

    def test_finds_defined_external_symbol(self):
        data = self.build_macho(b"__ZTV13Decryptor_V4A", 0x13235D0)
        self.assertEqual(macplayer.macho_symbol_value(data), 0x13235D0)

    def test_missing_symbol_returns_none(self):
        data = self.build_macho(b"__ZTV13Decryptor_V4A", 0x13235D0)
        self.assertIsNone(macplayer.macho_symbol_value(data, b"__ZTV14Decryptor_V4B"))

    def test_rejects_non_macho(self):
        self.assertIsNone(macplayer.macho_symbol_value(b"not a binary" * 4))

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_installed_evplayer_dylib_has_vtable(self):
        dylib = Path("/Applications/EVPlayer.app/Contents/Frameworks/libPlayerLibRender56_vs.dylib")
        if not dylib.is_file():
            self.skipTest("EVPlayer is not installed")
        value = macplayer.macho_symbol_value(dylib.read_bytes())
        self.assertIsInstance(value, int)
        self.assertGreater(value, 0)


class LibcxxStringTests(unittest.TestCase):
    def test_short_string(self):
        header = bytes([4 << 1]) + b"+-*/" + b"\0" * 19
        self.assertEqual(macplayer.decode_libcxx_string(lambda a, s: header, 0), b"+-*/")

    def test_long_string_uses_pointer(self):
        data = b"m" * 32
        header = struct.pack("<QQQ", 0x21, len(data), 0x5000)
        read = lambda address, size: data if address == 0x5000 else header
        self.assertEqual(macplayer.decode_libcxx_string(read, 0x1000), data)

    def test_invalid_long_pointer_rejected(self):
        header = struct.pack("<QQQ", 0x21, 32, 0x10)
        self.assertIsNone(macplayer.decode_libcxx_string(lambda a, s: header, 0))


class RegionScanTests(unittest.TestCase):
    VPTR = 0x200000000

    def build_memory(self, master=b"m" * 32, operations=b"+-*/"):
        region_start, region_size = 0x100000000, 0x10000
        buffer = bytearray(region_size)

        def put(address, data):
            offset = address - region_start
            buffer[offset:offset + len(data)] = data

        object_address, helper_address, master_address = 0x100001000, 0x100002000, 0x100003000
        put(object_address, struct.pack("<QQ", self.VPTR, helper_address) + b"\0" * 0x20)
        put(helper_address, b"\x01")
        put(helper_address + 0x10, struct.pack("<QQQ", 0x21, len(master), master_address))
        put(helper_address + 0x28, bytes([len(operations) << 1]) + operations)
        put(master_address, master)

        def read(address, size):
            if address < region_start or address + size > region_start + region_size:
                return b""
            offset = address - region_start
            return bytes(buffer[offset:offset + size])

        return [(region_start, region_size, 3)], read

    def test_finds_valid_candidate(self):
        regions, read = self.build_memory()
        found = macplayer.scan_regions(regions, read, self.VPTR)
        self.assertEqual(found, [SessionKey(b"m" * 32, b"+-*/")])

    def test_candidate_deduplicated(self):
        regions, read = self.build_memory()
        found = macplayer.scan_regions(regions + regions, read, self.VPTR)
        self.assertEqual(len(found), 1)

    def test_invalid_operations_rejected(self):
        regions, read = self.build_memory(operations=b"abc")
        self.assertEqual(macplayer.scan_regions(regions, read, self.VPTR), [])

    def test_wrong_master_length_rejected(self):
        regions, read = self.build_memory(master=b"m" * 31)
        self.assertEqual(macplayer.scan_regions(regions, read, self.VPTR), [])

    def test_readonly_region_skipped(self):
        regions, read = self.build_memory()
        self.assertEqual(macplayer.scan_regions([(regions[0][0], regions[0][1], 1)], read, self.VPTR), [])

    def test_cancellation_stops_scan(self):
        regions, read = self.build_memory()
        with self.assertRaises(Exception):
            macplayer.scan_regions(regions, read, self.VPTR, cancelled=lambda: True)


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class MachIntegrationTests(unittest.TestCase):
    def test_region_info_matches_kernel_packing(self):
        # vm_region_basic_info_64 is 4-byte packed on macOS (sizeof 36, offset at 20).
        self.assertEqual(ctypes.sizeof(macplayer._RegionInfo), 36)
        self.assertEqual(macplayer._RegionInfo.offset.offset, 20)

    def test_reads_own_memory_through_task_port(self):
        lib = macplayer._system()
        lib, task = macplayer._open_task(os.getpid())
        self.assertIsNotNone(task, "task_for_pid(self) failed")
        try:
            buffer = ctypes.create_string_buffer(b"probe-memory")
            data = macplayer._reader(task, lib)(ctypes.addressof(buffer), 12)
            self.assertEqual(data, b"probe-memory")
            regions = list(macplayer._regions(lib, os.getpid(), task))
            self.assertTrue(any(size > 0 for _start, size, _prot, _off in regions))
        finally:
            macplayer._close_task(lib, task)

    def test_no_evplayer_gives_instruction(self):
        with mock.patch.object(macplayer, "find_evplayer_pids", return_value=[]):
            with self.assertRaises(ExportError) as caught:
                macplayer.sessions()
        self.assertIn("EVPlayer", str(caught.exception))

    def test_hardened_player_gives_copy_instruction(self):
        with mock.patch.object(macplayer, "find_evplayer_pids", return_value=[4242]), \
             mock.patch.object(macplayer, "_open_task", return_value=(object(), None)):
            with self.assertRaises(ExportError) as caught:
                macplayer.sessions()
        self.assertIn("副本", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
