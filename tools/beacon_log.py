#!/usr/bin/env python3
"""Log Find My (OpenHaystack) advertisements and their signal strength (RSSI).

  tools/.venv/bin/python tools/beacon_log.py                 # until Ctrl+C
  tools/.venv/bin/python tools/beacon_log.py --minutes 10 --every 30
  tools/.venv/bin/python tools/beacon_log.py --only esp32

Devices are found from PUBLIC keys only (private keys are never read):
  keys/<name>/<name>_flash.bin   key blob written to the e-paper keychain
  keys/<name>/<name>.advkey      one base64 advertisement key per line (any
                                 OpenHaystack node, e.g. an ESP32)
  --adv-key LABEL=BASE64         extra key on the command line (repeatable)
The device label is the folder name (or LABEL).

Every packet heard is printed and written to a CSV in logs/ (git-ignored: it
contains the devices' addresses).

Columns: time, seconds since start, device, mode, key index, RSSI (dBm), gap
since the previous packet of that device and mode (s), payload check.
  mode  findmy       Find My packet (Apple 0x004C, type 0x12)
        connectable  anything else from that address (the keychain's first
                     60 s after power-up, drawing mode)
  check ok           Find My payload matches the key; "MISMATCH" otherwise

Note: the PC does not hear every packet (its radio also scans other channels and
pauses), so gaps are often a multiple of the real interval. The summary's
"shortest gap" is the best estimate of the real interval.
"""
import argparse
import asyncio
import base64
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


def load_blob(path):
    """Keychain key blob: 'FMK1', u16 count, u16 key_len, u32 crc, u32 pad, keys."""
    blob = open(path, "rb").read()
    magic, count, klen = blob[:4], *struct.unpack_from("<HH", blob, 4)
    if magic != b"FMK1" or klen != 28 or len(blob) < 16 + count * klen:
        sys.exit(f"{path}: not a Find My key blob")
    return [blob[16 + i * 28:16 + (i + 1) * 28] for i in range(count)]


def parse_adv_key(text, where):
    try:
        k = base64.b64decode(text.strip(), validate=True)
    except ValueError:
        sys.exit(f"{where}: not base64")
    if len(k) != 28:
        sys.exit(f"{where}: an advertisement key is 28 bytes, this is {len(k)}")
    return k


def load_advkey_file(path):
    return [parse_adv_key(line, path) for line in open(path) if line.strip() and not line.startswith("#")]


def key_address(key):
    """Random static address derived from a key (as the keychain and ESP32 firmware do)."""
    b = [key[0] | 0xC0] + list(key[1:6])
    return ":".join(f"{x:02X}" for x in b)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keys", action="append", default=[],
                    help="key blob (*_flash.bin) or *.advkey file; default: all in keys/*/")
    ap.add_argument("--adv-key", action="append", default=[], metavar="LABEL=BASE64",
                    help="advertisement key to watch")
    ap.add_argument("--only", action="append", default=[], metavar="LABEL", help="watch only these devices")
    ap.add_argument("--minutes", type=float, default=0, help="stop after this long (0 = until Ctrl+C)")
    ap.add_argument("--every", type=float, default=60, help="print a summary every N seconds")
    ap.add_argument("--quiet", action="store_true", help="summaries only, no line per packet")
    a = ap.parse_args()

    sources = a.keys or sorted(glob.glob(os.path.join(ROOT, "keys", "*", "*_flash.bin"))
                               + glob.glob(os.path.join(ROOT, "keys", "*", "*.advkey")))
    devices = {}                                   # label -> [keys]
    for path in sources:
        label = os.path.basename(os.path.dirname(os.path.abspath(path)))
        keys = load_advkey_file(path) if path.endswith(".advkey") else load_blob(path)
        devices.setdefault(label, []).extend(keys)
    for item in a.adv_key:
        label, _, b64 = item.partition("=")
        if not b64:
            sys.exit("--adv-key needs LABEL=BASE64")
        devices.setdefault(label, []).append(parse_adv_key(b64, f"--adv-key {label}"))
    if a.only:
        devices = {k: v for k, v in devices.items() if k in a.only}
    if not devices:
        sys.exit("no keys to watch (see --help)")

    by_addr = {}
    for label, keys in devices.items():
        for i, k in enumerate(keys):
            by_addr[key_address(k)] = (label, i, k)

    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    out = os.path.join(ROOT, "logs", f"beacon-{dt.datetime.now():%Y%m%d-%H%M%S}.csv")
    f = open(out, "w", newline="")
    w = csv.writer(f)
    w.writerow(["time", "t_s", "device", "mode", "key", "rssi_dbm", "gap_s", "check"])
    print("watching: " + ", ".join(f"{d} ({len(k)} key{'s' if len(k) > 1 else ''})" for d, k in devices.items())
          + f"; log: {os.path.relpath(out, ROOT)}")

    width = max(len(d) for d in devices)
    t0 = time.monotonic()
    last = {}                     # (device, mode) -> time of previous packet
    window = []                   # (device, mode, rssi, gap) since the last summary
    totals = {}                   # (device, mode) -> count
    mismatches = 0

    def on_adv(dev, adv):
        nonlocal mismatches
        hit = by_addr.get(dev.address.upper())
        if not hit:
            return
        label, idx, key = hit
        now = time.monotonic()
        md = adv.manufacturer_data.get(APPLE)
        if md and len(md) >= 2 and md[0] == 0x12:
            mode = "findmy"
            ok = len(md) >= 27 and md[3:25] == key[6:28] and (md[25] & 0x03) == key[0] >> 6
            check = "ok" if ok else "MISMATCH"
            mismatches += 0 if ok else 1
        else:
            mode, check = "connectable", (adv.local_name or "")
        gap = now - last[(label, mode)] if (label, mode) in last else None
        last[(label, mode)] = now
        totals[(label, mode)] = totals.get((label, mode), 0) + 1
        window.append((label, mode, adv.rssi, gap))
        stamp = dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        w.writerow([stamp, f"{now - t0:.3f}", label, mode, idx, adv.rssi,
                    "" if gap is None else f"{gap:.3f}", check])
        f.flush()
        if not a.quiet:
            g = "" if gap is None else f"  gap {gap:5.2f} s"
            print(f"{stamp}  {label:<{width}}  {mode:<11}  RSSI {adv.rssi:4d} dBm{g}  {check}")

    def summary():
        el = time.monotonic() - t0
        for label in devices:
            for mode in ("findmy", "connectable"):
                rows = [r for r in window if r[0] == label and r[1] == mode]
                if not rows:
                    continue
                rssi = [r[2] for r in rows]
                gaps = [r[3] for r in rows if r[3] is not None]
                gtxt = f", gap median {statistics.median(gaps):.2f} s / shortest {min(gaps):.2f} s" if gaps else ""
                print(f"--- {el:6.0f} s  {label} {mode}: {len(rows)} packets, RSSI avg {statistics.mean(rssi):.0f} "
                      f"(min {min(rssi)}, max {max(rssi)}) dBm{gtxt}")
            if not any(r[0] == label for r in window):
                print(f"--- {el:6.0f} s  {label}: nothing heard")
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
            parts = [f"{d} {m}: {n}" for (d, m), n in sorted(totals.items())]
            print(f"total: {', '.join(parts) or 'nothing'}; {mismatches} mismatched; log {os.path.relpath(out, ROOT)}")

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
