#!/usr/bin/env python3
"""Make Find My (OpenHaystack) keys for the e-paper tag.

Writes, into keys/<name>/ (created; refuses to overwrite):

  <name>.keys          OpenHaystack text format: private key, advertisement
                       key, hashed advertisement key (base64), per key.
  <name>_devices.json  the accessory file the macless-haystack web app
                       imports (same layout as its generate_keys.py).
  <name>_keyfile       macless-haystack firmware key file: count byte, then
                       the 28-byte advertisement keys.
  <name>_flash.bin     what goes on the tag at 0x041000 (see
                       firmware/hema_epd_clock/src/findmy.h): "FMK1" header +
                       advertisement keys. PUBLIC keys only.

The .keys and _devices.json files hold PRIVATE keys: whoever has them can
see where the tag is. Keep them on this computer; never put them on the tag.

Differences from macless-haystack's generate_keys.py, on purpose:
  - keys come from the OS's cryptographic random source (it uses `random`);
  - every private key is a valid P-224 scalar (a raw 224-bit draw can fall
    outside the curve order);
  - it never deletes an existing output folder.

Usage:  genkeys.py <name> [-n COUNT]
"""
import argparse
import base64
import hashlib
import json
import os
import secrets
import struct
import sys
import zlib

from cryptography.hazmat.primitives.asymmetric import ec

KEY_LEN = 28
MAX_KEYS = 50                       # firmware FINDMY_MAX_KEYS
P224_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFF16A2E0B8F03E13DD29455C5C2A3D


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def new_key():
    """One key, skipping hashes whose base64 has '/' near the start (the
    macless-haystack / OpenHaystack tools use it in file names)."""
    while True:
        priv = secrets.randbelow(P224_N - 1) + 1
        pub = ec.derive_private_key(priv, ec.SECP224R1()).public_key()
        adv = pub.public_numbers().x.to_bytes(KEY_LEN, "big")
        hashed = hashlib.sha256(adv).digest()
        if "/" not in b64(hashed)[:7]:
            return priv.to_bytes(KEY_LEN, "big"), adv, hashed


def flash_blob(adv_keys):
    body = b"".join(adv_keys)
    hdr = b"FMK1" + struct.pack("<HHII", len(adv_keys), KEY_LEN,
                                zlib.crc32(body) & 0xFFFFFFFF, 0xFFFFFFFF)
    return hdr + body


def beacon(adv: bytes):
    """Address and payload the tag should send for this key (for checking)."""
    addr = bytes([adv[0] | 0xC0]) + adv[1:6]
    payload = bytes([0x1E, 0xFF, 0x4C, 0x00, 0x12, 0x19, 0x00]) + adv[6:28] + bytes([adv[0] >> 6, 0x00])
    return ":".join(f"{x:02X}" for x in addr), payload


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("name", help="name for this tag's keys, e.g. keychain1")
    ap.add_argument("-n", "--count", type=int, default=1, help="number of keys (1..50)")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "..", "keys"))
    a = ap.parse_args()

    if not a.name.replace("-", "").replace("_", "").isalnum():
        sys.exit("name: letters, digits, - and _ only")
    if not 1 <= a.count <= MAX_KEYS:
        sys.exit(f"count must be 1..{MAX_KEYS}")
    out = os.path.abspath(os.path.join(a.out, a.name))
    if os.path.exists(out):
        sys.exit(f"{out} exists: refusing to overwrite keys (they cannot be recreated)")
    os.makedirs(out, mode=0o700)

    keys = [new_key() for _ in range(a.count)]
    priv_b64 = [b64(p) for p, _, _ in keys]

    def write(fname, data, mode=0o600):
        path = os.path.join(out, fname)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "wb" if isinstance(data, bytes) else "w") as f:
            f.write(data)
        return path

    write(f"{a.name}.keys", "".join(
        f"Private key: {b64(p)}\nAdvertisement key: {b64(v)}\nHashed adv key: {b64(h)}\n"
        for p, v, h in keys))
    # macless-haystack: the last key leads, the others are additionalKeys.
    write(f"{a.name}_devices.json", json.dumps([{
        "id": secrets.randbelow(10_000_000),
        "colorComponents": [0, 1, 0, 1],
        "name": a.name,
        "privateKey": priv_b64[-1],
        "icon": "",
        "isActive": True,
        "additionalKeys": priv_b64[:-1],
    }], indent=2) + "\n")
    write(f"{a.name}_keyfile", struct.pack("B", a.count) + b"".join(v for _, v, _ in keys))
    blob = flash_blob([v for _, v, _ in keys])
    path = write(f"{a.name}_flash.bin", blob, 0o644)

    addr, payload = beacon(keys[0][1])
    print(f"{a.count} key(s) written to {out}")
    print(f"tag key store : {path} ({len(blob)} bytes, public keys only)")
    print(f"beacon (key 0): address {addr}")
    print(f"                payload {payload.hex(' ')}")
    print("PRIVATE: the .keys and _devices.json files. Keep them off the tag and out of shared places.")


if __name__ == "__main__":
    main()
