#!/usr/bin/env python3
"""Host tests for keychain.c's pure parts: page header, page cycling, button.

Run:  python3 -I tools/findmy/test_keychain.py
"""
import ctypes
import os
import subprocess
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", "..", "firmware", "hema_epd_clock", "src"))
SO = os.path.join(tempfile.mkdtemp(prefix="kc-test-"), "libkc.so")

LONG_MS, POLL_MS, DEBOUNCE_MS = 1500, 50, 30


class Btn(ctypes.Structure):
    _fields_ = [("active", ctypes.c_bool), ("long_sent", ctypes.c_bool), ("held_ms", ctypes.c_uint16)]


def setUpModule():
    subprocess.run(["cc", "-shared", "-fPIC", "-O1", "-Wall", "-Wextra", "-Werror",
                    "-DKC_HOST_TEST", "-DFINDMY_HOST_TEST", "-I", SRC,
                    os.path.join(SRC, "keychain.c"), os.path.join(SRC, "findmy.c"),
                    "-x", "c", "-", "-o", SO],
                   input=b"#include <stdbool.h>\n#include <stdint.h>\n"
                         b"bool findmy_flash_read(uint32_t a, uint8_t *b, uint32_t n)"
                         b"{(void)a;(void)b;(void)n;return false;}\n", check=True)
    global lib
    lib = ctypes.CDLL(SO)
    lib.kc_next_page.restype = ctypes.c_uint8
    lib.kc_page_header_ok.restype = ctypes.c_bool
    lib.kc_btn_poll.restype = ctypes.c_int


class PageHeader(unittest.TestCase):
    def test_roundtrip_and_layout(self):
        data = bytes(range(256)) * 10
        crc = zlib.crc32(data)
        hdr = (ctypes.c_uint8 * 16)()
        lib.kc_page_header(hdr, 104, 212, 2756, ctypes.c_uint32(crc))
        raw = bytes(hdr)
        self.assertEqual(raw[:4], b"PG01")
        self.assertEqual(raw[4:16], (104).to_bytes(2, "little") + (212).to_bytes(2, "little")
                         + (2756).to_bytes(2, "little") + b"\xff\xff" + crc.to_bytes(4, "little"))
        out = ctypes.c_uint32()
        self.assertTrue(lib.kc_page_header_ok(hdr, 104, 212, 2756, ctypes.byref(out)))
        self.assertEqual(out.value, crc)

    def test_rejects(self):
        hdr = (ctypes.c_uint8 * 16)()
        lib.kc_page_header(hdr, 104, 212, 2756, ctypes.c_uint32(1))
        out = ctypes.c_uint32()
        self.assertFalse(lib.kc_page_header_ok(hdr, 122, 250, 4000, ctypes.byref(out)))  # other panel
        self.assertFalse(lib.kc_page_header_ok(hdr, 104, 212, 2757, ctypes.byref(out)))
        erased = (ctypes.c_uint8 * 16)(*([0xFF] * 16))
        self.assertFalse(lib.kc_page_header_ok(erased, 104, 212, 2756, ctypes.byref(out)))
        big = (ctypes.c_uint8 * 16)()
        lib.kc_page_header(big, 1, 1, 4096 - 15, ctypes.c_uint32(0))
        self.assertFalse(lib.kc_page_header_ok(big, 1, 1, 4096 - 15, ctypes.byref(out)))


class NextPage(unittest.TestCase):
    def test_cycle(self):
        mask = (1 << 2) | (1 << 5) | (1 << 15)
        seq, cur = [], 0xFF
        for _ in range(5):
            cur = lib.kc_next_page(mask, cur)
            seq.append(cur)
        self.assertEqual(seq, [2, 5, 15, 2, 5])

    def test_edges(self):
        self.assertEqual(lib.kc_next_page(0, 0xFF), 0xFF)
        self.assertEqual(lib.kc_next_page(0, 3), 0xFF)
        self.assertEqual(lib.kc_next_page(1 << 7, 7), 7)       # only page: stays
        self.assertEqual(lib.kc_next_page(1, 200), 0)          # bad "from" starts at 0


class Button(unittest.TestCase):
    def run_press(self, held_ms):
        """Press for held_ms (polled every POLL_MS), then release. Events in order."""
        b = Btn()
        lib.kc_btn_press(ctypes.byref(b))
        events, t = [], DEBOUNCE_MS
        while True:
            t += POLL_MS
            pressed = t <= held_ms
            e = lib.kc_btn_poll(ctypes.byref(b), pressed, POLL_MS)
            if e:
                events.append(("short", "long")[e - 1])
            if not b.active:
                return events, t

    def test_short(self):
        for held in (30, 100, 1000, 1449):
            self.assertEqual(self.run_press(held)[0], ["short"], held)

    def test_long_reported_once_while_held(self):
        events, _ = self.run_press(5000)
        self.assertEqual(events, ["long"])

    def test_long_fires_at_threshold_not_release(self):
        b = Btn()
        lib.kc_btn_press(ctypes.byref(b))
        t = DEBOUNCE_MS
        while t < LONG_MS - POLL_MS:
            t += POLL_MS
            self.assertEqual(lib.kc_btn_poll(ctypes.byref(b), True, POLL_MS), 0)
        t += POLL_MS
        self.assertEqual(lib.kc_btn_poll(ctypes.byref(b), True, POLL_MS), 2)   # LONG, still held
        self.assertTrue(b.active)
        self.assertEqual(lib.kc_btn_poll(ctypes.byref(b), False, POLL_MS), 0)  # release: nothing more
        self.assertFalse(b.active)

    def test_idle_poll_is_harmless(self):
        b = Btn()
        self.assertEqual(lib.kc_btn_poll(ctypes.byref(b), True, POLL_MS), 0)
        self.assertFalse(b.active)

    def test_no_overflow(self):
        b = Btn()
        lib.kc_btn_press(ctypes.byref(b))
        for _ in range(3000):
            lib.kc_btn_poll(ctypes.byref(b), True, POLL_MS)
        self.assertGreater(b.held_ms, 60000)
        self.assertEqual(lib.kc_btn_poll(ctypes.byref(b), False, POLL_MS), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
