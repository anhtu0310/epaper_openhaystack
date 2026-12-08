#!/usr/bin/env python3
"""Make the over-the-air update file (.img) from a firmware .bin.

The .img is exactly what a SUOTA sender transmits and what the tag's receiver
writes into a slot: the 64-byte image header followed by the firmware. The
header comes from ESL-213's mksuota.build_header() (the same one make_bank.py
uses), so an image sent over the air and one written over SWD are identical
apart from the image id, which the receiver assigns itself.

Unlike make_bank.py this needs no flash dump: the receiver picks the slot.

Usage: make_ota.py <firmware.bin> <out dir>   -> <out dir>/keychain-<x.y>.img
Prints the file name, size, CRC and the version found inside.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "vendor", "DA14585-ESL-213", "tools"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import mksuota  # noqa: E402
import kc_ota   # noqa: E402

if len(sys.argv) != 3:
    sys.exit(__doc__)
payload = open(sys.argv[1], "rb").read()
img = mksuota.build_header(payload, 1) + payload
try:
    info = kc_ota.parse_image(img)
except kc_ota.OtaError as e:
    sys.exit(f"make_ota: {e}")
if not info["compat"]:
    sys.exit("make_ota: no HEMA-COMPAT- identity in the firmware")

out = os.path.join(sys.argv[2], f"keychain-{info['version']}.img")
open(out, "wb").write(img)
print(f"{out}: {len(img)} bytes (firmware {info['size']}, room for {kc_ota.MAX_CODE}), "
      f"crc 0x{info['crc']:08x}, kc {info['version']} built {info['built']}, "
      f"identity '{info['compat']}'")
