#!/usr/bin/env python3
"""Host tests for the firmware update over Bluetooth (tools/kc_ota.py,
docs/ota.js, firmware/gcc/make_ota.py).

The pretend tag below follows the Renesas SDK 6.0.24 receiver line by line
(app_suotar.c: app_suotar_read_mem, app_suotar_img_hdlr,
app_read_image_headers, app_flash_write_data with SUOTAR_SPI_DELATE_SECTOR_ERASE,
app_set_image_valid_flag, app_find_old_img, app_get_image_id; app_suotar_task.c:
the PATCH_LEN / PATCH_DATA handlers and the secure lock), over a NOR flash
(erase = 0xFF per 4 KiB sector, program = AND). The tag's start-up program is
modelled by ESL-213's mksuota.bootloader_picks() plus the CRC check it does.

Run:  python3 -I tools/findmy/test_ota.py
"""
import asyncio
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "vendor", "DA14585-ESL-213", "tools"))
import kc_ota as ota  # noqa: E402
import mksuota  # noqa: E402

SECTOR = 4096
SLOT1, SLOT2, PRODUCT = 0x02000, 0x14000, 0x38000
U1O = b"U1-O".ljust(16, b"\0")


def rd(path, mode="rb"):
    with open(path, mode) as f:
        return f.read()


def wr(path, data):
    with open(path, "wb") as f:
        f.write(data)


def payload(version="2.2", compat=b"U1-O", size=57000, seed=1):
    """Firmware-like bytes: noise with the version and identity strings inside."""
    rnd = bytearray((seed * 7919 + i * 104729 >> 3) & 0xFF for i in range(size))
    tag = f"kc {version} Dec  8 2026".encode() + b"\0" + b"HEMA-COMPAT-" + compat + b"\0"
    rnd[1000:1000 + len(tag)] = tag
    return bytes(rnd)


def image(pl, imageid=1):
    return mksuota.build_header(pl, imageid) + pl


def u32(b, off):
    return struct.unpack_from("<I", b, off)[0]


class Flash:
    def __init__(self):
        self.b = bytearray(b"\xff" * 0x80000)

    def erase(self, addr):
        s = addr // SECTOR * SECTOR
        self.b[s:s + SECTOR] = b"\xff" * SECTOR

    def program(self, addr, data):
        for i, v in enumerate(data):
            self.b[addr + i] &= v


def tag_flash(slot1_img, slot2_img):
    f = Flash()
    f.b[PRODUCT:PRODUCT + 12] = b"\x70\x52\x12\x34" + struct.pack("<II", SLOT1, SLOT2)
    for at, img in ((SLOT1, slot1_img), (SLOT2, slot2_img)):
        if img:
            f.b[at:at + len(img)] = img
    return f


def bootloader(f):
    """Which slot the tag starts (1, 2 or None): the valid one, or the newer."""
    ok = []
    for at in (SLOT1, SLOT2):
        h = f.b[at:at + 64]
        size, crc = u32(h, 4), u32(h, 8)
        ok.append(h[0:2] == b"\x70\x51" and h[2] == 0xAA and h[32] == 0 and 0 < size < 0x20000
                  and zlib.crc32(f.b[at + 64:at + 64 + size]) & 0xFFFFFFFF == crc)
    if all(ok):
        return mksuota.bootloader_picks(f.b[SLOT1 + 3], f.b[SLOT2 + 3])
    return 1 if ok[0] else 2 if ok[1] else None


def slot_image(f, slot):
    at = SLOT1 if slot == 1 else SLOT2
    size = u32(f.b, at + 4)
    return bytes(f.b[at:at + 64 + size])


class LinkLost(Exception):
    pass


class FakeTag:
    """The SDK receiver as a link object for kc_ota.send()."""

    def __init__(self, flash, mtu=251, version_check=None, drop_after=None, corrupt_write=None,
                 gpio_ok=0x05060300):
        self.f, self.mtu, self.version_check = flash, mtu, version_check
        self.drop_after, self.corrupt_write, self.gpio_ok = drop_after, corrupt_write, gpio_ok
        self.q, self.mem_dev, self.patch_len, self.buf = [], 0x14, 0, bytearray()
        self.img_idx = self.crc = self.base = self.image_len = 0
        self.lock = self.reboot_requested = False
        self.gpio, self.writes, self.data_writes = 0, 0, 0

    async def read(self, uuid):
        if uuid == ota.SUOTA_MTU:
            return struct.pack("<H", self.mtu)
        if uuid == ota.PATCH_DATA_SIZE:
            return struct.pack("<H", 244)
        raise KeyError(uuid)

    async def status(self, timeout):
        if not self.q:
            raise ota.OtaError("timeout: the tag did not answer")
        return self.q.pop(0)

    async def write(self, uuid, d, response):
        self.writes += 1
        if self.drop_after is not None and self.writes > self.drop_after:
            raise LinkLost("link lost")
        if uuid == ota.MEM_DEV:
            self.mem_dev_write(struct.unpack("<I", d)[0])
        elif uuid == ota.GPIO_MAP:
            self.gpio = struct.unpack("<I", d)[0]
        elif uuid == ota.PATCH_LEN:
            self.patch_len_write(struct.unpack("<H", d)[0])
        elif uuid == ota.PATCH_DATA:
            assert not response, "patch data goes without response"
            assert len(d) <= min(self.mtu - 3, 244), f"{len(d)} B does not fit one ATT write"
            self.data_writes += 1
            if self.corrupt_write == self.data_writes:
                d = bytes([d[0] ^ 0x40]) + d[1:]
            self.patch_data(d)
        else:
            raise KeyError(uuid)

    # app_suotar_task.c
    def patch_len_write(self, n):
        if self.lock:
            self.q.append(0x19)
        elif n == 0:
            self.q.append(0x05)
        elif self.mem_dev < 0x14 and self.mem_dev & 0x10:
            if n > ota.RX_BUFFER:
                self.q.append(0x07)
            else:
                self.patch_len = n

    def patch_data(self, d):
        if self.lock:
            self.q.append(0x19)
            return
        if self.mem_dev >= 0x14:
            self.q.append(0x08)
            return
        if not self.patch_len:
            self.q.append(0x05)
            return
        if len(self.buf) + len(d) > ota.RX_BUFFER:
            self.q.append(0x07)
            return
        self.buf += d
        if len(self.buf) == self.patch_len:
            self.img_hdlr()
        if len(self.buf) > self.patch_len:
            self.q.append(0x05)

    # app_suotar.c
    def mem_dev_write(self, v):
        cmd = v >> 24
        if self.lock and cmd != 0xFD:
            self.q.append(0x19)
            return
        if cmd < 0x14:
            self.mem_dev, base = cmd, v & 0xFFFF
            if cmd in (0x12, 0x13):
                if base > 2:
                    self.q.append(0x11)
                    return
                self.bank = base
        if cmd == 0x13:
            self.q.append(0x10)
            self.buf, self.img_idx, self.patch_len, self.crc = bytearray(), 0, 0, 0
        elif cmd == 0xFF:
            self.mem_dev = 0x14
            self.buf, self.patch_len = bytearray(), 0
            self.q.append(0x03)
        elif cmd == 0xFE:
            if self.crc != 0:
                self.q.append(0x04)
            else:
                self.f.program(self.base + 2, b"\xaa")
                self.lock = True
                self.q.append(0x02)
            self.mem_dev = 0x14
            self.buf, self.patch_len = bytearray(), 0
        elif cmd == 0xFD:
            self.reboot_requested = True
        elif cmd not in (0x12, 0x13):
            self.q.append(0x08)
            self.mem_dev = 0x14

    def flash_write(self, data, addr):      # app_flash_write_data, delayed erase
        if self.gpio != self.gpio_ok:
            return -1                       # wrong pins: nothing answers
        up = addr + len(data)
        if addr % SECTOR == 0:
            for s in range(addr, up, SECTOR):
                self.f.erase(s)
        elif up // SECTOR != addr // SECTOR:
            for s in range(addr // SECTOR * SECTOR + SECTOR, up, SECTOR):
                self.f.erase(s)
        self.f.program(addr, data)
        return 0

    def img_hdlr(self):
        for b in self.buf:
            self.crc ^= b
        status = 0x02
        if self.img_idx == 0:
            ret = self.read_headers(bytes(self.buf))
            if ret:
                status = ret
            else:
                self.img_idx += len(self.buf)
        else:
            n = len(self.buf)
            if self.image_len + 1 >= self.img_idx + n:
                if self.image_len < self.img_idx + n:
                    n = self.image_len - self.img_idx
                if self.flash_write(bytes(self.buf[:n]), self.base + self.img_idx) < 0:
                    status = 0x06
                else:
                    self.img_idx += n
            else:
                status = 0x06
        self.buf = bytearray()
        self.q.append(status)

    def read_headers(self, data):
        if len(data) < 64 or data[0:2] != b"\x70\x51":
            return 0x12
        codesize = u32(data, 4)
        self.image_len = codesize + 64
        ph = self.f.b[PRODUCT:PRODUCT + 12]
        if ph[0:2] != b"\x70\x52":
            return 0x14
        pos = [u32(ph, 4), u32(ph, 8)]
        if not codesize or codesize > pos[1] - pos[0] - 64:
            return 0x13
        inv, ids = [0, 0], [0, 0]
        for i in (0, 1):
            h = self.f.b[pos[i]:pos[i] + 64]
            ids[i] = h[3]
            if h[2] != 0xAA or h[0:2] != b"\x70\x51":
                inv[i], ids[i] = 1, 0
            elif h[12:28] == data[12:28] and h[28:32] == data[28:32]:
                inv[i] = 2
        if inv[0] == 1:
            oldest = 0
        elif inv[1] == 1:
            oldest = 1
        else:
            a, b = ids
            old = 1 if (a == 0xFF and b in (0xFF, 0)) else 2 if (b == 0xFF and a == 0) else 2 if a > b else 1
            oldest = old - 1
        newest = 1 - oldest
        idx = oldest if self.bank in (0,) or self.bank > 2 else self.bank - 1
        if inv[idx] == 2:
            return 0x15
        if self.version_check:
            r = self.version_check(bytes(self.f.b[pos[newest] + 12:pos[newest] + 28]), data[12:28])
            if r:
                return r
        self.base = pos[idx]
        other = 1 - idx
        imageid = (0 if ids[other] == 0xFF else ids[other] + 1) if inv[other] in (0, 2) else 1
        hdr = bytearray(data[:64])
        hdr[3], hdr[2] = imageid, 0xFF
        if self.flash_write(bytes(hdr), self.base) < 0:
            return 0x06
        if self.flash_write(data[64:], self.base + 64) < 0:
            return 0x06
        return 0


def version_check_22(cur, new):
    """Firmware 2.2's kc_suotar_version_check()."""
    return 0 if new == U1O else 0x09


def run(coro):
    return asyncio.run(coro)


async def update(tag, img):
    await ota.send(tag, img, log=lambda *_: None)
    await ota.reboot(tag)


class TestImageFile(unittest.TestCase):
    def test_parse_good(self):
        info = ota.parse_image(image(payload("2.2")))
        self.assertEqual((info["version"], info["version_byte"], info["compat"], info["built"]),
                         ("2.2", 0x22, "U1-O", "Dec  8 2026"))

    def test_rejects(self):
        good = image(payload())
        bad = {
            "not an image": b"\x00" * 100,
            "truncated": good[:-10],
            "damaged": good[:5000] + bytes([good[5000] ^ 1]) + good[5001:],
            "encrypted": good[:32] + b"\x01" + good[33:],
            "not keychain": image(payload().replace(b"kc 2.2", b"xx 2.2")),
            "too big": image(payload(size=ota.MAX_CODE + 1)),
        }
        for what, data in bad.items():
            with self.subTest(what), self.assertRaises(ota.OtaError):
                ota.parse_image(data)

    def test_make_ota(self):
        """make_ota.py: same header as the bank image, named by the version inside."""
        d = tempfile.mkdtemp(prefix="kc-ota-")
        try:
            pl = payload("3.7")
            wr(os.path.join(d, "fw.bin"), pl)
            subprocess.run([sys.executable, "-I", os.path.join(ROOT, "firmware", "gcc", "make_ota.py"),
                            os.path.join(d, "fw.bin"), d], check=True, capture_output=True)
            img = rd(os.path.join(d, "keychain-3.7.img"))
            self.assertEqual(img, mksuota.build_header(pl, 1) + pl)
            self.assertEqual(img[12:28], U1O)
            self.assertEqual(u32(img, 28), zlib.crc32(pl))      # timestamp = crc
        finally:
            shutil.rmtree(d)


class TestPlan(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(ota.chunk_size(23, 244), 20)
        self.assertEqual(ota.chunk_size(251, 244), 244)
        self.assertEqual(ota.chunk_size(0, 0), 20)               # reads failed: safe default
        self.assertEqual(ota.chunk_size(517, 244), 244)
        for mtu in (23, 27, 64, 185, 251):
            c = ota.chunk_size(mtu, 244)
            plan = ota.blocks(image(payload()), c)
            self.assertTrue(all(len(b) <= ota.RX_BUFFER for b, _ in plan))
            self.assertGreaterEqual(len(plan[0][0]), 64)            # header in block 1
            self.assertTrue(all(len(w) <= c for _, ws in plan for w in ws))
            sent = b"".join(b for b, _ in plan)
            self.assertEqual(ota.xor_all(sent), 0)

    def test_uuids_match_sdk(self):
        src = os.path.join(ROOT, "sdk", "DA145xx_SDK", "6.0.24.1464", "sdk", "ble_stack", "profiles",
                           "suota", "suotar", "src", "suotar.c")
        if not os.path.exists(src):
            self.skipTest("SDK not unpacked")
        arrays = dict(re.findall(r"#define (SUOTA_\w+_UUID)\s+\{([^}]*)\}", rd(src, "r")))
        names = {"SUOTA_MEM_DEV_UUID": ota.MEM_DEV, "SUOTA_GPIO_MAP_UUID": ota.GPIO_MAP,
                 "SUOTA_MEM_INFO_UUID": ota.MEM_INFO, "SUOTA_PATCH_LEN_UUID": ota.PATCH_LEN,
                 "SUOTA_PATCH_DATA_UUID": ota.PATCH_DATA, "SUOTA_SERV_STATUS_UUID": ota.STATUS,
                 "SUOTA_VERSION_UUID": ota.SUOTA_VERSION,
                 "SUOTA_PATCH_DATA_CHAR_SIZE_UUID": ota.PATCH_DATA_SIZE, "SUOTA_MTU_UUID": ota.SUOTA_MTU}
        for name, uuid in names.items():
            b = bytes(int(x, 16) for x in arrays[name].split(","))[::-1].hex()
            self.assertEqual(f"{b[:8]}-{b[8:12]}-{b[12:16]}-{b[16:20]}-{b[20:]}", uuid, name)
        js = rd(os.path.join(ROOT, "docs", "ota.js"), "r")
        for uuid in names.values():
            self.assertIn(uuid, js)


class TestTransfer(unittest.TestCase):
    def setUp(self):
        self.old = image(payload("2.1", seed=2), 2)             # running, slot 2, id 2
        self.hmclock = image(payload("0.5", seed=3), 1)         # fallback, slot 1, id 1
        self.f = tag_flash(self.hmclock, self.old)
        self.assertEqual(bootloader(self.f), 2)

    def test_first_update_goes_to_slot_1(self):
        for mtu in (23, 251):
            with self.subTest(mtu=mtu):
                f = tag_flash(self.hmclock, self.old)
                new = image(payload("2.2"))
                tag = FakeTag(f, mtu=mtu)
                run(update(tag, new))
                self.assertTrue(tag.reboot_requested)
                self.assertEqual(bootloader(f), 1)
                got = slot_image(f, 1)
                self.assertEqual(got[3], 3)                     # id: one more than slot 2's
                self.assertEqual(got[:2] + got[4:], new[:2] + new[4:])
                self.assertEqual(got[2], 0xAA)
                self.assertEqual(slot_image(f, 2), self.old)    # fallback untouched

    def test_updates_alternate(self):
        tag_ids = []
        for n, v in enumerate(("2.2", "2.3", "2.4", "2.5")):
            run(update(FakeTag(self.f, version_check=version_check_22), image(payload(v, seed=10 + n))))
            slot = bootloader(self.f)
            tag_ids.append((slot, self.f.b[(SLOT1 if slot == 1 else SLOT2) + 3]))
            self.assertIn(f"kc {v} ".encode(), slot_image(self.f, slot))
        self.assertEqual(tag_ids, [(1, 3), (2, 4), (1, 5), (2, 6)])

    def test_id_wraparound(self):
        f = tag_flash(image(payload("0.5", seed=3), 0xFE), image(payload("2.1", seed=2), 0xFF))
        self.assertEqual(bootloader(f), 2)
        run(update(FakeTag(f), image(payload("2.2"))))
        self.assertEqual((bootloader(f), f.b[SLOT1 + 3]), (1, 0))   # 0 beats 0xFF

    def test_same_image_refused(self):
        new = image(payload("2.2"))
        run(update(FakeTag(self.f), new))
        run(update(FakeTag(self.f), new))                     # now in both slots
        tag = FakeTag(self.f)
        with self.assertRaisesRegex(ota.OtaError, "0x15"):
            run(update(tag, new))
        self.assertEqual(tag.mem_dev, 0x14)                   # session ended (EXIT sent)
        self.assertIsNotNone(bootloader(self.f))

    def test_wrong_identity_refused_by_22(self):
        before = bytes(self.f.b)
        tag = FakeTag(self.f, version_check=version_check_22)
        with self.assertRaisesRegex(ota.OtaError, "0x09"):
            run(update(tag, image(payload("2.2", compat=b"U1-W10"))))
        self.assertEqual(bytes(self.f.b), before)               # refused before any erase

    def test_lost_link_keeps_old_firmware(self):
        for drop in (3, 4, 60, 140):
            with self.subTest(drop_after=drop):
                f = tag_flash(self.hmclock, self.old)
                with self.assertRaises(LinkLost):
                    run(update(FakeTag(f, drop_after=drop), image(payload("2.2"))))
                self.assertEqual(bootloader(f), 2)              # still the old one
                self.assertEqual(slot_image(f, 2), self.old)
                run(update(FakeTag(f), image(payload("2.2"))))  # a retry works
                self.assertEqual(bootloader(f), 1)

    def test_damaged_transfer_not_activated(self):
        tag = FakeTag(self.f, corrupt_write=30)
        with self.assertRaisesRegex(ota.OtaError, "0x04"):
            run(update(tag, image(payload("2.2"))))
        self.assertEqual(bootloader(self.f), 2)
        self.assertNotEqual(self.f.b[SLOT1 + 2], 0xAA)

    def test_locked_after_success(self):
        tag = FakeTag(self.f)
        run(ota.send(tag, image(payload("2.2")), log=lambda *_: None))
        with self.assertRaisesRegex(ota.OtaError, "0x19"):
            run(ota.send(tag, image(payload("2.3")), log=lambda *_: None))

    def test_wrong_flash_pins_fail_safely(self):
        tag = FakeTag(self.f, gpio_ok=0x01020304)
        with self.assertRaisesRegex(ota.OtaError, "0x06"):
            run(update(tag, image(payload("2.2"))))
        self.assertEqual(bootloader(self.f), 2)

    def test_real_build(self):
        img_path = os.path.join(ROOT, "firmware", "gcc", "build", "keychain-2.2.img")
        if not os.path.exists(img_path):
            self.skipTest("run make -C firmware/gcc ota first")
        img = rd(img_path)
        self.assertEqual(ota.parse_image(img)["compat"], "U1-O")
        run(update(FakeTag(self.f, version_check=version_check_22), img))
        self.assertEqual(bootloader(self.f), 1)
        self.assertEqual(slot_image(self.f, 1)[64:], img[64:])


class ScriptedLink:
    """Answers like the tag and records every operation (for the JS comparison)."""

    def __init__(self, mtu):
        self.mtu, self.ops, self.q, self.len, self.got = mtu, [], [], 0, 0

    async def read(self, uuid):
        self.ops.append(["read", uuid])
        if uuid == ota.SUOTA_MTU:
            return struct.pack("<H", self.mtu)
        if uuid == ota.PATCH_DATA_SIZE:
            return struct.pack("<H", 244)
        raise KeyError(uuid)

    async def write(self, uuid, d, response):
        self.ops.append(["write", uuid, bytes(d).hex(), bool(response)])
        v = struct.unpack("<I", d)[0] if len(d) == 4 else 0
        if uuid == ota.MEM_DEV and v >> 24 in (0x13, 0xFE):
            self.q.append(0x10 if v >> 24 == 0x13 else 0x02)
        if uuid == ota.PATCH_LEN:
            self.len, self.got = struct.unpack("<H", d)[0], 0
        if uuid == ota.PATCH_DATA:
            self.got += len(d)
            if self.got == self.len:
                self.q.append(0x02)
                self.got = 0

    async def status(self, timeout):
        return self.q.pop(0)


class TestWebsiteSender(unittest.TestCase):
    def test_js_sends_the_same_bytes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        d = tempfile.mkdtemp(prefix="kc-ota-js-")
        try:
            img = image(payload("2.2"))
            path = os.path.join(d, "fw.img")
            wr(path, img)
            for mtu in (23, 100, 251):
                with self.subTest(mtu=mtu):
                    out = json.loads(subprocess.run([node, os.path.join(HERE, "ota_trace.js"), path, str(mtu)],
                                                    check=True, capture_output=True, text=True).stdout)
                    self.assertNotIn("error", out)
                    link = ScriptedLink(mtu)
                    run(update(link, img))
                    first = next((i for i, (a, b) in enumerate(zip(out["ops"], link.ops)) if a != b),
                                 None if len(out["ops"]) == len(link.ops) else min(len(out["ops"]), len(link.ops)))
                    self.assertIsNone(first, f"JS and Python differ at operation {first}")
                    info = ota.parse_image(img)
                    js = out["info"]
                    self.assertEqual((js["size"], js["crc"], js["compat"], js["version"], js["versionByte"],
                                      js["built"]),
                                     (info["size"], info["crc"], info["compat"], info["version"],
                                      info["version_byte"], info["built"]))
            bad = {
                "incomplete": img[:-1],
                "damaged": img[:5000] + bytes([img[5000] ^ 1]) + img[5001:],
                "Encrypted": img[:32] + b"\x01" + img[33:],
                "not keychain": image(payload().replace(b"kc 2.2", b"xx 2.2")),
                "at most": image(payload(size=ota.MAX_CODE + 1)),
                "Not a firmware": b"\x00" * 100,
            }
            for what, data in bad.items():
                with self.subTest(js_rejects=what):
                    wr(os.path.join(d, "bad.img"), data)
                    out = json.loads(subprocess.run([node, os.path.join(HERE, "ota_trace.js"),
                                                     os.path.join(d, "bad.img"), "23"],
                                                    check=True, capture_output=True, text=True).stdout)
                    self.assertIn(what, out.get("error", ""))
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main(verbosity=2)
