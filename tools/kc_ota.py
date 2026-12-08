#!/usr/bin/env python3
"""Firmware update over Bluetooth (Renesas SUOTA) for the keychain tag.

The tag's receiving half is the SDK's own SUOTA service (UUID 0xFEF5), built
in since ESL-213 (EPD_SUOTA=1). This file is the sending half, used by
tools/keychain_ble.py ("ota <file.img>"); docs/ota.js is the same thing for the
website. Protocol, as the SDK receiver implements it
(sdk/app_modules/src/app_suotar/app_suotar*.c):

  1. enable notifications on STATUS
  2. MEM_DEV  <- u32 0x13000000   SPI-flash image, bank 0 = "the older one"
                                 -> STATUS 0x10 (image started)
  3. GPIO_MAP <- u32 0x05060300   the flash pins: MISO P0_5, MOSI P0_6,
                                 CS P0_3, CLK P0_0 (port<<4 | pin each)
  4. PATCH_LEN <- u16 block size (<= 512, the receiver's buffer)
  5. PATCH_DATA <- the block, in writes of <= min(MTU-3, 244) bytes,
                   without response               -> STATUS 0x02 per block
     (PATCH_LEN is written again before a shorter last block)
  6. MEM_DEV  <- u32 0xFE000000   end: the receiver checks the XOR of every
                                 byte sent is 0, then marks the slot valid
                                 -> STATUS 0x02
  7. MEM_DEV  <- u32 0xFD000000   reboot (the tag hangs up and restarts)

What is sent is the .img file (64-byte image header + firmware) followed by
one extra byte, the XOR of all the file's bytes, so that the XOR over
everything sent is 0. The receiver writes the header and firmware into the
slot that is not running and only sets the header's "valid" byte at step 6.

The image header (made by firmware/gcc/make_ota.py, through ESL-213's
mksuota.py) is: 70 51 | valid AA | id | u32 size | u32 crc32 | version[16]
| u32 timestamp (= crc) | encryption 0 | reserved. The receiver assigns its
own id. version[16] is the build's compatibility identity ("U1-O"), which
the tag also publishes as the Device Information "Firmware Revision"; the
client refuses an image whose identity differs (firmware 2.2 refuses it too).
"""
import re
import struct
import zlib

SUOTA_SERVICE = "0000fef5-0000-1000-8000-00805f9b34fb"
MEM_DEV = "8082caa8-41a6-4021-91c6-56f9b954cc34"
GPIO_MAP = "724249f0-5ec3-4b5f-8804-42345af08651"
MEM_INFO = "6c53db25-47a1-45fe-a022-7c92fb334fd4"
PATCH_LEN = "9d84b9a3-000c-49d8-9183-855b673fda31"
PATCH_DATA = "457871e8-d516-4ca1-9116-57d0b17b9cb2"
STATUS = "5f78df94-798c-46f5-990a-b3eb6a065c88"
SUOTA_VERSION = "64b4e8b5-0de5-401b-a21d-acc8db3b913a"
PATCH_DATA_SIZE = "42c3dfdd-77be-4d9c-8454-8f875267fb3b"
SUOTA_MTU = "b7de1eea-823d-43bb-a3af-c4903dfce23c"
FW_REVISION = "00002a26-0000-1000-8000-00805f9b34fb"   # Device Information

IMG_SPI_FLASH = 0x13
CMD_REBOOT, CMD_IMG_END, CMD_EXIT = 0xFD, 0xFE, 0xFF
TAG_GPIO_MAP = 0x05060300          # P0_5 MISO, P0_6 MOSI, P0_3 CS, P0_0 CLK
RX_BUFFER = 512                    # SUOTA_OVERALL_PD_SIZE
HDR_LEN = 64
# The receiver refuses code_size > (slot 2 offset - slot 1 offset - 64).
# Tag 1's product header: slots at 0x02000 and 0x14000.
MAX_CODE = 0x14000 - 0x02000 - HDR_LEN

ST_IMG_STARTED, ST_OK = 0x10, 0x02
STATUS_TEXT = {
    0x01: "service started", 0x02: "ok", 0x03: "service exit",
    0x04: "checksum (XOR) wrong - nothing was activated",
    0x05: "block length mismatch", 0x06: "flash write failed",
    0x07: "block too big for the tag's buffer", 0x08: "invalid memory type",
    0x09: "refused by the tag (firmware 2.2+: wrong compatibility identity)",
    0x10: "image started", 0x11: "invalid slot", 0x12: "invalid image header",
    0x13: "image too big for a slot", 0x14: "no product header in the tag's flash",
    0x15: "the tag already holds exactly this image",
    0x16: "flash read failed", 0x17: "bad version string", 0x18: "rollback refused",
    0x19: "an update already finished: the tag must restart first",
}


class OtaError(Exception):
    pass


def u32(v):
    return struct.pack("<I", v)


def u16(v):
    return struct.pack("<H", v)


def xor_all(data):
    x = 0
    for b in data:
        x ^= b
    return x


def parse_image(data):
    """Check a .img file and describe it. Raises OtaError if it is not a
    complete, unencrypted keychain firmware image."""
    if len(data) < HDR_LEN or data[0:2] != b"\x70\x51":
        raise OtaError("not a firmware image (no 70 51 image header)")
    size, crc = struct.unpack_from("<II", data, 4)
    payload = data[HDR_LEN:]
    if size != len(payload):
        raise OtaError(f"header says {size} bytes of firmware, the file has {len(payload)}")
    if size == 0 or size > MAX_CODE:
        raise OtaError(f"firmware is {size} bytes; a slot holds at most {MAX_CODE}")
    if zlib.crc32(payload) & 0xFFFFFFFF != crc:
        raise OtaError("CRC does not match: the file is damaged")
    if data[32] != 0:
        raise OtaError("encrypted image: the tag's start-up program would reject it")
    compat = data[12:28].rstrip(b"\0").decode("ascii", "replace")
    m = re.search(rb"kc (\d+)\.(\d+) ([A-Z][a-z]{2} [ \d]\d \d{4})", payload)
    if not m:
        raise OtaError("this is not keychain firmware (no 'kc x.y' version inside)")
    return {"size": size, "crc": crc, "compat": compat,
            "version": f"{int(m.group(1))}.{int(m.group(2))}",
            "version_byte": int(m.group(1)) << 4 | int(m.group(2)),
            "built": m.group(3).decode()}


def chunk_size(mtu, pd_size):
    """Bytes per PATCH_DATA write: what one ATT packet carries (MTU - 3),
    and no more than the characteristic holds."""
    return max(20, min(pd_size or 20, (mtu or 23) - 3, 244))


def block_size(chunk):
    """Bytes per block: whole writes only, at most the receiver's buffer."""
    return (RX_BUFFER // chunk) * chunk


def blocks(img, chunk):
    """[(block, [writes...]), ...] for img + its XOR byte."""
    data = img + bytes([xor_all(img)])
    bs = block_size(chunk)
    out = []
    for off in range(0, len(data), bs):
        blk = data[off:off + bs]
        out.append((blk, [blk[i:i + chunk] for i in range(0, len(blk), chunk)]))
    return out


async def send(link, img, progress=None, log=print):
    """Run steps 2-6 over `link`, which must provide
         await link.write(uuid, bytes, response)
         await link.read(uuid) -> bytes
         await link.status(timeout_s) -> next STATUS notification (int)
    with STATUS notifications already enabled. On a refusal it ends the
    session (MEM_DEV <- 0xFF000000) and raises OtaError. The reboot (step 7)
    is left to the caller."""
    async def expect(want, what, timeout=10):
        st = await link.status(timeout)
        if st != want:
            try:
                await link.write(MEM_DEV, u32(CMD_EXIT << 24), True)
            except Exception:
                pass
            raise OtaError(f"{what}: tag says 0x{st:02x} ({STATUS_TEXT.get(st, 'unknown')})")

    async def read_u16(uuid):
        try:
            v = await link.read(uuid)
            return struct.unpack_from("<H", v)[0] if len(v) >= 2 else 0
        except Exception:
            return 0

    mtu = await read_u16(SUOTA_MTU)
    chunk = chunk_size(mtu, await read_u16(PATCH_DATA_SIZE))
    plan = blocks(img, chunk)
    total = sum(len(b) for b, _ in plan)
    log(f"  MTU {mtu or '?'}: {chunk} bytes per write, {len(plan)} blocks of "
        f"{len(plan[0][0])} bytes, {total} bytes in all")

    await link.write(MEM_DEV, u32(IMG_SPI_FLASH << 24), True)
    await expect(ST_IMG_STARTED, "start")
    await link.write(GPIO_MAP, u32(TAG_GPIO_MAP), True)

    sent, cur_len = 0, None
    for blk, writes in plan:
        if len(blk) != cur_len:
            await link.write(PATCH_LEN, u16(len(blk)), True)
            cur_len = len(blk)
        for w in writes:
            await link.write(PATCH_DATA, w, False)
        await expect(ST_OK, f"block at byte {sent}", timeout=15)
        sent += len(blk)
        if progress:
            progress(sent, total)

    await link.write(MEM_DEV, u32(CMD_IMG_END << 24), True)
    await expect(ST_OK, "finish")


async def reboot(link):
    """Step 7. The tag disconnects at once, so a failed write is normal."""
    try:
        await link.write(MEM_DEV, u32(CMD_REBOOT << 24), True)
    except Exception:
        pass
