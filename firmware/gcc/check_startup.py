#!/usr/bin/env python3
"""Check, in the linked ELF, that every startup copy/zero table entry gives a
WORD count matching its region - what CMSIS __cmsis_start (`wlen`) expects.

A byte count here makes startup copy/zero 4x the region (SDK 6.0.24 GCC
ldscript defect, fixed by fix_ldscript.py). Usage: check_startup.py <elf>
"""
import os
import struct
import subprocess
import sys
import tempfile

elf = sys.argv[1]
CROSS = os.environ.get("CROSS", "arm-none-eabi-")

syms = {}
for line in subprocess.run([CROSS + "nm", elf], capture_output=True, text=True, check=True).stdout.splitlines():
    parts = line.split()
    if len(parts) == 3:
        syms[parts[2]] = int(parts[0], 16)


def section(name):
    with tempfile.NamedTemporaryFile(suffix=".bin") as t:
        subprocess.run([CROSS + "objcopy", "-O", "binary", "-j", name, elf, t.name], check=True)
        return open(t.name, "rb").read()


regions = {}   # start address -> (name, size in bytes)
for name, a, b in (("data", "__data_start__", "__data_end__"),
                   ("bss", "__bss_start__", "__bss_end__"),
                   ("ret_data", "__ret_data_start__", "__ret_data_end__"),
                   ("trng", "__trng_buffer_area_zi_start__", "__trng_buffer_area_zi_end__")):
    if a in syms and b in syms:
        regions[syms[a]] = (name, syms[b] - syms[a])

ok = True
copy = section(".copy.table")
zero = section(".zero.table")
entries = [("copy", struct.unpack_from("<III", copy, i)[1:]) for i in range(0, len(copy), 12)]
entries += [("zero", struct.unpack_from("<II", zero, i)) for i in range(0, len(zero), 8)]
for kind, (dest, length) in entries:
    name, size = regions.get(dest, ("?", None))
    if size is None:
        print(f"{kind:4} 0x{dest:08x} len {length}: no known region starts here")
        ok = False
        continue
    words = (size + 3) // 4
    good = length == words
    ok &= good
    print(f"{kind:4} {name:9} 0x{dest:08x} region {size:6} bytes, table says {length:6}"
          f" -> {'OK (words)' if good else 'WRONG'}{'' if good or length != size else ' (a byte count: 4x overrun)'}")
if not entries:
    print("no startup tables found")
    ok = False
print("startup tables:", "all word counts" if ok else "PROBLEM")
sys.exit(0 if ok else 1)
