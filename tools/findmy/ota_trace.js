// Run the website's firmware-update sender (docs/ota.js) against a scripted
// tag and print every write it makes, as JSON, so tools/findmy/test_ota.py can
// compare it with what tools/kc_ota.py sends for the same file.
//   node tools/findmy/ota_trace.js <file.img> <mtu>
'use strict';
const fs = require('fs');
const path = require('path');
require(path.join(__dirname, '..', '..', 'docs', 'ota.js'));
const { KcOta } = globalThis;

const [img, mtu] = [new Uint8Array(fs.readFileSync(process.argv[2])), +process.argv[3]];
const U = KcOta.UUID, hex = (d) => Buffer.from(d).toString('hex');
const ops = [], q = [];
let len = 0, got = 0;
const link = {
  async read(uuid) {
    ops.push(['read', uuid]);
    if (uuid === U.MTU) return new Uint8Array([mtu & 255, mtu >> 8]);
    if (uuid === U.PATCH_DATA_SIZE) return new Uint8Array([244, 0]);
    throw new Error('no such characteristic');
  },
  async write(uuid, d, resp) {
    ops.push(['write', uuid, hex(d), !!resp]);
    const v = d.length === 4 ? new DataView(d.buffer, d.byteOffset, 4).getUint32(0, true) : 0;
    if (uuid === U.MEM_DEV && v >>> 24 === 0x13) q.push(0x10);
    if (uuid === U.MEM_DEV && v >>> 24 === 0xfe) q.push(0x02);
    if (uuid === U.PATCH_LEN) { len = d[0] | d[1] << 8; got = 0; }
    if (uuid === U.PATCH_DATA) { got += d.length; if (got === len) { q.push(0x02); got = 0; } }
  },
  async status() { if (!q.length) throw new Error('timeout'); return q.shift(); },
};
(async () => {
  const info = KcOta.parseImage(img);
  await KcOta.send(link, img);
  await KcOta.reboot(link);
  process.stdout.write(JSON.stringify({ info, ops }));
})().catch((e) => { process.stdout.write(JSON.stringify({ error: e.message })); });
