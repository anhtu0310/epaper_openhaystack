#!/usr/bin/env python3
"""Talk to the keychain tag over Bluetooth from a PC (bench tool).

The tag must be connectable: within 60 s of power-up, or in drawing mode
(long press). Uses bleak:  tools/.venv/bin/python tools/keychain_ble.py ...

  keychain_ble.py [--name Tag-XXXXXX] [--password PW] "step" ["step" ...]
  steps: status | upload <slot> <image|test> | show <slot> | next |
         delete <slot> | statusscreen | slide <hours> | elder <0|1> <mask> |
         home <0 normal|1 elder> <slot 0-15, or none> |
         setpw <new password, or - to remove> | raw <command> |
         ota <file.img> [force]   (firmware update; must be the last step)
  A connection ends the tag's connectable window: run every step in one call.
  "ota" sends a file made by `make -C firmware/gcc ota` (see tools/kc_ota.py),
  restarts the tag, then reconnects in its 60 s start-up window to check the
  version it now runs. "force" skips the compatibility-identity check.
  With --password the tool logs in (AUTH) before the first step; the
  password can also come from the KC_PASSWORD environment variable.

Same protocol as the phone page (docs/index.html):
  image   : epd_buf_size bytes to the image characteristic, 20 per write;
            native panel layout, row-major, MSB first, 1 = white
  command : "PAGE_SAVE(n)" etc. to the command characteristic
  status  : bytes 10-13 geometry, 20-25 keychain (slots, current, mask,
            result, flags), 26-63 format 5 (battery, settings, RSSI, nonce),
            64-65 home page normal/elder (firmware 2.1, 255 = none);
            see notes/TECHNICAL-NOTES.md section 18
  password: key = PBKDF2-HMAC-SHA256(password, "epaper-keychain/v1", 100000)[:16]
            AUTH(hex(HMAC-SHA256(key, "AUTH" + nonce)[:16]))
            SETPW(hex(newkey XOR HMAC-SHA256(key, "WRAP" + nonce)[:16]))
"""
import argparse
import asyncio
import hashlib
import hmac
import os
import sys
import time

from bleak import BleakClient, BleakScanner

import kc_ota

CMD_SERVICE = "677fb260-1fc0-42c5-ab6e-e64e0c591714"
CMD_CHAR = "c0339b97-4239-4aea-a775-988f9c4d2548"
STATUS_CHAR = "f2edaa0b-ce5d-4897-ab67-d6f7a3cc453a"
IMG_CHAR = "855c0ea3-ae40-4bab-8a7a-52d86e9a5a2b"
RESULTS = {0: "ok", 1: "bad slot", 2: "bad size", 3: "flash error", 4: "empty slot",
           5: "no uploaded image", 6: "busy", 7: "password needed / wrong", 8: "bad argument",
           0xFE: "pending", 0xFF: "-"}
STATUS_PAGE = 0xFE
SALT, ROUNDS = b"epaper-keychain/v1", 100000


def password_key(pw):
    """16-byte key from a password; all zero for "no password"."""
    if not pw:
        return bytes(16)
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), SALT, ROUNDS, 16)


def mac(key, label, nonce):
    return hmac.new(key, label + nonce, hashlib.sha256).digest()[:16]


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
        if st[21] == STATUS_PAGE:
            d["current"] = "status screen"
    if len(st) >= 64 and st[0] >= 5:
        f = st[29]
        d.update(battery_mv=int.from_bytes(st[26:28], "little"), battery_pct=st[28],
                 password_set=bool(f & 1), logged_in=bool(f & 2), elder=bool(f & 4),
                 slide_hours=int.from_bytes(st[30:32], "little"),
                 elder_pages=[i for i in range(16) if int.from_bytes(st[32:34], "little") >> i & 1],
                 rssi=None if st[34] == 0x7F else int.from_bytes(st[34:35], "little", signed=True),
                 fw=f"{st[35] >> 4}.{st[35] & 15}", uptime_h=int.from_bytes(st[36:38], "little"),
                 findmy_ms=int.from_bytes(st[38:40], "little"),
                 sleeps=int.from_bytes(st[40:44], "little"),
                 presses=(int.from_bytes(st[44:46], "little"), int.from_bytes(st[46:48], "little")),
                 temp_c=None if st[14] == 0x80 else int.from_bytes(st[14:15], "little", signed=True))
        d["_nonce"] = bytes(st[48:64])
        if len(st) >= 66:
            d["home"] = {m: (None if st[64 + k] == 0xFF else st[64 + k])
                         for k, m in enumerate(("normal", "elder"))}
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


async def read_status(c):
    return decode(await c.read_gatt_char(STATUS_CHAR))


async def login(c, password):
    st = await read_status(c)
    if "_nonce" not in st:
        sys.exit("this tag's firmware has no password support (status format < 5)")
    if not st["password_set"]:
        print("  (no password set on the tag; logged in already)")
        return password_key("")
    key = password_key(password)
    await c.write_gatt_char(CMD_CHAR, f"AUTH({mac(key, b'AUTH', st['_nonce']).hex()})".encode(),
                            response=True)
    await asyncio.sleep(0.2)
    st = await read_status(c)
    if not st["logged_in"]:
        sys.exit("wrong password")
    print("  logged in")
    return key


class BleakLink:
    """kc_ota's link over a bleak connection."""

    def __init__(self, c):
        self.c, self.q = c, asyncio.Queue()

    async def start(self):
        await self.c.start_notify(kc_ota.STATUS, lambda _s, d: self.q.put_nowait(d[0]))

    async def write(self, uuid, data, response):
        await self.c.write_gatt_char(uuid, data, response=response)

    async def read(self, uuid):
        return bytes(await self.c.read_gatt_char(uuid))

    async def status(self, timeout):
        try:
            return await asyncio.wait_for(self.q.get(), timeout)
        except asyncio.TimeoutError:
            raise kc_ota.OtaError(f"no answer from the tag for {timeout} s") from None


async def ota_step(c, args):
    """Send a firmware image and restart the tag. Returns the image's info."""
    if not args:
        sys.exit("ota needs a file: ota firmware/gcc/build/keychain-x.y.img")
    with open(args[0], "rb") as f:
        img = f.read()
    try:
        info = kc_ota.parse_image(img)
    except kc_ota.OtaError as e:
        sys.exit(f"ota: {args[0]}: {e}")
    st = await read_status(c)
    print(f"  file: kc {info['version']} built {info['built']}, {info['size']} bytes, "
          f"identity '{info['compat']}'; the tag runs {st.get('fw', 'older firmware')}")
    if not st.get("logged_in", True):
        sys.exit("ota: not logged in (give --password)")
    if c.services.get_service(kc_ota.SUOTA_SERVICE) is None:
        sys.exit("ota: this tag's firmware has no update service")
    try:
        rev = bytes(await c.read_gatt_char(kc_ota.FW_REVISION)).rstrip(b"\0").decode()
    except Exception as e:                      # noqa: BLE001 - reported below
        rev = f"unreadable ({e})"
    if rev != info["compat"]:
        if "force" not in args[1:]:
            sys.exit(f"ota: the tag's identity is '{rev}', the file's is '{info['compat']}': "
                     "it may not drive this screen. Add 'force' to send it anyway.")
        print(f"  identity mismatch ('{rev}' vs '{info['compat']}'), sending anyway (force)")
    link = BleakLink(c)
    await link.start()
    t0 = time.monotonic()

    def progress(n, total):
        print(f"\r  {n * 100 // total:3d} %  {n} / {total} bytes", end="", flush=True)

    await kc_ota.send(link, img, progress=progress, log=print)
    print(f"\n  sent in {time.monotonic() - t0:.1f} s; the tag checked it and marked it valid")
    # Firmware 2.0/2.1 repaint when the session ends: let that finish first.
    await wait_result(c, timeout=15)
    print("  restarting the tag ...")
    await kc_ota.reboot(link)
    return info


async def step(c, words, ctx):
    """One step over an open connection. Returns the status after it."""
    cmd, args = words[0], words[1:]
    if cmd == "status":
        return await read_status(c)
    if cmd == "setpw":
        st = await read_status(c)
        new = password_key("" if args[0] == "-" else " ".join(args))
        old = ctx["key"] if st["password_set"] else bytes(16)
        wrapped = bytes(a ^ b for a, b in zip(new, mac(old, b"WRAP", st["_nonce"])))
        await c.write_gatt_char(CMD_CHAR, f"SETPW({wrapped.hex()})".encode(), response=True)
        ctx["key"] = new
    elif cmd == "statusscreen":
        await c.write_gatt_char(CMD_CHAR, b"SHOW_STATUS()", response=True)
    elif cmd == "slide":
        await c.write_gatt_char(CMD_CHAR, f"SLIDE({int(args[0])})".encode(), response=True)
    elif cmd == "elder":
        await c.write_gatt_char(CMD_CHAR, f"ELDER({int(args[0])},{int(args[1], 0)})".encode(),
                                response=True)
    elif cmd == "home":
        slot = 255 if args[1] == "none" else int(args[1])
        await c.write_gatt_char(CMD_CHAR, f"HOME({int(args[0])},{slot})".encode(),
                                response=True)
    elif cmd == "upload":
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
    ap.add_argument("--password", default=os.environ.get("KC_PASSWORD", ""),
                    help="owner password (or set KC_PASSWORD)")
    ap.add_argument("steps", nargs="+",
                    help='one or more steps, each quoted: "status" "upload 3 test" '
                         '"upload 4 photo.jpg" "show 3" "next" "delete 3" "raw PAGE_SHOW(1)"')
    a = ap.parse_args()

    words = [st.split() for st in a.steps]
    if any(w[0] == "ota" for w in words[:-1]):
        sys.exit("ota must be the last step (the tag restarts after it)")
    dev = await find(a.name)
    new = None
    async with BleakClient(dev) as c:       # all steps on one connection
        ctx = {"key": await login(c, a.password)}
        for st, w in zip(a.steps, words):
            print(f"> {st}")
            if w[0] == "ota":
                new = await ota_step(c, w[1:])
                break
            out = await step(c, w, ctx)
            out.pop("_nonce", None)
            print("  ", out)
    if new:
        await asyncio.sleep(6)
        print("checking the version after the restart ...")
        async with BleakClient(await find(dev.address)) as c:
            st = await read_status(c)
        if st.get("fw") == new["version"]:
            print(f"OK: the tag now runs firmware {st['fw']}")
        else:
            sys.exit(f"the tag runs {st.get('fw')}, not {new['version']}: the new slot failed its "
                     "start-up check and the tag fell back to the old firmware")


if __name__ == "__main__":
    asyncio.run(main())
