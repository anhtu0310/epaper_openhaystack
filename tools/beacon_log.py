#!/usr/bin/env python3
"""Log the keychain's Bluetooth advertisements and their signal strength (RSSI).

  tools/.venv/bin/python tools/beacon_log.py                 # until Ctrl+C
  tools/.venv/bin/python tools/beacon_log.py --minutes 10 --every 30

Finds the tag from the PUBLIC key blob written to it (keys/*/*_flash.bin), so the
private key is never read. Every packet heard is printed and written to a CSV in
logs/ (git-ignored: it contains the tag's address).

Columns: time, seconds since start, mode, key index, RSSI (dBm), gap since the
previous packet (s), payload check.
  mode  findmy       Find My packet (Apple 0x004C, type 0x12)
        connectable  normal advertising (first 60 s after power-up, drawing mode)
  check ok           Find My payload matches the key; "MISMATCH" otherwise

Note: the PC does not hear every packet (its radio also scans other channels and
pauses), so gaps are often a multiple of the tag's real 2 s interval. The
summary's "shortest gap" is the best estimate of the real interval.
"""
import argparse
import asyncio
import csv
import datetime as dt
import glob
import os
import statistics
import struct
import sys
import time

from bleak import BleakScanner

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPLE = 0x004C


def load_keys(path):
    """Public key blob: 'FMK1', u16 count, u16 key_len, u32 crc, u32 pad, keys."""
    blob = open(path, "rb").read()
    magic, count, klen = blob[:4], *struct.unpack_from("<HH", blob, 4)
    if magic != b"FMK1" or klen != 28 or len(blob) < 16 + count * klen:
        sys.exit(f"{path}: not a Find My key blob")
    return [blob[16 + i * 28:16 + (i + 1) * 28] for i in range(count)]


def key_address(key):
    """Random static address the firmware derives from a key (findmy_make_addr)."""
    b = [key[0] | 0xC0] + list(key[1:6])
    return ":".join(f"{x:02X}" for x in b)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keys", help="public key blob (default: the only keys/*/*_flash.bin)")
    ap.add_argument("--minutes", type=float, default=0, help="stop after this long (0 = until Ctrl+C)")
    ap.add_argument("--every", type=float, default=60, help="print a summary every N seconds")
    ap.add_argument("--quiet", action="store_true", help="summaries only, no line per packet")
    a = ap.parse_args()

    path = a.keys
    if not path:
        found = sorted(glob.glob(os.path.join(ROOT, "keys", "*", "*_flash.bin")))
        if len(found) != 1:
            sys.exit(f"found {len(found)} key blobs; pick one with --keys")
        path = found[0]
    keys = load_keys(path)
    by_addr = {key_address(k): (i, k) for i, k in enumerate(keys)}

    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    out = os.path.join(ROOT, "logs", f"beacon-{dt.datetime.now():%Y%m%d-%H%M%S}.csv")
    f = open(out, "w", newline="")
    w = csv.writer(f)
    w.writerow(["time", "t_s", "mode", "key", "rssi_dbm", "gap_s", "check"])
    print(f"watching {len(keys)} key(s) from {os.path.relpath(path, ROOT)}; log: {os.path.relpath(out, ROOT)}")

    t0 = time.monotonic()
    last = {}                     # mode -> time of previous packet
    window = []                   # (mode, rssi, gap) since the last summary
    total = {"findmy": 0, "connectable": 0, "MISMATCH": 0}

    def on_adv(dev, adv):
        hit = by_addr.get(dev.address.upper())
        if not hit:
            return
        idx, key = hit
        now = time.monotonic()
        md = adv.manufacturer_data.get(APPLE)
        if md and len(md) >= 2 and md[0] == 0x12:
            mode = "findmy"
            ok = len(md) >= 27 and md[3:25] == key[6:28] and md[25] == key[0] >> 6
            check = "ok" if ok else "MISMATCH"
            if not ok:
                total["MISMATCH"] += 1
        else:
            mode, check = "connectable", (adv.local_name or "")
        gap = now - last[mode] if mode in last else None
        last[mode] = now
        total[mode] += 1
        window.append((mode, adv.rssi, gap))
        stamp = dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        w.writerow([stamp, f"{now - t0:.3f}", mode, idx, adv.rssi, "" if gap is None else f"{gap:.3f}", check])
        f.flush()
        if not a.quiet:
            g = "" if gap is None else f"  gap {gap:5.2f} s"
            print(f"{stamp}  {mode:<11}  RSSI {adv.rssi:4d} dBm{g}  {check}")

    def summary():
        el = time.monotonic() - t0
        for mode in ("findmy", "connectable"):
            rows = [r for r in window if r[0] == mode]
            if not rows:
                continue
            rssi = [r[1] for r in rows]
            gaps = [r[2] for r in rows if r[2] is not None]
            gtxt = f", gap median {statistics.median(gaps):.2f} s / shortest {min(gaps):.2f} s" if gaps else ""
            print(f"--- {el:6.0f} s  {mode}: {len(rows)} packets, RSSI avg {statistics.mean(rssi):.0f} "
                  f"(min {min(rssi)}, max {max(rssi)}) dBm{gtxt}")
        if not window:
            print(f"--- {el:6.0f} s  nothing heard from the tag")
        window.clear()

    async def run():
        # DuplicateData=True: report every packet, not only changed ones.
        scanner = BleakScanner(on_adv, bluez={"filters": {"DuplicateData": True}})
        await scanner.start()
        try:
            end = t0 + a.minutes * 60 if a.minutes else None
            next_sum = time.monotonic() + a.every
            while end is None or time.monotonic() < end:
                await asyncio.sleep(0.5)
                if time.monotonic() >= next_sum:
                    summary()
                    next_sum += a.every
        finally:
            await scanner.stop()
            if window:
                summary()
            f.close()
            print(f"total: {total['findmy']} Find My, {total['connectable']} connectable, "
                  f"{total['MISMATCH']} mismatched; log {os.path.relpath(out, ROOT)}")

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
