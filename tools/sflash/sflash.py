#!/usr/bin/env python3
"""sflash.py - back up and write the SPI flash of a DA14585 e-paper tag
through a CMSIS-DAP / DAPLink probe and OpenOCD.

OpenOCD cannot program this chip's flash (it is a separate SPI chip), so this
loads a small helper ("stub", see stub/stub.c) into the tag's RAM and drives it
through a mailbox. Commands:

  check                    identify what is on the probe (no halt, no writes)
  info                     load the stub; show flash id, product header, board record
  dump FILE                back up the flash (read twice + on-chip CRC, must agree)
  crc  --addr A --len N    CRC-32 of a flash range, computed on the tag
  verify FILE --addr A     compare a file with flash, per 4 KiB sector
  write FILE --addr A --backup DUMP
                           write a file; only changed sectors are touched,
                           the first sector last, every sector verified

Safety rails:
  * refuses anything that is not a DA14585 (DPIDR, CPUID, and the chip's own
    "585" id registers), before halting it;
  * never changes 0x38000-0x39FFF (product header, board record) unless
    --allow-protected; the stub enforces this too;
  * `write` requires a backup of THIS tag (its protected region must match);
  * data sent to the tag is CRC-checked in the tag before it is programmed,
    and every sector is CRC-checked after.

Loading the stub stops the tag's firmware. Power-cycle the tag afterwards.
"""
import argparse
import ctypes
import hashlib
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
STUB_ELF = os.path.join(HERE, "build", "stub.elf")
OCD_CFG = os.path.join(HERE, "..", "openocd", "da14585.cfg")

# --- must match stub/mbox.h ---------------------------------------------------
STUB_LOAD_ADDR = 0x07FC0000
MBOX_ADDR = 0x07FC0100
BUF_ADDR = 0x07FC1000
BUF_SIZE = 0x8000
STUB_MAGIC = 0x31534653
STUB_VERSION = 1
CMD_JEDEC, CMD_READ, CMD_ERASE4K, CMD_PROGRAM, CMD_CRC_FLASH, CMD_CRC_BUF, CMD_RDSR = range(1, 8)
FLAG_ALLOW_PROTECTED = 1
PROT_START, PROT_END = 0x038000, 0x03A000
SECTOR = 4096
MB = dict(magic=0x00, version=0x04, cmd=0x08, addr=0x0C, len=0x10, status=0x14,
          result=0x18, seq=0x1C, buf_addr=0x20, buf_size=0x24, flags=0x28,
          detail=0x2C, jedec=0x30, flash_size=0x34)
STATUS = {0: "ok", 1: "bad command", 2: "bad arguments", 3: "protected region",
          4: "write-enable did not latch (flash write-protected?)",
          5: "timeout waiting for flash", 6: "no flash answering",
          7: "verify failed", 8: "erase failed", 0xFF: "stub crashed (HardFault)"}

# --- identity ---------------------------------------------------------------
DA14585_DPIDR = 0x0BB11477
CORTEX_M0_PART = 0xC20


class SflashError(Exception):
    pass


# ============================================================ transports
class OpenOcdTarget:
    """Talks to OpenOCD over its Tcl RPC port."""

    def __init__(self, speed_khz=1000, port=None, verbose=False):
        self.port = port or self._free_port()
        self.verbose = verbose
        self.tmp = tempfile.TemporaryDirectory(prefix="sflash-")
        cmd = ["openocd",
               "-c", f"set SPEED {int(speed_khz)}",
               # underscore forms: accepted by 0.12 and (deprecated) later
               "-c", "gdb_port disabled", "-c", "telnet_port disabled",
               "-c", f"tcl_port {self.port}",
               "-f", os.path.abspath(OCD_CFG)]
        self.log = open(os.path.join(self.tmp.name, "openocd.log"), "w+")
        self.proc = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT)
        self.sock = None
        deadline = time.time() + 15
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise SflashError("OpenOCD exited:\n" + self._log_tail())
            try:
                self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=2)
                break
            except OSError:
                time.sleep(0.2)
        if self.sock is None:
            self.close()
            raise SflashError("OpenOCD did not open its Tcl port:\n" + self._log_tail())
        self.sock.settimeout(60)

    @staticmethod
    def _free_port():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p

    def _log_tail(self, n=25):
        try:
            self.log.flush()
            self.log.seek(0)
            return "".join(self.log.readlines()[-n:])
        except Exception:
            return "(no log)"

    def tcl(self, command):
        """Run a Tcl command; raise on error. Returns the result string."""
        wrapped = "list [catch {%s} ::_sf_r] $::_sf_r" % command
        self.sock.sendall(wrapped.encode() + b"\x1a")
        data = b""
        while not data.endswith(b"\x1a"):
            chunk = self.sock.recv(65536)
            if not chunk:
                raise SflashError("OpenOCD closed the connection:\n" + self._log_tail())
            data += chunk
        text = data[:-1].decode(errors="replace").strip()
        rc, _, rest = text.partition(" ")
        if rest.startswith("{") and rest.endswith("}"):
            rest = rest[1:-1]
        if self.verbose:
            print(f"  tcl> {command}\n      rc={rc} {rest[:120]}", file=sys.stderr)
        if rc != "0":
            raise SflashError(f"OpenOCD: {command}: {rest.strip()}")
        return rest.strip()

    # --- primitives the flasher uses
    def dpidr(self):
        return int(self.tcl("da14585.dap dpreg 0"), 0)

    def read32(self, addr, count=1):
        out = self.tcl(f"read_memory 0x{addr:08x} 32 {count}").split()
        vals = [int(v, 0) for v in out]
        return vals if count > 1 else vals[0]

    def read8(self, addr, count):
        out = self.tcl(f"read_memory 0x{addr:08x} 8 {count}").split()
        return bytes(int(v, 0) for v in out)

    def write32(self, addr, value):
        self.tcl(f"write_memory 0x{addr:08x} 32 {{0x{value & 0xFFFFFFFF:08x}}}")

    def read_block(self, addr, n):
        path = os.path.join(self.tmp.name, "rd.bin")
        self.tcl(f"dump_image {{{path}}} 0x{addr:08x} {n}")
        with open(path, "rb") as f:
            data = f.read()
        if len(data) != n:
            raise SflashError(f"short read from RAM: {len(data)} of {n}")
        return data

    def write_block(self, addr, data):
        path = os.path.join(self.tmp.name, "wr.bin")
        with open(path, "wb") as f:
            f.write(data)
        self.tcl(f"load_image {{{path}}} 0x{addr:08x} bin")

    def halt(self):
        self.tcl("halt 1000")
        state = self.tcl("da14585.cpu curstate")
        if state != "halted":
            raise SflashError(f"could not halt the core (state: {state})")

    def load_stub(self, elf):
        self.tcl(f"load_image {{{os.path.abspath(elf)}}} 0x0 elf")

    def start(self, sp, pc):
        self.tcl("reg primask 1")
        self.tcl(f"reg sp 0x{sp:08x}")
        self.tcl(f"reg pc 0x{pc:08x}")
        self.tcl("resume")

    def idle(self):
        time.sleep(0.005)

    def close(self):
        try:
            if self.sock:
                try:
                    self.sock.sendall(b"shutdown\x1a")
                except OSError:
                    pass
                self.sock.close()
        finally:
            if self.proc.poll() is None:
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.log.close()
            self.tmp.cleanup()


class SimTarget:
    """The same interface, backed by build/libsim.so (stub + simulated flash)."""

    RAM_BASE = 0x07FC0000

    def __init__(self, lib_path, flash_bytes=512 * 1024, jedec=0xA14013,
                 powered_down=True, fill=None):
        self.lib = ctypes.CDLL(lib_path)
        self.lib.sim_ram.restype = ctypes.POINTER(ctypes.c_uint8)
        self.lib.sim_flash.restype = ctypes.POINTER(ctypes.c_uint8)
        self.lib.sim_ram_size.restype = ctypes.c_uint32
        self.lib.sim_reset(ctypes.c_uint32(flash_bytes), ctypes.c_uint32(jedec),
                           ctypes.c_int(1 if powered_down else 0))
        self.flash_bytes = flash_bytes
        ram_size = self.lib.sim_ram_size()
        self.ram = (ctypes.c_uint8 * ram_size).from_address(
            ctypes.addressof(self.lib.sim_ram().contents))
        self.flash = (ctypes.c_uint8 * flash_bytes).from_address(
            ctypes.addressof(self.lib.sim_flash().contents))
        if fill is not None:
            ctypes.memmove(self.flash, fill, flash_bytes)
        self.running = False
        self.halted = False
        self.corrupt_next_write = False   # test hook: flip a bit in transit

    def _off(self, addr, n):
        off = addr - self.RAM_BASE
        if off < 0 or off + n > len(self.ram):
            raise SflashError(f"sim: access outside SysRAM 0x{addr:08x}+{n}")
        return off

    def dpidr(self):
        return DA14585_DPIDR

    def read32(self, addr, count=1):
        if addr == 0xE000ED00:
            return 0x410CC200
        self._step()
        off = self._off(addr, 4 * count)
        vals = list(struct.unpack_from(f"<{count}I", bytes(self.ram[off:off + 4 * count])))
        return vals if count > 1 else vals[0]

    def read8(self, addr, count):
        chip_regs = b"585\x00A"            # CHIP_ID1..3, CHIP_SWC, CHIP_REVISION
        if 0x50003200 <= addr and addr + count <= 0x50003200 + len(chip_regs):
            return chip_regs[addr - 0x50003200:addr - 0x50003200 + count]
        off = self._off(addr, count)
        return bytes(self.ram[off:off + count])

    def write32(self, addr, value):
        off = self._off(addr, 4)
        self.ram[off:off + 4] = list(struct.pack("<I", value & 0xFFFFFFFF))

    def read_block(self, addr, n):
        off = self._off(addr, n)
        return bytes(self.ram[off:off + n])

    def write_block(self, addr, data):
        data = bytearray(data)
        if self.corrupt_next_write and data:
            data[len(data) // 2] ^= 0x01
            self.corrupt_next_write = False
        off = self._off(addr, len(data))
        self.ram[off:off + len(data)] = list(data)

    def halt(self):
        self.halted = True

    def load_stub(self, elf):
        if not self.halted:
            raise SflashError("sim: load while running")

    def start(self, sp, pc):
        self.lib.stub_init()
        self.running = True

    def _step(self):
        if self.running:
            self.lib.stub_poll()

    def idle(self):
        self._step()

    def close(self):
        pass


# ============================================================ elf helper
def elf_vectors(path):
    """Initial SP and reset PC from the stub's vector table (first LOAD
    segment at STUB_LOAD_ADDR), read from the ELF without any library."""
    with open(path, "rb") as f:
        elf = f.read()
    if elf[:4] != b"\x7fELF" or elf[4] != 1 or elf[5] != 1:
        raise SflashError(f"{path}: not a 32-bit little-endian ELF")
    e_phoff, = struct.unpack_from("<I", elf, 28)
    e_phentsize, e_phnum = struct.unpack_from("<HH", elf, 42)
    for i in range(e_phnum):
        p_type, p_offset, p_vaddr, p_paddr, p_filesz = struct.unpack_from(
            "<5I", elf, e_phoff + i * e_phentsize)
        if p_type == 1 and p_paddr == STUB_LOAD_ADDR and p_filesz >= 8:
            return struct.unpack_from("<II", elf, p_offset)
    raise SflashError(f"{path}: no vector table at 0x{STUB_LOAD_ADDR:08x}")


# ============================================================ flasher
class Flasher:
    def __init__(self, target, stub_elf=STUB_ELF, log=print):
        self.t = target
        self.stub_elf = stub_elf
        self.log = log
        self.jedec = None
        self.flash_size = None

    # --- identity, before touching anything
    def identify(self):
        dpidr = self.t.dpidr()
        if dpidr != DA14585_DPIDR:
            raise SflashError(
                f"SWD DPIDR is 0x{dpidr:08x}, expected 0x{DA14585_DPIDR:08x} (DA14585).\n"
                "The probe is connected to a different chip. Nothing was halted or written.")
        cpuid = self.t.read32(0xE000ED00)
        if (cpuid >> 4) & 0xFFF != CORTEX_M0_PART:
            raise SflashError(f"CPUID 0x{cpuid:08x} is not a Cortex-M0. Nothing was changed.")
        chip = self.t.read8(0x50003200, 3)
        if chip not in (b"585", b"586"):
            raise SflashError(f"chip id registers read {chip!r}, expected b'585'. Nothing was changed.")
        rev = self.t.read8(0x50003204, 1)
        return {"dpidr": dpidr, "cpuid": cpuid, "chip": "DA14" + chip.decode(),
                "revision": chr(rev[0]) if 0x41 <= rev[0] <= 0x5A else f"0x{rev[0]:02x}"}

    def attach(self):
        """Identify, halt, load the stub, start it, wait for it to report."""
        self.identify()
        if not os.path.exists(self.stub_elf):
            raise SflashError(f"{self.stub_elf} missing - run `make` in {HERE}")
        sp, pc = elf_vectors(self.stub_elf)
        self.t.halt()
        self.t.load_stub(self.stub_elf)
        self.t.write32(MBOX_ADDR + MB["magic"], 0)
        self.t.write32(MBOX_ADDR + MB["cmd"], 0)
        self.t.start(sp, pc)
        deadline = time.time() + 3
        while time.time() < deadline:
            self.t.idle()
            if self.t.read32(MBOX_ADDR + MB["magic"]) == STUB_MAGIC:
                break
        else:
            raise SflashError("the stub did not start (no magic in the mailbox)")
        m = self._mbox()
        if m["version"] != STUB_VERSION or m["buf_addr"] != BUF_ADDR or m["buf_size"] != BUF_SIZE:
            raise SflashError(f"stub/tool mismatch: {m}")
        self.jedec, self.flash_size = m["jedec"], m["flash_size"]
        if self.flash_size == 0:
            raise SflashError(f"no SPI flash answering (JEDEC id 0x{self.jedec:06x}). "
                              "Check the tag's power; on variant B the panel shares the bus.")
        return m

    def _mbox(self):
        vals = self.t.read32(MBOX_ADDR, 14)
        return dict(zip(MB.keys(), vals))

    def run(self, cmd, addr=0, length=0, flags=0, timeout=None):
        if timeout is None:
            timeout = 10 + length / 20000
        self.t.write32(MBOX_ADDR + MB["addr"], addr)
        self.t.write32(MBOX_ADDR + MB["len"], length)
        self.t.write32(MBOX_ADDR + MB["flags"], flags)
        self.t.write32(MBOX_ADDR + MB["cmd"], cmd)
        deadline = time.time() + timeout
        while self.t.read32(MBOX_ADDR + MB["cmd"]) != 0:
            if time.time() > deadline:
                raise SflashError(f"stub did not finish command {cmd} in {timeout:.0f}s")
            self.t.idle()
        m = self._mbox()
        if m["status"] != 0:
            raise SflashError(
                f"command {cmd} at 0x{addr:06x}+{length}: {STATUS.get(m['status'], m['status'])}"
                f" (detail 0x{m['detail']:x})")
        return m["result"]

    # --- flash operations
    def read(self, addr, length, progress=None):
        out = bytearray()
        while len(out) < length:
            n = min(BUF_SIZE, length - len(out))
            self.run(CMD_READ, addr + len(out), n)
            out += self.t.read_block(BUF_ADDR, n)
            if progress:
                progress(len(out), length)
        return bytes(out)

    def crc(self, addr, length):
        return self.run(CMD_CRC_FLASH, addr, length)

    def dump(self, addr=0, length=None, progress=None):
        length = self.flash_size - addr if length is None else length
        a = self.read(addr, length, progress)
        b = self.read(addr, length, progress)
        if a != b:
            diffs = [i for i in range(length) if a[i] != b[i]]
            raise SflashError(
                f"the two reads differ at {len(diffs)} bytes (first 0x{addr + diffs[0]:06x}). "
                "The SWD link is unreliable: reseat the wires, try --speed 500.")
        on_chip = self.crc(addr, length)
        if on_chip != zlib.crc32(a):
            raise SflashError("the on-chip CRC disagrees with the data read. Try --speed 500.")
        return a

    def plan_write(self, addr, data, current):
        """Which sectors change. `current` = flash contents of the covered
        sectors, starting at the first sector boundary."""
        first = addr - addr % SECTOR
        end = addr + len(data)
        last = (end + SECTOR - 1) // SECTOR * SECTOR
        image = bytearray(current)
        image[addr - first:addr - first + len(data)] = data
        changed = []
        for s in range(first, last, SECTOR):
            o = s - first
            if image[o:o + SECTOR] != current[o:o + SECTOR]:
                changed.append((s, bytes(image[o:o + SECTOR])))
        return changed

    def write(self, addr, data, allow_protected=False, header_last=True, progress=None):
        if addr < 0 or addr + len(data) > self.flash_size:
            raise SflashError(f"0x{addr:06x}+{len(data)} is past the end of a "
                              f"{self.flash_size // 1024} KiB flash")
        first = addr - addr % SECTOR
        last = (addr + len(data) + SECTOR - 1) // SECTOR * SECTOR
        current = self.read(first, last - first)
        changed = self.plan_write(addr, data, current)
        prot = [s for s, _ in changed if s < PROT_END and s + SECTOR > PROT_START]
        if prot and not allow_protected:
            raise SflashError(
                "this write would change the product header / board record at "
                + ", ".join(f"0x{s:06x}" for s in prot)
                + ". Nothing was written. Use --allow-protected only if you mean it.")
        if header_last and len(changed) > 1 and changed[0][0] == first:
            # An interrupted write then leaves the image's header sector
            # untouched, rather than a valid header over half an image.
            changed = changed[1:] + changed[:1]
        flags = FLAG_ALLOW_PROTECTED if allow_protected else 0
        for i, (s, sector) in enumerate(changed):
            self.t.write_block(BUF_ADDR, sector)
            if self.run(CMD_CRC_BUF, 0, SECTOR) != zlib.crc32(sector):
                # The data was damaged on its way over SWD: retry once.
                self.t.write_block(BUF_ADDR, sector)
                if self.run(CMD_CRC_BUF, 0, SECTOR) != zlib.crc32(sector):
                    raise SflashError(f"data for 0x{s:06x} arrives corrupted over SWD "
                                      "(twice). Nothing was erased. Try --speed 500.")
            self.run(CMD_ERASE4K, s, 0, flags)
            self.run(CMD_PROGRAM, s, SECTOR, flags)
            if self.crc(s, SECTOR) != zlib.crc32(sector):
                raise SflashError(f"sector 0x{s:06x} does not read back correctly")
            if progress:
                progress(i + 1, len(changed))
        return [s for s, _ in changed]

    def verify(self, addr, data):
        bad = []
        first = addr - addr % SECTOR
        for s in range(first, addr + len(data), SECTOR):
            lo, hi = max(s, addr), min(s + SECTOR, addr + len(data))
            if self.crc(lo, hi - lo) != zlib.crc32(data[lo - addr:hi - addr]):
                bad.append(s)
        return bad


# ============================================================ decoding
PANELS = {0x14: "A53 122x250", 0x09: "A41 104x212"}


def describe_layout(hdr, rec):
    """Product header (0x38000) and board record (0x39000), as text."""
    lines = []
    if hdr[:2] == b"\x70\x52":
        off1, off2 = struct.unpack_from("<II", hdr, 4)
        lines.append(f"product header : ok, image banks at 0x{off1:06x} and 0x{off2:06x}")
        # Not an identification: whoever last reflashed the tag may have
        # rewritten these (tag 1 is a Type 4 showing Type-1-style offsets).
        if (off1, off2) in ((0x2000, 0x14000), (0x4000, 0x1F000)):
            lines.append("                 (offsets only - they do not identify the tag type)")
    else:
        lines.append(f"product header : NOT FOUND (reads {hdr[:4].hex(' ')})")
    if rec == b"\xff" * len(rec):
        lines.append("board record   : ERASED - ESL-213 firmware would assume variant B,")
        lines.append("                 A53 122x250. Wrong for Types 2/3/4/6 - restore it.")
    else:
        panel = PANELS.get(rec[0], f"unknown 0x{rec[0]:02x}")
        pinmap = "variant A pin map" if rec[1] == 0x01 else "built-in (variant B)"
        lines.append(f"board record   : panel {panel}, {pinmap}")
        lines.append(f"                 raw {rec[:16].hex(' ')}")
    return "\n".join(lines)


def describe_bank(h, where):
    if h[:2] != b"\x70\x51":
        return f"bank 0x{where:06x}: empty/invalid ({h[:4].hex(' ')})"
    valid = "valid" if h[2] == 0xAA else f"NOT valid (0x{h[2]:02x})"
    size, crc = struct.unpack_from("<II", h, 4)
    raw = h[12:28]
    ver = "(blank)" if raw in (b"\xff" * 16, b"\0" * 16) else raw.split(b"\0")[0].decode(errors="replace")
    return f"bank 0x{where:06x}: {valid}, id {h[3]}, {size} bytes, crc 0x{crc:08x}, version '{ver}'"


# ============================================================ CLI
def progress_bar(label):
    def show(done, total):
        pct = 100 * done // total
        print(f"\r  {label}: {pct:3d}% ", end="", file=sys.stderr, flush=True)
        if done >= total:
            print(file=sys.stderr)
    return show


def num(s):
    return int(s, 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--speed", type=int, default=400,
                    help="SWD clock, kHz (default 400: on the first tag 1000 never connected)")
    ap.add_argument("--sim", metavar="LIBSIM", help=argparse.SUPPRESS)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("info")
    p = sub.add_parser("dump"); p.add_argument("file")
    p.add_argument("--addr", type=num, default=0); p.add_argument("--len", type=num)
    p = sub.add_parser("crc"); p.add_argument("--addr", type=num, required=True)
    p.add_argument("--len", type=num, required=True)
    p = sub.add_parser("verify"); p.add_argument("file"); p.add_argument("--addr", type=num, required=True)
    p = sub.add_parser("write"); p.add_argument("file"); p.add_argument("--addr", type=num, required=True)
    p.add_argument("--backup", help="a full dump of THIS tag (required)")
    p.add_argument("--no-backup-check", action="store_true",
                   help="skip the backup requirement (bench use only)")
    p.add_argument("--allow-protected", action="store_true")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    a = ap.parse_args(argv)

    if a.cmd == "dump" and os.path.exists(a.file):
        print(f"error: {a.file} exists; not overwriting a backup", file=sys.stderr)
        return 2
    t = None
    for attempt in range(1, 7):
        try:
            t = SimTarget(a.sim) if a.sim else OpenOcdTarget(a.speed, verbose=a.verbose)
            break
        except SflashError as e:
            # The tag's firmware may be asleep between radio events, when the
            # debug port does not answer. Seen on the first tag: a connect can
            # fail and the next one succeed. Anything else is not retried.
            if "cannot read IDR" in str(e) and attempt < 6:
                print(f"no answer from the tag (attempt {attempt}), retrying...", file=sys.stderr)
                time.sleep(0.3)
                continue
            print(f"error: {e}", file=sys.stderr)
            if "cannot read IDR" in str(e):
                print("Check: tag powered? SWDIO/SWCLK not swapped? Try --speed 100.",
                      file=sys.stderr)
            return 2
    try:
        f = Flasher(t)
        if a.cmd == "check":
            ident = f.identify()
            print(f"{ident['chip']} rev {ident['revision']}  DPIDR 0x{ident['dpidr']:08x}  "
                  f"CPUID 0x{ident['cpuid']:08x}. Not halted, nothing changed.")
            return 0

        f.attach()
        print(f"stub running. flash JEDEC 0x{f.jedec:06x}, {f.flash_size // 1024} KiB",
              file=sys.stderr)

        if a.cmd == "info":
            hdr = f.read(0x38000, 64)
            rec = f.read(0x39000, 16)
            print(describe_layout(hdr, rec))
            if hdr[:2] == b"\x70\x52":
                for off in struct.unpack_from("<II", hdr, 4):
                    if 0 < off < f.flash_size:
                        print(describe_bank(f.read(off, 64), off))
        elif a.cmd == "dump":
            data = f.dump(a.addr, a.len, progress_bar("read"))
            with open(a.file, "wb") as out:
                out.write(data)
            print(f"wrote {a.file}: {len(data)} bytes, crc32 0x{zlib.crc32(data):08x}, "
                  f"sha256 {hashlib.sha256(data).hexdigest()}")
            print("read twice and CRC-checked on the tag: all three agree.")
            if data == b"\xff" * len(data) or data == b"\0" * len(data):
                print("WARNING: the dump is blank - suspect the flash wiring, not the tag.")
        elif a.cmd == "crc":
            print(f"0x{f.crc(a.addr, a.len):08x}")
        elif a.cmd == "verify":
            data = open(a.file, "rb").read()
            bad = f.verify(a.addr, data)
            print("match" if not bad else "differs in sectors: " + ", ".join(f"0x{s:06x}" for s in bad))
            return 1 if bad else 0
        elif a.cmd == "write":
            data = open(a.file, "rb").read()
            if not a.no_backup_check:
                if not a.backup:
                    raise SflashError("write needs --backup <full dump of this tag>")
                bk = open(a.backup, "rb").read()
                if len(bk) != f.flash_size:
                    raise SflashError(f"{a.backup} is {len(bk)} bytes; this flash is {f.flash_size}")
                live = f.read(PROT_START, PROT_END - PROT_START)
                if bk[PROT_START:PROT_END] != live:
                    raise SflashError(f"{a.backup} is not a dump of this tag "
                                      "(its product header / board record differ)")
            print(f"write {len(data)} bytes at 0x{a.addr:06x} from {a.file}")
            if not a.yes and input("type 'yes' to write: ").strip() != "yes":
                print("cancelled; nothing written")
                return 1
            sectors = f.write(a.addr, data, a.allow_protected, progress=progress_bar("write"))
            print(f"done: {len(sectors)} sector(s) changed and verified"
                  + ("" if sectors else " (flash already matched)"))
        print("Power-cycle the tag to boot its firmware again.", file=sys.stderr)
        return 0
    except SflashError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    finally:
        t.close()


if __name__ == "__main__":
    sys.exit(main())
