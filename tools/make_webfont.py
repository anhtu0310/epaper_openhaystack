#!/usr/bin/env python3
"""Make the pixel ("bitmap") fonts the phone page uses for text on the tag.

Why: a browser draws text with grey, smoothed edges. The tag can only show
black or white, so turning that grey into black/white either fills small
holes ("e" becomes a blob) or breaks thin strokes. Here every letter is drawn
once, at each exact pixel size, by FreeType with its auto-hinter (which snaps
strokes onto the pixel grid), and cut to black/white at 38 % ink. The page
then copies these exact pixels, so text looks the same on every phone and on
the tag.

Method taken from CrossPoint Reader (MIT licence), whose e-ink fonts are made
the same way:
  https://github.com/crosspoint-reader/crosspoint-reader
  lib/EpdFont/scripts/fontconvert.py (FT_LOAD_FORCE_AUTOHINT, 1-bit cut at 6/15)
Differences: whole-pixel (hinted) advances, which gave more even letter gaps
at 10-13 px in our tests; output is a small binary file for the browser.

Font: Noto Sans (SIL Open Font License 1.1, no reserved font name), version
2.015, the copies in CrossPoint's lib/EpdFont/builtinFonts/source/NotoSans/
(commit 68d2bc0), also on https://github.com/notofonts/latin-greek-cyrillic.
sha256 of the files used:
  NotoSans-Regular.ttf   fe8c022f48d8dd29f17b744d16f9346f4357e16f7d4f7be58b000ae7c291b614
  NotoSans-SemiBold.ttf  f392c1b0ca7861be781481fb661b337370c3261e1f9e5613be21a8ac4f068495
  NotoSans-Bold.ttf      13a813c49624ae3ba3c5c6e72c5ebffc4b9e1e6ea32f421c04069b037c6ad431
  NotoSans-ExtraBold.ttf d68a0c2644d859f6555ffd75141f3ac27f37811fdad92bce029b0e723ee21b81

Run (needs: pip install freetype-py):
  tools/.venv/bin/python tools/make_webfont.py <dir with the four .ttf> docs/fonts

File format (.kcbf, little-endian), read by docs/index.html (loadBitFont):
  "KCBF" u8 version=1 u8 nSizes
  per size: u8 px, u8 ascent, u8 descent, u16 nGlyphs
    per glyph: u24 codepoint, u8 w, u8 h, i8 left, i8 top, u8 advance,
               ceil(w*h/8) bytes: pixels row by row, MSB first, 1 = ink
  left/top: from the pen position on the baseline to the bitmap's top-left
  (top counts upwards), as FreeType gives them.
"""
import os
import struct
import sys

import freetype

WEIGHTS = {"regular": "NotoSans-Regular.ttf", "semibold": "NotoSans-SemiBold.ttf", "bold": "NotoSans-Bold.ttf",
           "extrabold": "NotoSans-ExtraBold.ttf"}
SIZES = range(8, 41)           # pixel sizes the page may ask for
CUT = 6 / 15                   # CrossPoint's 1-bit cut: 6 of 15 grey levels

# Characters: ASCII, Latin-1, the whole Vietnamese alphabet, a few symbols.
CHARS = (list(range(0x20, 0x7F)) + list(range(0xA0, 0x100))
         + [0x102, 0x103, 0x110, 0x111, 0x128, 0x129, 0x168, 0x169,
            0x1A0, 0x1A1, 0x1AF, 0x1B0]
         + list(range(0x1EA0, 0x1EFA))
         + [0x2013, 0x2014, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2026,
            0x20AB, 0x20AC, 0x2116, 0x2122])


def glyph_bits(bm):
    """FreeType 8-bit grey bitmap -> packed 1-bit, row by row."""
    out, acc, n = bytearray(), 0, 0
    buf, pitch, cut = bm.buffer, bm.pitch, CUT * 255   # .buffer copies: read once
    for r in range(bm.rows):
        for c in range(bm.width):
            acc = (acc << 1) | (1 if buf[r * pitch + c] >= cut else 0)
            n += 1
            if n == 8:
                out.append(acc)
                acc, n = 0, 0
    if n:
        out.append(acc << (8 - n))
    return bytes(out)


def build(ttf):
    face = freetype.Face(ttf)
    missing = [c for c in CHARS if not face.get_char_index(c)]
    if missing:
        sys.exit(f"{ttf}: missing {', '.join(f'U+{c:04X}' for c in missing)}")
    out = bytearray(b"KCBF") + bytes([1, len(SIZES)])
    for px in SIZES:
        face.set_pixel_sizes(0, px)
        asc, desc = face.size.ascender >> 6, -(face.size.descender >> 6)
        out += struct.pack("<BBBH", px, asc, desc, len(CHARS))
        for cp in CHARS:
            face.load_char(cp, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_FORCE_AUTOHINT)
            g = face.glyph
            bm = g.bitmap
            adv = (g.advance.x + 32) >> 6
            if bm.width > 255 or bm.rows > 255 or adv > 255:
                sys.exit(f"U+{cp:04X} at {px}px too big")
            out += cp.to_bytes(3, "little")
            out += struct.pack("<BBbbB", bm.width, bm.rows, g.bitmap_left, g.bitmap_top, adv)
            out += glyph_bits(bm)
    return bytes(out)


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src, dst = sys.argv[1], sys.argv[2]
    os.makedirs(dst, exist_ok=True)
    for name, file in WEIGHTS.items():
        data = build(os.path.join(src, file))
        path = os.path.join(dst, f"noto-sans-{name}.kcbf")
        with open(path, "wb") as f:
            f.write(data)
        print(f"{path}: {len(data)} bytes, {len(CHARS)} characters x {len(SIZES)} sizes")


if __name__ == "__main__":
    main()
