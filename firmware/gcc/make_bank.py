#!/usr/bin/env python3
"""Wrap a firmware .bin as a bootable SUOTA image-bank for this tag.

Reuses ESL-213's tools/mksuota.py for the 64-byte header (synthesised, never
copied: the OTP bootloader reads only signature, validflag, imageid,
code_size, CRC and encryption) and for the bootloader's bank-choice rule.

Reads the tag's current flash (a fresh dump) to find the product header and the
other bank, then picks an image id that makes the bootloader choose OUR bank
while leaving the other bank untouched as the fallback.

Usage: make_bank.py <firmware.bin> <tag dump.bin> <out bank.bin> [--bank 1|2]
Prints the flash address to write <out> to.
"""
import argparse
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "vendor", "DA14585-ESL-213", "tools"))
import mksuota  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("firmware")
ap.add_argument("dump")
ap.add_argument("out")
ap.add_argument("--bank", type=int, choices=(1, 2), default=2,
                help="bank to write (default 2: keep bank 1 as fallback)")
a = ap.parse_args()

payload = open(a.firmware, "rb").read()
flash = open(a.dump, "rb").read()
_, off1, off2 = mksuota.find_product_header(flash)
ours, other = (off1, off2) if a.bank == 1 else (off2, off1)
room = (max(off1, off2) - min(off1, off2)) if ours < other else (0x38000 - ours)


def bank_info(off):
    h = flash[off:off + 64]
    size, crc = struct.unpack_from("<II", h, 4)
    ok = (h[0:2] == mksuota.IMG_SIG and h[2] == mksuota.VALID and 0 < size < 0x20000
          and zlib.crc32(flash[off + 64:off + 64 + size]) & 0xFFFFFFFF == crc)
    return h[3], ok


other_id, other_ok = bank_info(other)
# Smallest id the bootloader prefers over the other bank, whichever bank is 1.
for imageid in range(256):
    id1, id2 = (imageid, other_id) if a.bank == 1 else (other_id, imageid)
    if mksuota.bootloader_picks(id1, id2) == a.bank and imageid != other_id:
        break
else:
    sys.exit("no image id beats the other bank")

if mksuota.HDR_LEN + len(payload) > room:
    sys.exit(f"image {mksuota.HDR_LEN + len(payload)} B does not fit the {room} B bank")

blob = mksuota.build_header(payload, imageid) + payload
open(a.out, "wb").write(blob)
print(f"bank {a.bank} at 0x{ours:06x}: image id {imageid}, {len(payload)} B payload, "
      f"crc 0x{zlib.crc32(payload) & 0xFFFFFFFF:08x}, {room - len(blob)} B spare")
print(f"other bank at 0x{other:06x}: id {other_id}, "
      f"{'valid - the fallback if ours fails its CRC' if other_ok else 'NOT bootable: no fallback!'}")
print(f"write: sflash.py write --addr 0x{ours:x} ... {a.out}")
