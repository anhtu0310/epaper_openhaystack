/* Firmware update over Bluetooth (Renesas SUOTA) for the e-paper keychain.
 *
 * The browser twin of tools/kc_ota.py: same checks, same blocks, same order
 * of writes (tools/findmy/test_ota.py runs both and compares what they send).
 * The tag's receiving half is the Renesas SDK's SUOTA service (0xFEF5).
 *
 *   MEM_DEV   <- 0x13000000   start: an image into SPI flash, the older slot
 *   GPIO_MAP  <- 0x05060300   the tag's flash pins
 *   PATCH_LEN <- block size;  PATCH_DATA <- the block in MTU-sized writes;
 *                             the tag answers 0x02 on STATUS per block
 *   MEM_DEV   <- 0xFE000000   end: XOR check, slot marked valid -> 0x02
 *   MEM_DEV   <- 0xFD000000   restart into the new firmware
 *
 * The .img file (64-byte header + firmware) is sent followed by one byte, the
 * XOR of all its bytes. Made by `make -C firmware/gcc ota`.
 * GPL-3.0, part of github.com/anhtu0310/epaper_openhaystack. */
(function (g) {
  'use strict';
  const UUID = {
    SERVICE: 0xfef5,
    MEM_DEV: '8082caa8-41a6-4021-91c6-56f9b954cc34',
    GPIO_MAP: '724249f0-5ec3-4b5f-8804-42345af08651',
    MEM_INFO: '6c53db25-47a1-45fe-a022-7c92fb334fd4',
    PATCH_LEN: '9d84b9a3-000c-49d8-9183-855b673fda31',
    PATCH_DATA: '457871e8-d516-4ca1-9116-57d0b17b9cb2',
    STATUS: '5f78df94-798c-46f5-990a-b3eb6a065c88',
    VERSION: '64b4e8b5-0de5-401b-a21d-acc8db3b913a',
    PATCH_DATA_SIZE: '42c3dfdd-77be-4d9c-8454-8f875267fb3b',
    MTU: 'b7de1eea-823d-43bb-a3af-c4903dfce23c',
  };
  const IMG_SPI_FLASH = 0x13, CMD_REBOOT = 0xfd, CMD_IMG_END = 0xfe, CMD_EXIT = 0xff;
  const TAG_GPIO_MAP = 0x05060300, RX_BUFFER = 512, HDR_LEN = 64;
  const MAX_CODE = 0x14000 - 0x02000 - HDR_LEN;
  const ST_IMG_STARTED = 0x10, ST_OK = 0x02;
  const STATUS_TEXT = {
    0x01: 'service started', 0x02: 'ok', 0x03: 'service exit',
    0x04: 'checksum wrong - nothing was activated', 0x05: 'block length mismatch',
    0x06: 'flash write failed', 0x07: 'block too big for the tag', 0x08: 'invalid memory type',
    0x09: 'refused by the tag (made for a different screen driver)', 0x10: 'image started',
    0x11: 'invalid slot', 0x12: 'invalid image header', 0x13: 'image too big for a slot',
    0x14: 'no product header in the tag\'s flash', 0x15: 'the tag already holds exactly this firmware',
    0x16: 'flash read failed', 0x17: 'bad version string', 0x18: 'rollback refused',
    0x19: 'an update already finished: the tag must restart first',
  };

  class OtaError extends Error {}

  const u32 = (v) => { const b = new Uint8Array(4); new DataView(b.buffer).setUint32(0, v >>> 0, true); return b; };
  const u16 = (v) => { const b = new Uint8Array(2); new DataView(b.buffer).setUint16(0, v, true); return b; };
  const xorAll = (d) => d.reduce((x, b) => x ^ b, 0);
  let crcTable = null;
  function crc32(d) {
    if (!crcTable) {
      crcTable = new Uint32Array(256);
      for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; crcTable[n] = c >>> 0; }
    }
    let c = 0xffffffff;
    for (let i = 0; i < d.length; i++) c = crcTable[(c ^ d[i]) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  }
  const ascii = (d) => Array.from(d, (b) => String.fromCharCode(b)).join('');

  /* Check a .img file; throws OtaError if it is not complete keychain firmware. */
  function parseImage(d) {
    if (d.length < HDR_LEN || d[0] !== 0x70 || d[1] !== 0x51) throw new OtaError('Not a firmware update file (no image header).');
    const v = new DataView(d.buffer, d.byteOffset, d.byteLength);
    const size = v.getUint32(4, true), crc = v.getUint32(8, true), payload = d.subarray(HDR_LEN);
    if (size !== payload.length) throw new OtaError(`The file is incomplete: ${payload.length} of ${size} bytes.`);
    if (!size || size > MAX_CODE) throw new OtaError(`The firmware is ${size} bytes; a slot holds at most ${MAX_CODE}.`);
    if (crc32(payload) !== crc) throw new OtaError('The file is damaged (CRC does not match).');
    if (d[32] !== 0) throw new OtaError('Encrypted image: the tag cannot start it.');
    const compat = ascii(d.subarray(12, 28)).replace(/\0+$/, '');
    const m = /kc (\d+)\.(\d+) ([A-Z][a-z]{2} [ \d]\d \d{4})/.exec(ascii(payload));
    if (!m) throw new OtaError('This is not keychain firmware.');
    return { size, crc, compat, version: `${+m[1]}.${+m[2]}`, versionByte: (+m[1] << 4) | +m[2], built: m[3] };
  }

  const chunkSize = (mtu, pd) => Math.max(20, Math.min(pd || 20, (mtu || 23) - 3, 244));
  const blockSize = (chunk) => Math.floor(RX_BUFFER / chunk) * chunk;
  function blocks(img, chunk) {
    const data = new Uint8Array(img.length + 1); data.set(img); data[img.length] = xorAll(img);
    const bs = blockSize(chunk), out = [];
    for (let off = 0; off < data.length; off += bs) {
      const blk = data.subarray(off, off + bs), writes = [];
      for (let i = 0; i < blk.length; i += chunk) writes.push(blk.subarray(i, i + chunk));
      out.push([blk, writes]);
    }
    return out;
  }

  /* link: write(uuid, bytes, withResponse), read(uuid) -> Uint8Array,
   * status(timeoutS) -> next STATUS notification. Notifications must be on. */
  async function send(link, img, progress = null, log = () => {}) {
    async function expect(want, what, timeout = 10) {
      const st = await link.status(timeout);
      if (st !== want) {
        try { await link.write(UUID.MEM_DEV, u32(CMD_EXIT << 24), true); } catch (e) { /* link gone */ }
        throw new OtaError(`${what}: the tag says 0x${st.toString(16).padStart(2, '0')} (${STATUS_TEXT[st] || 'unknown'})`);
      }
    }
    async function readU16(uuid) {
      try { const v = await link.read(uuid); return v.length >= 2 ? v[0] | v[1] << 8 : 0; } catch (e) { return 0; }
    }
    const mtu = await readU16(UUID.MTU);
    const chunk = chunkSize(mtu, await readU16(UUID.PATCH_DATA_SIZE));
    const plan = blocks(img, chunk), total = plan.reduce((n, [b]) => n + b.length, 0);
    log(`MTU ${mtu || '?'}: ${chunk} bytes per write, ${plan.length} blocks of ${plan[0][0].length} bytes, ${total} bytes in all`);

    await link.write(UUID.MEM_DEV, u32(IMG_SPI_FLASH << 24), true);
    await expect(ST_IMG_STARTED, 'Start');
    await link.write(UUID.GPIO_MAP, u32(TAG_GPIO_MAP), true);
    let sent = 0, curLen = null;
    for (const [blk, writes] of plan) {
      if (blk.length !== curLen) { await link.write(UUID.PATCH_LEN, u16(blk.length), true); curLen = blk.length; }
      for (const w of writes) await link.write(UUID.PATCH_DATA, w, false);
      await expect(ST_OK, `Block at byte ${sent}`, 15);
      sent += blk.length;
      if (progress) progress(sent, total);
    }
    await link.write(UUID.MEM_DEV, u32(CMD_IMG_END << 24), true);
    await expect(ST_OK, 'Finish');
  }

  async function reboot(link) {              // the tag hangs up at once: an error here is normal
    try { await link.write(UUID.MEM_DEV, u32(CMD_REBOOT << 24), true); } catch (e) { /* expected */ }
  }

  g.KcOta = { UUID, OtaError, parseImage, chunkSize, blockSize, blocks, send, reboot, crc32, xorAll, STATUS_TEXT, MAX_CODE };
})(typeof window !== 'undefined' ? window : globalThis);
