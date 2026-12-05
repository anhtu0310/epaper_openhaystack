#!/usr/bin/env python3
"""Host tests: the firmware's findmy.c against the key generator.

Builds findmy.c for the PC (FINDMY_HOST_TEST, flash supplied from Python),
then checks that for generated keys the C code accepts the store and makes
exactly the address and payload genkeys.py says it should, and that a damaged
or erased store is refused.

Run:  python3 -I tools/findmy/test_findmy.py
"""
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SRC = os.path.join(ROOT, "firmware", "hema_epd_clock", "src")
sys.path.insert(0, HERE)
import genkeys  # noqa: E402

KEYS_ADDR = 0x041000
BUILD = tempfile.mkdtemp(prefix="findmy-test-")
SO = os.path.join(BUILD, "libfindmy.so")

SHIM = r"""
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
static const uint8_t *g_flash; static uint32_t g_base, g_size; static int g_fail_at = -1, g_reads;
void sim_set_flash(const uint8_t *p, uint32_t base, uint32_t size, int fail_at)
{ g_flash = p; g_base = base; g_size = size; g_fail_at = fail_at; g_reads = 0; }
bool findmy_flash_read(uint32_t addr, uint8_t *buf, uint32_t len)
{
    if (g_reads++ == g_fail_at) return false;
    for (uint32_t i = 0; i < len; i++) {
        uint32_t a = addr + i;
        buf[i] = (a >= g_base && a - g_base < g_size) ? g_flash[a - g_base] : 0xFF;
    }
    return true;
}
"""


def build():
    shim = os.path.join(BUILD, "shim.c")
    open(shim, "w").write(SHIM)
    subprocess.run(["cc", "-shared", "-fPIC", "-O1", "-Wall", "-Wextra", "-Werror",
                    "-DFINDMY_HOST_TEST", "-I", SRC, os.path.join(SRC, "findmy.c"), shim,
                    "-o", SO], check=True)


class FindMy(unittest.TestCase):
    def lib(self, image, fail_at=-1):
        # A fresh library per case: findmy_load() caches its result.
        path = os.path.join(BUILD, f"lib{id(self)}_{self._n}.so")
        self._n += 1
        shutil.copyfile(SO, path)   # a copy, not a link: dlopen dedups by inode
        lib = ctypes.CDLL(path)
        buf = ctypes.create_string_buffer(bytes(image), len(image))
        self._keep.append(buf)
        lib.sim_set_flash(buf, ctypes.c_uint32(KEYS_ADDR), ctypes.c_uint32(len(image)), fail_at)
        lib.findmy_load.restype = ctypes.c_int
        lib.findmy_key.restype = ctypes.POINTER(ctypes.c_uint8 * 28)
        return lib

    def setUp(self):
        self._n = 0
        self._keep = []

    def c_beacon(self, lib):
        key = bytes(lib.findmy_key().contents)
        addr = (ctypes.c_uint8 * 6)()
        lib.findmy_make_addr(lib.findmy_key(), addr)
        adv = (ctypes.c_uint8 * 31)()
        n = lib.findmy_make_adv(lib.findmy_key(), adv)
        printed = ":".join(f"{x:02X}" for x in reversed(bytes(addr)))
        return key, printed, bytes(adv)[:n]

    def test_generated_keys_match(self):
        for count in (1, 2, 50):
            advs = [genkeys.new_key()[1] for _ in range(count)]
            lib = self.lib(genkeys.flash_blob(advs))
            self.assertEqual(lib.findmy_load(), 1, f"count {count}")  # FINDMY_OK
            self.assertEqual(lib.findmy_key_count(), count)
            key, addr, payload = self.c_beacon(lib)
            self.assertEqual(key, advs[0])
            want_addr, want_payload = genkeys.beacon(advs[0])
            self.assertEqual(addr, want_addr)
            self.assertEqual(payload, want_payload)
            self.assertEqual(len(payload), 31)
            self.assertEqual(int(addr[:2], 16) & 0xC0, 0xC0)   # random static

    def test_crc_matches_zlib(self):
        import zlib
        data = bytes(range(256)) * 3
        buf = ctypes.create_string_buffer(data, len(data))
        lib = self.lib(b"")
        lib.findmy_crc32.restype = ctypes.c_uint32
        self.assertEqual(lib.findmy_crc32(0, buf, len(data)), zlib.crc32(data))
        # chained == one shot
        a = lib.findmy_crc32(0, buf, 100)
        b = lib.findmy_crc32(ctypes.c_uint32(a), ctypes.byref(buf, 100), len(data) - 100)
        self.assertEqual(b, zlib.crc32(data))

    def test_refusals(self):
        good = genkeys.flash_blob([genkeys.new_key()[1] for _ in range(3)])
        cases = {
            "erased": (b"\xFF" * 4096, 2),
            "zeros": (b"\x00" * 4096, 2),
            "bit flip in key 2": (good[:16 + 28 * 2 + 5] + bytes([good[16 + 28 * 2 + 5] ^ 1]) + good[16 + 28 * 2 + 6:], 3),
            "count 0": (good[:4] + b"\x00\x00" + good[6:], 3),
            "count 51": (good[:4] + bytes([51, 0]) + good[6:], 3),
            "key_len 32": (good[:6] + bytes([32, 0]) + good[8:], 3),
            "truncated (rest erased)": (good[:16 + 28], 3),
        }
        for name, (image, want) in cases.items():
            lib = self.lib(image)
            self.assertEqual(lib.findmy_load(), want, name)
            self.assertEqual(bytes(lib.findmy_key().contents), b"\0" * 28, name)
            self.assertEqual(lib.findmy_key_count(), 0, name)
        for fail_at in (0, 1, 3):
            lib = self.lib(good, fail_at=fail_at)
            self.assertEqual(lib.findmy_load(), 4, f"read {fail_at} fails")   # FLASH_ERR

    def test_cached(self):
        lib = self.lib(genkeys.flash_blob([genkeys.new_key()[1]]))
        self.assertEqual(lib.findmy_load(), 1)
        lib.sim_set_flash(None, 0, 0, -1)       # flash gone: must not re-read
        self.assertEqual(lib.findmy_load(), 1)

    def test_generator_files(self):
        out = tempfile.mkdtemp(prefix="findmy-keys-")
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "genkeys.py"), "t1", "-n", "3",
                            "--out", out], capture_output=True, text=True, check=True)
        d = os.path.join(out, "t1")
        names = sorted(os.listdir(d))
        self.assertEqual(names, ["t1.keys", "t1_devices.json", "t1_flash.bin", "t1_keyfile"])
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.join(d, "t1.keys")).st_mode & 0o777, 0o600)
        import base64, hashlib, json
        lines = open(os.path.join(d, "t1.keys")).read().splitlines()
        self.assertEqual(len(lines), 9)
        from cryptography.hazmat.primitives.asymmetric import ec
        advs = []
        for i in range(3):
            priv = int.from_bytes(base64.b64decode(lines[3 * i].split(": ")[1]), "big")
            adv = base64.b64decode(lines[3 * i + 1].split(": ")[1])
            hashed = base64.b64decode(lines[3 * i + 2].split(": ")[1])
            self.assertEqual(ec.derive_private_key(priv, ec.SECP224R1()).public_key()
                             .public_numbers().x.to_bytes(28, "big"), adv)
            self.assertEqual(hashlib.sha256(adv).digest(), hashed)
            advs.append(adv)
        keyfile = open(os.path.join(d, "t1_keyfile"), "rb").read()
        self.assertEqual(keyfile, bytes([3]) + b"".join(advs))
        dev = json.load(open(os.path.join(d, "t1_devices.json")))
        privs = [lines[3 * i].split(": ")[1] for i in range(3)]
        self.assertEqual(dev[0]["privateKey"], privs[-1])
        self.assertEqual(dev[0]["additionalKeys"], privs[:-1])
        blob = open(os.path.join(d, "t1_flash.bin"), "rb").read()
        self.assertEqual(blob, genkeys.flash_blob(advs))
        for line in r.stdout.splitlines():           # nothing private printed
            for p in privs:
                self.assertNotIn(p, line)
        r2 = subprocess.run([sys.executable, "-I", os.path.join(HERE, "genkeys.py"), "t1",
                             "--out", out], capture_output=True, text=True)
        self.assertNotEqual(r2.returncode, 0)        # refuses to overwrite


if __name__ == "__main__":
    build()
    unittest.main(verbosity=1)
