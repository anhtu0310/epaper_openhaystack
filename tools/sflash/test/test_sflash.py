"""sflash.py against the simulator: the real host logic driving the real stub
code (compiled for the host) over a simulated GPIO + SPI flash."""
import io
import os
import random
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import sflash  # noqa: E402

LIB = os.path.join(os.path.dirname(HERE), "build", "libsim.so")
SZ = 512 * 1024

# A flash image shaped like a Type 3 tag: product header, a valid bank,
# and the factory board record quoted in the ESL-213 README.
def tag_image(seed=1):
    rnd = random.Random(seed)
    img = bytearray(rnd.getrandbits(8) for _ in range(SZ))
    img[0x38000:0x39000] = b"\xff" * 0x1000
    img[0x38000:0x3800C] = b"\x70\x52\x00\x00" + (0x4000).to_bytes(4, "little") + (0x1F000).to_bytes(4, "little")
    img[0x39000:0x3A000] = b"\xff" * 0x1000
    img[0x39000:0x39010] = bytes.fromhex("0901ffffffffffff2122100120071123")
    hdr = bytearray(b"\xff" * 64)
    hdr[0:4] = b"\x70\x51\xaa\x05"
    hdr[4:8] = (35000).to_bytes(4, "little")
    hdr[12:20] = b"U1-W10\0\0"
    img[0x4000:0x4040] = hdr
    return bytes(img)


class SimBase(unittest.TestCase):
    def setUp(self):
        self.img = tag_image()
        self.t = sflash.SimTarget(LIB, fill=self.img)
        self.f = sflash.Flasher(self.t, log=lambda *a: None)

    def flash(self):
        return bytes(self.t.flash)


class TestAttach(SimBase):
    def test_attach_reads_identity_and_jedec(self):
        m = self.f.attach()
        self.assertEqual(m["magic"], sflash.STUB_MAGIC)
        self.assertEqual(self.f.jedec, 0xA14013)
        self.assertEqual(self.f.flash_size, SZ)

    def test_refuses_other_chip_before_halting(self):
        self.t.dpidr = lambda: 0x1BA01477     # the GD32 on the probe today
        with self.assertRaisesRegex(sflash.SflashError, "different chip"):
            self.f.attach()
        self.assertFalse(self.t.halted)
        self.assertFalse(self.t.running)

    def test_refuses_wrong_chip_id(self):
        self.t.read8 = lambda addr, n: b"531"
        with self.assertRaisesRegex(sflash.SflashError, "585"):
            self.f.attach()
        self.assertFalse(self.t.halted)

    def test_no_flash(self):
        t = sflash.SimTarget(LIB, jedec=0xFFFFFF)
        with self.assertRaisesRegex(sflash.SflashError, "no SPI flash"):
            sflash.Flasher(t).attach()

    def test_vectors_from_elf(self):
        sp, pc = sflash.elf_vectors(sflash.STUB_ELF)
        self.assertEqual(sp, 0x07FD0000)
        self.assertEqual(pc & 1, 1)                      # Thumb
        self.assertTrue(0x07FC0200 <= pc < 0x07FC1000)


class TestReadWrite(SimBase):
    def setUp(self):
        super().setUp()
        self.f.attach()

    def test_dump_matches(self):
        self.assertEqual(self.f.dump(), self.img)

    def test_dump_detects_unstable_link(self):
        real = self.t.read_block
        calls = {"n": 0}

        def flaky(addr, n):
            data = bytearray(real(addr, n))
            calls["n"] += 1
            if calls["n"] == 20:          # one chunk of the second pass
                data[5] ^= 0x10
            return bytes(data)
        self.t.read_block = flaky
        with self.assertRaisesRegex(sflash.SflashError, "differ"):
            self.f.dump()

    def test_unaligned_write_touches_only_changed_sectors_header_last(self):
        data = bytes((i * 13) & 0xFF for i in range(9000))
        sectors = self.f.write(0x41100, data)
        expect = bytearray(self.img)
        expect[0x41100:0x41100 + 9000] = data
        self.assertEqual(self.flash(), bytes(expect))
        self.assertEqual(sorted(sectors), [0x41000, 0x42000, 0x43000])
        self.assertEqual(sectors[-1], 0x41000)          # first sector last

    def test_rewrite_identical_is_a_no_op(self):
        self.assertEqual(self.f.write(0x4000, self.img[0x4000:0x10000]), [])

    def test_protected_region_refused_and_untouched(self):
        with self.assertRaisesRegex(sflash.SflashError, "board record"):
            self.f.write(0x37800, b"\x00" * 0x1000)     # spills into 0x38000
        self.assertEqual(self.flash(), self.img)
        with self.assertRaisesRegex(sflash.SflashError, "board record"):
            self.f.write(0x39000, b"\x14")
        self.assertEqual(self.flash(), self.img)

    def test_full_restore_of_own_dump_needs_no_override(self):
        backup = self.img
        self.f.write(0x4000, b"\x00" * 20000)           # damage bank 1
        self.f.write(0, backup)                         # restore everything
        self.assertEqual(self.flash(), backup)

    def test_allow_protected(self):
        self.f.write(0x39000, b"\x14", allow_protected=True)
        self.assertEqual(self.t.flash[0x39000], 0x14)

    def test_transfer_corruption_is_caught_and_retried(self):
        self.t.corrupt_next_write = True
        data = bytes(range(256)) * 16
        self.f.write(0x50000, data)
        self.assertEqual(self.flash()[0x50000:0x51000], data)

    def test_past_end_refused(self):
        with self.assertRaisesRegex(sflash.SflashError, "past the end"):
            self.f.write(SZ - 10, b"\0" * 20)

    def test_verify(self):
        self.assertEqual(self.f.verify(0, self.img), [])
        other = bytearray(self.img[0x4000:0x8000])
        other[0x1234] ^= 1
        self.assertEqual(self.f.verify(0x4000, bytes(other)), [0x5000])

    def test_crc(self):
        self.assertEqual(self.f.crc(0x100, 77777), zlib.crc32(self.img[0x100:0x100 + 77777]))


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = sflash.main(["--sim", LIB, *args])
        return rc, out.getvalue(), err.getvalue()

    def test_check_info_dump_write_flow(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out, _ = self.run_cli("check")
            self.assertEqual(rc, 0)
            self.assertIn("DA14585", out)

            rc, out, _ = self.run_cli("info")
            self.assertEqual(rc, 0)
            # blank sim flash: product header absent, record erased
            self.assertIn("NOT FOUND", out)

            dump = os.path.join(d, "backup.bin")
            rc, out, _ = self.run_cli("dump", dump)
            self.assertEqual(rc, 0, out)
            self.assertEqual(os.path.getsize(dump), SZ)
            self.assertIn("blank", out)                 # sim flash is erased

            rc, _, err = self.run_cli("dump", dump)
            self.assertEqual(rc, 2)
            self.assertIn("exists", err)

            img = os.path.join(d, "img.bin")
            with open(img, "wb") as fh:
                fh.write(b"\x11" * 5000)
            rc, _, err = self.run_cli("write", img, "--addr", "0x4000", "--yes")
            self.assertEqual(rc, 2)
            self.assertIn("--backup", err)
            rc, out, err = self.run_cli("write", img, "--addr", "0x4000", "--yes",
                                        "--backup", dump)
            self.assertEqual(rc, 0, err)
            self.assertIn("2 sector(s)", out)

    def test_layout_text(self):
        img = tag_image()
        text = sflash.describe_layout(img[0x38000:0x38040], img[0x39000:0x39010])
        self.assertIn("0x004000 and 0x01f000", text)
        self.assertIn("A41 104x212, variant A", text)
        self.assertIn("valid, id 5, 35000 bytes", sflash.describe_bank(img[0x4000:0x4040], 0x4000))


if __name__ == "__main__":
    unittest.main(verbosity=1)
