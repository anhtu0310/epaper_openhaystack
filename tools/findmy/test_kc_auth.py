#!/usr/bin/env python3
"""Host tests for kc_auth.c (owner password): SHA-256 and HMAC against Python's
own hashlib/hmac, and the AUTH / SETPW values a phone has to send.

Run:  python3 -I tools/findmy/test_kc_auth.py
"""
import ctypes
import hashlib
import hmac
import os
import random
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", "..", "firmware", "hema_epd_clock", "src"))
SO = os.path.join(tempfile.mkdtemp(prefix="kc-auth-"), "libkcauth.so")

SALT = b"epaper-keychain/v1"
ROUNDS = 100000


def password_key(password: str) -> bytes:
    """What the phone page does: PBKDF2-HMAC-SHA256, first 16 bytes."""
    return hashlib.pbkdf2_hmac("sha256", password.encode(), SALT, ROUNDS, 16)


def mac(key: bytes, label: bytes, nonce: bytes) -> bytes:
    return hmac.new(key, label + nonce, hashlib.sha256).digest()[:16]


def setUpModule():
    subprocess.run(["cc", "-shared", "-fPIC", "-O1", "-Wall", "-Wextra", "-Werror", "-I", SRC,
                    os.path.join(SRC, "kc_auth.c"), "-o", SO], check=True)
    global lib
    lib = ctypes.CDLL(SO)
    lib.kc_auth_equal.restype = ctypes.c_bool


def buf(data: bytes):
    return (ctypes.c_uint8 * max(1, len(data))).from_buffer_copy(data or b"\0")


class Sha(unittest.TestCase):
    def test_lengths_around_block_edges(self):
        rnd = random.Random(1)
        for n in list(range(0, 130)) + [200, 1000]:
            data = bytes(rnd.getrandbits(8) for _ in range(n))
            out = (ctypes.c_uint8 * 32)()
            lib.kc_sha256(buf(data), n, out)
            self.assertEqual(bytes(out), hashlib.sha256(data).digest(), n)

    def test_hmac(self):
        rnd = random.Random(2)
        for klen in (0, 16, 32, 64):
            for alen, blen in ((0, 0), (4, 16), (60, 10), (100, 3)):
                k = bytes(rnd.getrandbits(8) for _ in range(klen))
                a = bytes(rnd.getrandbits(8) for _ in range(alen))
                b = bytes(rnd.getrandbits(8) for _ in range(blen))
                out = (ctypes.c_uint8 * 32)()
                lib.kc_hmac_sha256(buf(k), klen, buf(a), alen, buf(b), blen, out)
                self.assertEqual(bytes(out), hmac.new(k, a + b, hashlib.sha256).digest())


class Protocol(unittest.TestCase):
    def test_auth_and_wrap(self):
        key = password_key("correct horse")
        nonce = bytes(range(16))
        for label in (b"AUTH", b"WRAP"):
            out = (ctypes.c_uint8 * 16)()
            lib.kc_auth_mac(buf(key), label, buf(nonce), out)
            self.assertEqual(bytes(out), mac(key, label, nonce))

    def test_known_vector(self):
        """Fixed numbers; docs/index.html checks the same ones in its self-test."""
        key = password_key("1234")
        self.assertEqual(key.hex(), "c61de2ed0ae7156dc85461472b37a6c0")
        nonce = bytes.fromhex("00112233445566778899aabbccddeeff")
        out = (ctypes.c_uint8 * 16)()
        lib.kc_auth_mac(buf(key), b"AUTH", buf(nonce), out)
        self.assertEqual(bytes(out).hex(), "2011522a904e5c3d25a3a293041e030a")

    def test_equal(self):
        a = buf(b"\x01" * 16)
        self.assertTrue(lib.kc_auth_equal(a, buf(b"\x01" * 16), 16))
        self.assertFalse(lib.kc_auth_equal(a, buf(b"\x01" * 15 + b"\x00"), 16))


if __name__ == "__main__":
    unittest.main(verbosity=1)
