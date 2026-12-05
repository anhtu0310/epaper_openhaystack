#!/usr/bin/env python3
"""Talk to the keychain tag over Bluetooth from a PC (bench tool).

The tag must be connectable: within 60 s of power-up, or in drawing mode
(long press). Uses bleak:  tools/.venv/bin/python tools/keychain_ble.py ...

  keychain_ble.py [--name Tag-XXXXXX] "step" ["step" ...]   (one connection)
  steps: status | upload <slot> <image|test> | show <slot> | next |
         delete <slot> | raw <command>
  A connection ends the tag's connectable window: run every step in one call.

Same protocol as the phone page (docs/index.html):
  image   : epd_buf_size bytes to the image characteristic, 20 per write;
            native panel layout, row-major, MSB first, 1 = white
  command : "PAGE_SAVE(n)" etc. to the command characteristic
  status  : bytes 10-13 geometry, 20-25 keychain (slots, current, mask,
            result, flags)
"""
import argparse
import asyncio
import sys

from bleak import BleakClient, BleakScanner

CMD_SERVICE = "677fb260-1fc0-42c5-ab6e-e64e0c591714"
CMD_CHAR = "c0339b97-4239-4aea-a775-988f9c4d2548"
STATUS_CHAR = "f2edaa0b-ce5d-4897-ab67-d6f7a3cc453a"
IMG_CHAR = "855c0ea3-ae40-4bab-8a7a-52d86e9a5a2b"
RESULTS = {0: "ok", 1: "bad slot", 2: "bad size", 3: "flash error", 4: "empty slot",
           5: "no uploaded image", 6: "busy", 0xFE: "pending", 0xFF: "-"}


def decode(st):
    w, h = int.from_bytes(st[10:12], "little"), int.from_bytes(st[12:14], "little")
    d = {"width": w, "height": h, "refreshing": bool(st[17]),
         "poll_count": int.from_bytes(st[18:20], "little")}
    if len(st) >= 26:
        mask = int.from_bytes(st[22:24], "little")
        d.update(slots=st[20], current=None if st[21] == 0xFF else st[21],
                 pages=[i for i in range(16) if mask >> i & 1],
                 result=RESULTS.get(st[24], hex(st[24])),
                 drawing_mode=bool(st[25] & 1), findmy=bool(st[25] & 2), image_shown=bool(st[25] & 4))
    return d


def test_pattern(w, h, label="TEST"):
    """Landscape (h x w) checkerboard border + diagonal, packed natively."""
    lw, lh = h, w                              # landscape as viewed (ROTATE 270)
    on = set()
    for x in range(lw):
        for y in range(lh):
            border = x < 4 or y < 4 or x >= lw - 4 or y >= lh - 4
            check = ((x // 16) + (y // 16)) % 2 == 0 and 20 < x < lw - 20 and 20 < y < lh - 20
            diag = abs(x * lh // lw - y) < 2
            if border or diag or check:
                on.add((x, y))
    return pack(w, h, lambda x, y: (x, y) in on)


def pack(w, h, black):
    """black(x, y) in landscape coords -> native framebuffer (rotation 270:
    native px = y, py = h - 1 - x, as in the firmware's ROTATE(270))."""
    wb = (w + 7) // 8
    fb = bytearray(b"\xff" * (wb * h))
    for x in range(h):
        for y in range(w):
            if black(x, y):
                px, py = y, h - 1 - x
                fb[py * wb + (px >> 3)] &= ~(0x80 >> (px & 7)) & 0xFF
    return bytes(fb)


def image_file(path, w, h):
    from PIL import Image, ImageOps
    img = ImageOps.fit(Image.open(path).convert("L"), (h, w))   # landscape h x w
    bw = img.convert("1")                                       # Floyd-Steinberg
    return pack(w, h, lambda x, y: bw.getpixel((x, y)) == 0)


async def find(name):
    print(f"scanning for {name or 'a tag with the keychain service'} ...")
    def match(d, ad):
        if name and ":" in name:
            return d.address.upper() == name.upper()
        if name:
            return name in (d.name, ad.local_name)
        return CMD_SERVICE in ad.service_uuids
    dev = await BleakScanner.find_device_by_filter(match, timeout=20)
    if not dev:
        sys.exit("not found - is it connectable? (60 s after power-up, or drawing mode)")
    return dev


async def wait_result(c, timeout=30):
    for _ in range(timeout * 5):
        st = decode(await c.read_gatt_char(STATUS_CHAR))
        if st.get("result") not in ("pending",) and not st["refreshing"]:
            return st
        await asyncio.sleep(0.2)
    return st


async def step(c, words):
    """One step over an open connection. Returns the status after it."""
    cmd, args = words[0], words[1:]
    if cmd == "status":
        return decode(await c.read_gatt_char(STATUS_CHAR))
    if cmd == "upload":
        st = decode(await c.read_gatt_char(STATUS_CHAR))
        slot, src = int(args[0]), args[1]
        w, h = st["width"], st["height"]
        fb = test_pattern(w, h) if src == "test" else image_file(src, w, h)
        print(f"  uploading {len(fb)} bytes for {w}x{h} ...")
        for off in range(0, len(fb), 20):
            await c.write_gatt_char(IMG_CHAR, fb[off:off + 20], response=False)
        await asyncio.sleep(0.5)
        st = await wait_result(c)
        print(f"  shown: {st['image_shown']}, refresh poll_count {st['poll_count']}")
        await c.write_gatt_char(CMD_CHAR, f"PAGE_SAVE({slot})".encode(), response=True)
    elif cmd == "show":
        await c.write_gatt_char(CMD_CHAR, f"PAGE_SHOW({int(args[0])})".encode(), response=True)
    elif cmd == "next":
        await c.write_gatt_char(CMD_CHAR, b"PAGE_NEXT()", response=True)
    elif cmd == "delete":
        await c.write_gatt_char(CMD_CHAR, f"PAGE_DEL({int(args[0])})".encode(), response=True)
    elif cmd == "raw":
        await c.write_gatt_char(CMD_CHAR, args[0].encode(), response=True)
    else:
        sys.exit(f"unknown step {cmd}")
    await asyncio.sleep(0.3)
    return await wait_result(c)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", help="device name (Tag-XXXXXX) or address (<key-0 address>)")
    ap.add_argument("steps", nargs="+",
                    help='one or more steps, each quoted: "status" "upload 3 test" '
                         '"upload 4 photo.jpg" "show 3" "next" "delete 3" "raw PAGE_SHOW(1)"')
    a = ap.parse_args()

    dev = await find(a.name)
    async with BleakClient(dev) as c:       # all steps on one connection
        for st in a.steps:
            print(f"> {st}")
            print("  ", await step(c, st.split()))


if __name__ == "__main__":
    asyncio.run(main())
