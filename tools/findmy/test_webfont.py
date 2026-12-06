#!/usr/bin/env python3
"""Checks for the phone page's pixel fonts (docs/fonts/*.kcbf, made by
tools/make_webfont.py).

- every file parses, has every size 8-40 and every Vietnamese letter;
- at small sizes the holes in "e", "a", "o", "ê", "ơ" stay open (the problem
  that started this: an "e" drawn as a black blob);
- thin weights keep letters in one piece (no broken strokes).

Run:  python3 -I tools/findmy/test_webfont.py
"""
import os
import struct
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = os.path.abspath(os.path.join(HERE, "..", "..", "docs", "fonts"))
WEIGHTS = ("regular", "semibold", "bold", "extrabold")
VIET = ("ĂăÂâĐđÊêÔôƠơƯưĨĩŨũ"
        + "".join(chr(c) for c in range(0x1EA0, 0x1EFA)))


# Same rule as STEP_DOWN / weightAt in docs/index.html.
STEP_DOWN = {"extrabold": (14, "bold"), "bold": (9, "semibold"), "regular": (9, "semibold")}


def weight_at(weight, px):
    while weight in STEP_DOWN and px < STEP_DOWN[weight][0]:
        weight = STEP_DOWN[weight][1]
    return weight


def load(weight):
    data = open(os.path.join(FONTS, f"noto-sans-{weight}.kcbf"), "rb").read()
    assert data[:4] == b"KCBF" and data[4] == 1, "bad header"
    sizes, o = {}, 6
    for _ in range(data[5]):
        px, asc, desc, n = struct.unpack_from("<BBBH", data, o)
        o += 5
        glyphs = {}
        for _ in range(n):
            cp = int.from_bytes(data[o:o + 3], "little")
            w, h, left, top, adv = struct.unpack_from("<BBbbB", data, o + 3)
            o += 8
            ln = (w * h + 7) // 8
            bits = data[o:o + ln]
            o += ln
            px_on = [[bool(bits[(r * w + c) >> 3] & (0x80 >> ((r * w + c) & 7))) for c in range(w)]
                     for r in range(h)]
            glyphs[chr(cp)] = (w, h, left, top, adv, px_on)
        sizes[px] = (asc, desc, glyphs)
    assert o == len(data), "trailing bytes"
    return sizes


def holes(pix):
    """White pixels not reachable from outside the glyph box (enclosed)."""
    h, w = len(pix), len(pix[0]) if pix else 0
    seen = set()
    stack = [(r, c) for r in range(-1, h + 1) for c in (-1, w)] + [(r, c) for c in range(-1, w + 1) for r in (-1, h)]
    while stack:
        r, c = stack.pop()
        if (r, c) in seen or r < -1 or c < -1 or r > h or c > w:
            continue
        if 0 <= r < h and 0 <= c < w and pix[r][c]:
            continue
        seen.add((r, c))
        stack += [(r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)]
    return sum(1 for r in range(h) for c in range(w) if not pix[r][c] and (r, c) not in seen)


def pieces(pix):
    """Separate black parts (touching corners count as joined)."""
    h, w = len(pix), len(pix[0]) if pix else 0
    seen, n = set(), 0
    for r0 in range(h):
        for c0 in range(w):
            if not pix[r0][c0] or (r0, c0) in seen:
                continue
            n += 1
            stack = [(r0, c0)]
            while stack:
                r, c = stack.pop()
                if (r, c) in seen or not (0 <= r < h and 0 <= c < w) or not pix[r][c]:
                    continue
                seen.add((r, c))
                stack += [(r + i, c + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
    return n


class WebFont(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fonts = {w: load(w) for w in WEIGHTS}

    def test_sizes_and_letters(self):
        for w, sizes in self.fonts.items():
            self.assertEqual(sorted(sizes), list(range(8, 41)), w)
            for px, (_, _, glyphs) in sizes.items():
                for ch in VIET + "AZaz09 .,:-()+@/":
                    self.assertIn(ch, glyphs, f"{w} {px}px {ch!r}")
                self.assertGreater(glyphs[" "][4], 0)

    def test_holes_stay_open(self):
        """Per menu choice, with the page's step-down rule (weightAt in
        docs/index.html): every size the page can use keeps its holes."""
        for choice in WEIGHTS:
            for px in range(8, 41):
                w = weight_at(choice, px)
                for ch in "eaoêơ":
                    pix = self.fonts[w][px][2][ch][5]
                    self.assertGreater(holes(pix), 0, f"{choice}->{w} {px}px {ch!r} has no open hole")

    def test_strokes_stay_whole(self):
        """Thin weights must not break letters apart (the other way text goes
        wrong): one-piece letters stay one piece at every size the page uses."""
        for choice in WEIGHTS:
            for px in range(8, 41):
                w = weight_at(choice, px)
                for ch in "acehmnosuvwxzACEGHMNOSUW0235689":
                    pix = self.fonts[w][px][2][ch][5]
                    self.assertEqual(pieces(pix), 1, f"{choice}->{w} {px}px {ch!r} is broken")

    def test_step_down_needed(self):
        """Without the step-down the heavy weights do close holes: keep the
        rule in sync with the fonts (if this fails, the rule may be relaxed)."""
        self.assertEqual(holes(self.fonts["extrabold"][10][2]["e"][5]), 0)
        self.assertEqual(holes(self.fonts["bold"][8][2]["a"][5]), 0)
        self.assertGreater(pieces(self.fonts["regular"][8][2]["w"][5]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
