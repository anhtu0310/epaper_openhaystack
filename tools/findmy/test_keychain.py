#!/usr/bin/env python3
"""Host tests for keychain.c's pure parts: page header, page cycling, button,
settings record, command parser.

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
    _fields_ = [("active", ctypes.c_bool), ("long_sent", ctypes.c_bool), ("held_ms", ctypes.c_uint16),
                ("long_ms", ctypes.c_uint16)]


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
    lib.kc_cycle_next.restype = ctypes.c_uint8
    lib.kc_settings_decode.restype = ctypes.c_bool
    lib.kc_parse_cmd.restype = ctypes.c_int


class Settings(ctypes.Structure):
    _fields_ = [("slide_hours", ctypes.c_uint16), ("elder", ctypes.c_uint8), ("pw_set", ctypes.c_uint8),
                ("elder_mask", ctypes.c_uint16), ("home", ctypes.c_uint8 * 2), ("key", ctypes.c_uint8 * 16)]


class Cmd(ctypes.Structure):
    _fields_ = [("id", ctypes.c_int), ("arg", ctypes.c_uint32 * 2), ("hex", ctypes.c_uint8 * 16)]


# kc_cmd_id_t
NONE, BAD, SAVE, SHOW, DEL, NEXT, STATUS, AUTH, SETPW, SLIDE, ELDER, HOME = range(12)
STATUS_PAGE, NO_PAGE = 0xFE, 0xFF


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


class Cycle(unittest.TestCase):
    def walk(self, mask, with_status, n=6, start=NO_PAGE, home=NO_PAGE):
        seq, cur = [], start
        for _ in range(n):
            cur = lib.kc_cycle_next(mask, cur, with_status, home)
            seq.append(cur)
        return seq

    def test_pages_then_status(self):
        self.assertEqual(self.walk(0b100100, True), [2, 5, STATUS_PAGE, 2, 5, STATUS_PAGE])

    def test_without_status(self):
        self.assertEqual(self.walk(0b100100, False), [2, 5, 2, 5, 2, 5])

    def test_empty(self):
        self.assertEqual(self.walk(0, True, 3), [STATUS_PAGE] * 3)
        self.assertEqual(self.walk(0, False, 2), [NO_PAGE] * 2)

    def test_from_status_and_from_removed_page(self):
        self.assertEqual(lib.kc_cycle_next(1 << 9, STATUS_PAGE, True, NO_PAGE), 9)
        self.assertEqual(lib.kc_cycle_next(1 << 9, 3, True, NO_PAGE), 9)        # page 3 was deleted
        self.assertEqual(lib.kc_cycle_next(1 << 9, 12, True, NO_PAGE), STATUS_PAGE)
        self.assertEqual(lib.kc_cycle_next(1 << 9, 12, False, NO_PAGE), 9)

    def test_home_first_then_round(self):
        # Elder mode: info pages in 2 and 5, contact pages in 12-15, home 12.
        mask = (1 << 2) | (1 << 5) | (0xF << 12)
        self.assertEqual(self.walk(mask, False, 7, home=12), [12, 13, 14, 15, 2, 5, 12])
        self.assertEqual(self.walk(mask, True, 8, home=5), [5, 12, 13, 14, 15, 2, STATUS_PAGE, 5])

    def test_home_not_a_page_means_ascending(self):
        mask = 0b100100
        for home in (NO_PAGE, 0, 3, 15, 200):
            self.assertEqual(self.walk(mask, True, 6, home=home), [2, 5, STATUS_PAGE, 2, 5, STATUS_PAGE])

    def test_home_from_deleted_page(self):
        mask = (1 << 1) | (1 << 9) | (1 << 14)
        self.assertEqual(lib.kc_cycle_next(mask, 11, False, 9), 14)   # after 11, in order from 9
        self.assertEqual(lib.kc_cycle_next(mask, 3, False, 9), 9)     # 3 is the last rank before 9
        self.assertEqual(lib.kc_cycle_next(mask, 3, True, 9), STATUS_PAGE)


class SettingsRecord(unittest.TestCase):
    def test_roundtrip_and_layout(self):
        s = Settings(slide_hours=48, elder=1, pw_set=1, elder_mask=0xF000)
        s.home[0], s.home[1] = 3, 12
        for i in range(16):
            s.key[i] = i * 7
        raw = (ctypes.c_uint8 * 32)()
        lib.kc_settings_encode(ctypes.byref(s), raw)
        b = bytes(raw)
        self.assertEqual(b[:4], b"KS01")
        self.assertEqual(b[4:12], (48).to_bytes(2, "little") + b"\x01\x01" + (0xF000).to_bytes(2, "little") + b"\x03\x0c")
        self.assertEqual(b[12:28], bytes(i * 7 for i in range(16)))
        self.assertEqual(int.from_bytes(b[28:32], "little"), zlib.crc32(b[:28]))
        out = Settings()
        self.assertTrue(lib.kc_settings_decode(raw, ctypes.byref(out)))
        self.assertEqual((out.slide_hours, out.elder, out.pw_set, out.elder_mask), (48, 1, 1, 0xF000))
        self.assertEqual(list(out.home), [3, 12])
        self.assertEqual(bytes(out.key), bytes(s.key))

    def test_erased_and_damaged_give_defaults(self):
        out = Settings(slide_hours=5, pw_set=1)
        self.assertFalse(lib.kc_settings_decode((ctypes.c_uint8 * 32)(*([0xFF] * 32)), ctypes.byref(out)))
        self.assertEqual((out.slide_hours, out.elder, out.pw_set, out.elder_mask), (0, 0, 0, 0))
        s = Settings(slide_hours=3, pw_set=1)
        raw = (ctypes.c_uint8 * 32)()
        lib.kc_settings_encode(ctypes.byref(s), raw)
        raw[13] ^= 1                                   # one key bit flipped
        self.assertFalse(lib.kc_settings_decode(raw, ctypes.byref(out)))
        self.assertEqual(out.pw_set, 0)


    def test_old_record_has_no_home(self):
        """Firmware 2.0 wrote 0xFFFF at +10: it must read as "no home"."""
        s = Settings(slide_hours=2, elder=1, elder_mask=0xF000)
        s.home[0] = s.home[1] = 0xFF
        raw = (ctypes.c_uint8 * 32)()
        lib.kc_settings_encode(ctypes.byref(s), raw)
        self.assertEqual(bytes(raw)[10:12], b"\xff\xff")      # same bytes as 2.0
        out = Settings()
        self.assertTrue(lib.kc_settings_decode(raw, ctypes.byref(out)))
        self.assertEqual(list(out.home), [NO_PAGE, NO_PAGE])
        out = Settings()
        self.assertFalse(lib.kc_settings_decode((ctypes.c_uint8 * 32)(*([0xFF] * 32)), ctypes.byref(out)))
        self.assertEqual(list(out.home), [NO_PAGE, NO_PAGE])     # defaults


class Commands(unittest.TestCase):
    def parse(self, text):
        c = Cmd()
        data = text.encode()
        r = lib.kc_parse_cmd(data, len(data), ctypes.byref(c))
        self.assertEqual(r, c.id)
        return c

    def test_pages(self):
        c = self.parse("PAGE_SAVE(12)")
        self.assertEqual((c.id, c.arg[0]), (SAVE, 12))
        self.assertEqual(self.parse("PAGE_SHOW(0)").id, SHOW)
        self.assertEqual(self.parse("PAGE_DEL(15)\n").id, DEL)
        self.assertEqual(self.parse("PAGE_NEXT()").id, NEXT)
        self.assertEqual(self.parse("SHOW_STATUS()").id, STATUS)

    def test_settings(self):
        c = self.parse("ELDER(1,61440)")
        self.assertEqual((c.id, c.arg[0], c.arg[1]), (ELDER, 1, 61440))
        c = self.parse("ELDER(0, 0)")
        self.assertEqual((c.id, c.arg[0], c.arg[1]), (ELDER, 0, 0))
        c = self.parse("HOME(1,12)")
        self.assertEqual((c.id, c.arg[0], c.arg[1]), (HOME, 1, 12))
        c = self.parse("HOME(0,255)")
        self.assertEqual((c.id, c.arg[0], c.arg[1]), (HOME, 0, 255))
        c = self.parse("SLIDE(168)")
        self.assertEqual((c.id, c.arg[0]), (SLIDE, 168))

    def test_hex(self):
        key = bytes(range(0xA0, 0xB0))
        c = self.parse("AUTH(" + key.hex() + ")")
        self.assertEqual((c.id, bytes(c.hex)), (AUTH, key))
        c = self.parse("SETPW(" + key.hex().upper() + ")")
        self.assertEqual((c.id, bytes(c.hex)), (SETPW, key))

    def test_bad(self):
        for t in ("PAGE_SAVE()", "PAGE_SAVE(x)", "PAGE_SAVE(3", "ELDER(1)", "HOME(1)", "SLIDE(1,2,3)",
                  "AUTH(00)", "AUTH(" + "0" * 31 + "g)", "AUTH(" + "0" * 33 + ")", "SLIDE(99999999999)"):
            self.assertEqual(self.parse(t).id, BAD, t)

    def test_not_ours(self):
        for t in ("TEXT(1,2,'hi')", "CLEAR(1)", "PAGE", "", "AUT(00)"):
            self.assertEqual(self.parse(t).id, NONE, t)


class Button(unittest.TestCase):
    def run_press(self, held_ms):
        """Press for held_ms (polled every POLL_MS), then release. Events in order."""
        b = Btn()
        lib.kc_btn_press(ctypes.byref(b), LONG_MS)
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
        lib.kc_btn_press(ctypes.byref(b), LONG_MS)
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

    def test_elder_threshold(self):
        b = Btn()
        lib.kc_btn_press(ctypes.byref(b), 5000)
        events = []
        for _ in range(int(4900 / POLL_MS)):              # 4.9 s held: nothing yet
            events.append(lib.kc_btn_poll(ctypes.byref(b), True, POLL_MS))
        self.assertEqual(set(events), {0})
        for _ in range(3):
            events.append(lib.kc_btn_poll(ctypes.byref(b), True, POLL_MS))
        self.assertIn(2, events)

    def test_no_overflow(self):
        b = Btn()
        lib.kc_btn_press(ctypes.byref(b), LONG_MS)
        for _ in range(3000):
            lib.kc_btn_poll(ctypes.byref(b), True, POLL_MS)
        self.assertGreater(b.held_ms, 60000)
        self.assertEqual(lib.kc_btn_poll(ctypes.byref(b), False, POLL_MS), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
