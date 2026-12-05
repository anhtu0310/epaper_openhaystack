# Technical notes: OpenHaystack on the DA14585 e-paper tag

Companion to [PORTING-LOG.md](PORTING-LOG.md). This file holds the evidence,
addresses and code sketches.

Source checked: `vendor/DA14585-ESL-213`, a shallow clone of
https://github.com/seriaTvT/DA14585-ESL-213 at commit
`6bd35b94b146aa28767c22a4d7691c0a92cbc3cf` (2026-09-13). It is GPL-3.0.

---

## 1. What the existing firmware is

- Renesas **SDK 6.0.22.1401**, DA14585, peripheral role, one connection.
  The SDK is not in the repo or on this machine (checked 2026-12-05).
- Builds with the LLVM Embedded Toolchain for Arm, via makefiles that e2 studio
  generates once. `arm-none-eabi-gcc` and `clang` are installed here;
  `JLinkExe` is not.
- Boots from flash through the secondary bootloader at product header
  `0x038000` (two image banks). `tools/flash.sh` writes bank 1, and the stock
  image stays in bank 2.
- Already has SUOTA (over-the-air update). After one SWD flash, later builds
  can go over BLE.

### Facts that matter for the port

| Item | Where | Value | Effect on Find My |
|---|---|---|---|
| Sleep mode | `src/config/user_config.h:96` | `ARCH_SLEEP_OFF` | CPU never deep-sleeps. Battery life is days, not months. |
| Low-power clock | `src/config/da14585_config_advanced.h:48` | `LP_CLK_XTAL32` | A 32 kHz crystal is present, so extended sleep is possible. |
| RAM retention | `da14585_config_advanced.h:233-235` | all 3 blocks retained | The framebuffer and state survive sleep. Sleep current is a little higher. |
| Address mode | `user_config.h:72` | `APP_CFG_ADDR_PUB` | Must change to `APP_CFG_ADDR_STATIC`. Find My puts key bytes in the MAC address. |
| Advertising | `user_config.h:105-108` | connectable, 687.5 ms, UUID + SUOTA data | Must be replaced or time-shared with the Find My packet. |
| Adv hook | `user_callback_config.h:184` | `.default_operation_adv = user_advertise_operation` | The place to start Find My advertising. |
| Static-addr hook | `user_callback_config.h:142` | `.app_on_generate_static_random_addr = default_app_generate_static_random_addr` | The place to give the stack the key-derived address. |
| `periph_init()` | `src/platform/user_periph_setup.c` | reads flash board record, `epd_gpio_init()`, `epd_spi_claim()`, `epd_init(true)` | SDK6 calls `periph_init()` after **every** wake from sleep. As written, sleep would re-read flash and re-init the panel every advertising event. This is the main blocker for sleep. |
| 1 Hz clock | `src/epd/epd_time.c:27,46` | `app_easy_timer(TICK_10MS…)` every second | Wakes the chip every second. This is acceptable, but one wake per minute would save more. |
| Panel refresh | `user_empty_peripheral_template.c` | ~2-3.4 s full refresh, once per minute by default | Probably the biggest power cost once the CPU sleeps. |
| Battery model | `user_empty_peripheral_template.c:186` | `BATT_CR2032` | Coin cell, about 220 mAh. |

### Flash map (512 KiB part, Types 2/3/4; Type 1 banks differ)

| Range | Use |
|---|---|
| `0x000000`-`0x003FFF` | empty on most types (bootloader on Type 7) |
| `0x004000`-`0x01EFFF` | image bank 1 (our firmware) |
| `0x01F000`-`0x037FFF` | image bank 2 (stock, or the previous OTA image) |
| `0x038000` | product header (bootloader reads it) |
| `0x039000` | **board record. Never erase it.** |
| `0x03F000` | face/template store (4 KiB) |
| `0x040000` | SDK bond database (4 KiB) |
| `0x041000`-`0x07FFFF` | **free, 252 KiB.** Proposed key store. |

At 28 bytes per key, 252 KiB holds about 9,200 keys. At one key per 15 minutes
that is about 96 days of rotation without repeating a key. The real limit will
be the key file size, not flash.

---

## 2. The Find My (OpenHaystack) packet

Taken from OpenHaystack's micro:bit firmware (`offline-finding/main.c`), which
macless-haystack's nRF5x firmware also follows.

Public key = 28 bytes (`key[0..27]`, the x-coordinate of a P-224 point).

**BLE address (random static), little-endian as the Dialog `struct bd_addr` stores it:**

```
addr[5] = key[0] | 0xC0     // top two bits must be 1 for "random static"
addr[4] = key[1]
addr[3] = key[2]
addr[2] = key[3]
addr[1] = key[4]
addr[0] = key[5]
```

**Advertising data, exactly 31 bytes, ADV_NONCONN_IND, no Flags field:**

```
1E            length 30
FF            manufacturer specific data
4C 00         Apple
12 19         offline finding, length 25
00            status byte
key[6..27]    22 bytes
key[0] >> 6   the 2 bits the address could not carry
00            hint
```

There is no room for the 3-byte Flags field. A connectable (`ADV_IND`)
advertisement, where the SDK adds Flags, cannot carry a full key. So the
Find My packet must go out as non-connectable advertising, and the web-UI
connectable advertising has to take turns with it.

---

## 3. Code sketch (SDK6). Untested: it has not been compiled because the SDK is not on this machine.

```c
/* findmy.c - minimal OpenHaystack beacon for SDK6 / DA14585 */
#include "app_api.h"
#include "app_easy_gap.h"   /* app_easy_gap_non_connectable_advertise_* */

#define FINDMY_KEY_ADDR   0x041000u   /* see flash map */
#define FINDMY_KEY_LEN    28
#define FINDMY_INTV_MS    2000

static uint8_t s_key[FINDMY_KEY_LEN];          /* loaded from flash at boot */

/* Hook: .app_on_generate_static_random_addr in user_callback_config.h.
 * Needs USER_CFG_ADDRESS_MODE = APP_CFG_ADDR_STATIC and user_gapm_conf.addr all
 * zero, so the SDK asks us for an address instead of using a fixed one. */
void findmy_static_addr(struct bd_addr *addr)
{
    addr->addr[5] = s_key[0] | 0xC0;
    addr->addr[4] = s_key[1];
    addr->addr[3] = s_key[2];
    addr->addr[2] = s_key[3];
    addr->addr[1] = s_key[4];
    addr->addr[0] = s_key[5];
}

void findmy_advertise_start(void)
{
    struct gapm_start_advertise_cmd *cmd =
        app_easy_gap_non_connectable_advertise_get_active();

    cmd->intv_min = cmd->intv_max = MS_TO_BLESLOTS(FINDMY_INTV_MS);
    cmd->info.host.mode = GAP_BROADCASTER_MODE;   /* so the stack adds no Flags; check on air */

    uint8_t *d = cmd->info.host.adv_data;
    d[0] = 0x1E; d[1] = 0xFF; d[2] = 0x4C; d[3] = 0x00;
    d[4] = 0x12; d[5] = 0x19; d[6] = 0x00;
    memcpy(&d[7], &s_key[6], 22);
    d[29] = s_key[0] >> 6;
    d[30] = 0x00;
    cmd->info.host.adv_data_len = 31;
    cmd->info.host.scan_rsp_data_len = 0;

    app_easy_gap_non_connectable_advertise_start();
}
```

Things to verify once it is compiled and on air (with nRF Connect or a sniffer):

1. The packet is exactly 31 bytes and has no Flags field added by the stack.
2. The address is random static and equals the key's first 6 bytes, top bits set.
3. Whether the SDK calls the static-address hook only once (at
   `GAPM_SET_DEV_CONFIG`). Key rotation must change the address at run time:
   stop advertising, send a new `GAPM_SET_DEV_CONFIG_CMD`, then restart. Whether
   the ROM stack accepts that while idle is **unverified**. A fallback is
   `GAPM_RESET` and full reconfigure. A last-resort fallback is a soft reset,
   but that loses the software clock.

---

## 4. Making sleep possible

`periph_init()` must split into two parts:

- **Cold boot only** (guard with a retained flag): `epd_board_check()`,
  `epd_geometry_init()`, `epd_init(true)`.
- **Every wake**: power the peripheral domain, `set_pad_functions()`,
  `GPIO_set_pad_latch_en(true)`, re-apply the panel GPIO directions from the
  stored map (`epd_gpio_init()` must not reset the panel).

Then set `app_default_sleep_mode = ARCH_EXT_SLEEP_ON`. Things to watch:

- The panel BUSY poll every 50 ms during a refresh keeps the chip awake through
  most of the ~2 s refresh. That is acceptable, because a refresh is rare.
- Use `app_validate_sleep` / `arch_force_active_mode()` around SPI-flash writes
  and around SUOTA.
- Make sure the panel's own deep-sleep command (`epd_sleep()`) runs after every
  refresh.

### Rough power budget (estimates; measure them)

| State | Rough average current | CR2032 (~220 mAh) life |
|---|---|---|
| Today: `ARCH_SLEEP_OFF`, connectable adv 687 ms | ~1-2 mA (guess) | about 5-9 days |
| Ext. sleep + Find My adv every 2 s, no display updates | ~10-20 µA | over a year (self-discharge dominates) |
| Same + full refresh every minute (~2.5 s × ~4 mA) | +~150 µA | about 1.5-2 months |
| Same + refresh once per hour | +~3 µA | many months |

The display refresh rate is the main lever once sleep works.

---

## 5. The ground station / key side

- **Original OpenHaystack**: macOS app plus a Mail plug-in. It does not work on
  recent macOS versions.
- **macless-haystack** (recommended): Docker, an Apple ID, and an Anisette
  server. `generate_keys.py` makes one or many keys per device and writes a
  binary file of N × 28-byte advertisement keys, which is the format proposed
  for `0x041000`. The web/Flutter frontend fetches the location reports.
- Reports only appear once an iPhone has passed nearby. Allow hours for the
  first test.

---

## 6. Reproduce what was checked

```sh
git clone --depth 1 https://github.com/seriaTvT/DA14585-ESL-213.git vendor/DA14585-ESL-213
grep -n app_default_sleep_mode vendor/DA14585-ESL-213/firmware/hema_epd_clock/src/config/user_config.h
grep -n CFG_LP_CLK vendor/DA14585-ESL-213/firmware/hema_epd_clock/src/config/da14585_config_advanced.h
grep -n "epd_init\|epd_board_check" vendor/DA14585-ESL-213/firmware/hema_epd_clock/src/platform/user_periph_setup.c
grep -n "0x03F000\|0x040000" -r vendor/DA14585-ESL-213/firmware/hema_epd_clock/src
```

---

## 7. Using a CMSIS-DAP / DAPLink probe instead of J-Link (2026-12-05)

**Probe here:** `lsusb` shows `c251:f001 Keil Software, Inc. CMSIS-DAP_LU`, and
OpenOCD reports `CMSIS-DAP: FW Version = 1.0` (v1/HID mode, with SWD and JTAG).
OpenOCD 0.12.0 is at `/usr/bin/openocd`. There is no pyOCD or probe-rs.

**Probe test, 2026-12-05.** Passive, `init` + `dap info` only, no halt:
```
Info : SWD DPIDR 0x1ba01477
Info : [da14585.cpu] Cortex-M3 r2p1 processor detected
Designer is 0x3d1, GigaDevice Semiconductor (Beijing) Inc
```
That is a GD32-class part, not the tag. A DA14585 should give DPIDR
`0x0bb11477` and a Cortex-M0. Re-run once the tag is wired:
`openocd -f tools/openocd/da14585.cfg -c "da14585.dap info" -c shutdown`.

**What works with OpenOCD alone:** connect, halt, memory and register access,
`load_image` into SysRAM (`0x07FC0000`), set SP/PC from the vector table, and
resume. This is HMCLOCK-EN's `Keil_5/openocd_da14585.cfg`
(https://github.com/terenceang/HMCLOCK-EN, commit `a424ca6`, cloned to
`vendor/HMCLOCK-EN`). It states that SYSRESETREQ does not re-run the ROM's
flash-to-RAM copy, so `reset halt` followed by an overwrite of RAM is
race-free. Confirm this on our tag.

**What does not work:** there is no OpenOCD flash driver for the external SPI
flash or the OTP, so `flash write_image` and `program` are unavailable. J-Link
does the same job only through Dialog's `jtag_programmer.axf` RAM loader.

**Plan: `tools/spiflash-stub`.** A bare-metal RAM helper built with the
installed `arm-none-eabi-gcc`, without the SDK.
- Mailbox in RAM: command (READ, ERASE_4K, PROGRAM, JEDEC_ID), flash address,
  length, status, and a data buffer of a few KB.
- OpenOCD Tcl loop: write the command, resume, poll the status, then
  `read_memory`/`dump_image` (dump) or `load_image` (write).
- Flash bus, from the ESL-213 README, the same on both board variants:
  SCK `P0_0`, CS `P0_3`, MISO `P0_5`, MOSI `P0_6`. Hold the panel CS (`P2_1`
  in both maps) high, because variant B shares the bus with the panel.
- Bit-banged GPIO keeps the stub independent of SPI-controller state. The GPIO
  and power-domain register addresses must be checked against the DA14585
  datasheet before use. They are not written from memory.
- Freeze the watchdog while the stub runs.
- Safety rails in the Tcl:
  - refuse any erase or program that touches `0x038000`-`0x039FFF` (product
    header and board record) unless forced;
  - read every dump twice and compare;
  - verify every write by reading it back.
- Install path:
  1. `mksuota.py` builds the bank image from our build and the tag's own dump.
  2. The stub writes it at the bank-1 offset read from the product header.
  3. Power-cycle the tag. Later updates go over SUOTA.

**Alternative:** HMCLOCK's "selflash". Its firmware, loaded into RAM, writes
itself into flash on first boot. That needs no stub, but it ties install logic
into the app and gives no way to make the initial backup dump, so the stub is
preferred.

### 7.1 Implementation status (2026-12-05)

`tools/sflash/`: `stub/{stub.c,mbox.h,stub.ld}`, `sflash.py`,
`test/{sim.c,sim.h,test_stub.c,test_sflash.py}`, `Makefile`, `README.md`.

- Stub: 1544 bytes. Vectors at `0x07FC0000` (SP `0x07FD0000`, reset
  `0x07FC0789`). Mailbox at `0x07FC0100` (NOLOAD). Code from `0x07FC0200`.
  Buffer at `0x07FC1000`, 32 KiB. Built with `-fno-jump-tables`, so it needs
  no libgcc. The linker asserts there is no `.data` and no `.bss`.
- Registers are from DA14585 datasheet rev 3.4
  (`docs/datasheets/DA14585-datasheet-rev3.4.pdf`): tables 135-137,
  200-232, 248, 425-429 and 445.
- Commands: JEDEC, READ, ERASE4K (with blank check), PROGRAM (page-split,
  per-page verify), CRC_FLASH, CRC_BUF, RDSR. The stub refuses
  `0x38000-0x39FFF` unless `FLAG_ALLOW_PROTECTED` is set.
- Identity gate in `sflash.py`, before halting: DPIDR `0x0BB11477`, CPUID
  part `0xC20`, and `CHIP_ID1..3` = "585" or "586".
- Tests: `make test` gives 4241 C checks and 18 Python tests, all OK.
  Mutation check: wrong sampling edge gives 4116 failures; no page split gives
  5; no protection gives 5.
- Real probe: `sflash.py check` read DPIDR `0x1ba01477` (the GD32) and
  refused. OpenOCD 0.12 needs `gdb_port`/`tcl_port` with underscores; fixed.
- Untested on the DA14585:
  - `halt` while the vendor firmware sleeps;
  - stub start-up;
  - bit-bang timing on real pins;
  - transfer speed over CMSIS-DAP v1 (HID).

### 7.2 First tag, 2026-12-05 (tag 1)

- SWD at 1000 kHz: `Error connecting DP: cannot read IDR`, 10/10 tries. At
  400 kHz it connected on try 3, and every later run connected first time.
  `sflash.py` now defaults to `--speed 400` and retries "cannot read IDR" up
  to 5 times.
- `check`: DA14585 rev A, DPIDR `0x0bb11477`, CPUID `0x410cc200`.
- `info`: JEDEC `0xa14013`, 512 KiB. Product header `70 52 00 00 00 20 00 00
  00 40 01 00` gives banks `0x002000`/`0x014000` (Type 1 layout). Board record
  at `0x39000` is all `FF` (variant B, A53 122x250).
- `dump`: 165 s at 400 kHz (two reads plus on-chip CRC).
  `backups/tag1-type1-as-received.bin`, crc32 `0x04568871`, sha256
  `2b1df980f7a39ab07d063e8ca582a4340eef33110591b4e5024ff5240f1a26a5`.
  `verify` against the tag: match, 17 s.
- Contents:

  | Range | Content |
  |---|---|
  | `0x000000`-`0x0018FF` | legacy `70 50` header and data. Type 1 boots from OTP, so it is ignored. |
  | `0x002000` bank 1 | header `70 51 aa 01`, size 0xFC00, crc `0x656b19fb` (matches). HMCLOCK-EN version marker `79 13 A5 F9 86 EC 5A 06` at `0x00d074`, version 5. Data ends at about `0x011d00`. |
  | `0x014000` bank 2 | header `70 51 aa 02`, crc `0x9e8a0c8f`. Does not match crc32 of any prefix. Header bytes 28-31 are `05 00 0f a5`. Strings show another e-paper clock firmware. Data ends at `0x020000`. |
  | `0x038000` | product header |
  | `0x039000`, `0x03F000`, `0x040000`-`0x07FFFF` | erased |

  388 KiB is erased in total.
- Implication for ESL-213 `mksuota.py`: it copies "the stock bank header" from
  the dump. Here the bank headers are HMCLOCK's, not the vendor's. Check what
  `mksuota.py` takes from them before building an image.

## 8. SDK 6.0.24.1464 vs 6.0.22.1401 (2026-12-05)

Source: https://lpccs-docs.renesas.com/UM-B-118_DA14585-DA14531_SDK_Porting_Guide/SDK-6_Arch/SDK-6_Arch.html,
section 2.2 "Key Updates in SDK6.0.24" (Porting Guide rev 3.1, 09-May-2025).
It lists:
- `mkimage` image signing (uECC);
- secondary bootloader booting signed multi-images;
- SUOTA anti-rollback;
- Secure Storage API.

Nothing about linker scripts, startup, toolchain, or app_easy/adv APIs.

ESL-213's version dependencies:
- default paths in `tools/build.sh:61` and `tools/sync.sh:47-48` (overridable
  with `LOCAL_PROJ`);
- `tools/gen_e2studio_project.py`, which asserts on `.project`/`.cproject`
  anchors from `prox_reporter`, and patches
  `sdk/common_project_files/ldscripts/ldscript_DA14585_586_e2s.lds.S`
  (byte to word counts for `__cmsis_start()`). It exits loudly if the
  `LONG (...)` text is missing.

Checklist once the SDK is unpacked:
1. Read the 6.0.24 ldscript startup tables together with the code that
   consumes them (`startup_DA14585.c`, then `__PROGRAM_START`, then CMSIS
   `__cmsis_start`). Apply the patch only if the ldscript still emits byte
   counts AND the consumer still treats them as word counts (`wlen`).
2. Regenerate `e2studio/` from 6.0.24 `prox_reporter`.
3. Check the SUOTA anti-rollback config flag and its default, and the image
   header fields the 6.0.24 receiver writes. The Type 1 tag boots from the
   vendor OTP bootloader, which must still accept the bank header.
4. Check that Secure Storage and signing are opt-in and off by default.

### 8.1 Checklist results on the unpacked SDK (2026-12-05)

SDK: `sdk/DA145xx_SDK/6.0.24.1464`. Zip sha256
`0295f9d00435f6a5558a4f22d0927e195aa6b54cb402c5cd7840762cc547649f`, 3760
files, no absolute or `..` entries.

1. `sdk/common_project_files/ldscripts/ldscript_DA14585_586_e2s.lds.S:100-120`:
   - copy table: `LONG ((__data_end__ - __data_start__)/4)`;
   - zero table: `bss` and `ret_data` are `/4`;
   - TRNG is a byte count, but only under `#if CODE_LOCATION_OTP`.

   The consumer is CMSIS 5.9.0 `cmsis_gcc.h:131` `__cmsis_start` (`wlen`),
   and prox_reporter's e2studio includes `CMSIS/5.9.0/CMSIS/Core/Include`.
   ESL-213 sets `CFG_CODE_LOCATION_EXT` (da14585_config_advanced.h:257).
   **Fixed upstream for our config: skip the ESL-213 ldscript patch.**
   `gen_e2studio_project.py` would `SystemExit("cannot find LONG (__data_end__
   - __data_start__)")`. Patch it to accept `LONG ((expr)/4)` as fixed.
2. All 3 anchors in `prox_reporter/e2studio/.cproject` are found. All 8 linked
   SDK sources exist.
3. SUOTA: the new `app_suotar_cb.on_suotar_version_check`
   (app_suotar.h:371) is only called if non-NULL (app_suotar.c:727). ESL-213's
   `user_app_suotar_cb` sets only `.on_suotar_status_change`, so it is NULL
   and anti-rollback is off. Keep it so: `default_suotar_on_version_check`
   parses an SDK version string and would reject "U1-W10".
   `image_header_t` is unchanged at 64 bytes.
4. Toolchain: `prox_reporter/e2studio` is "LLVM for ARM"
   (`com.renesas.cdt.managedbuild.llvm.arm.toolchain.Id`).
   `prox_reporter/Eclipse` is "Cross ARM GCC". If we take the GCC route,
   re-check the pair `ldscript_DA14585_586.lds.S` /
   `boot/GCC/startup_DA14585_586.S`.

## 9. GCC build (2026-12-05)

`firmware/gcc/`: `Makefile`, `sources.mk` (72 SDK sources from ESL-213
`.project`, DA14585 exclusions applied, LLVM `boot/LLVM/startup_DA14585.c`
replaced by `boot/startup_DA14585_586.c` as in Renesas' GCC prox_reporter),
`includes.mk` (147 dirs from ESL-213 `.cproject`; `spi_hci` and `generate`
dropped because absent), `fix_ldscript.py`, `check_startup.py`.

- Toolchain: arm-none-eabi-gcc 14.2.1.
- Flags (Renesas GCC example): `-mcpu=cortex-m0 -mthumb -Os -g3 -std=gnu99
  -fsigned-char -ffunction-sections -fdata-sections -flto`, force-include
  `da1458x_config_basic.h`, `da1458x_config_advanced.h` and `user_config.h`
  (as ESL-213).
- Link: `--gc-sections --specs=nano.specs --specs=nosys.specs
  -l:da14585_586.lib`, with `-L` for `system_library/output/Keil_5` and
  `common_project_files/misc` (`da14585_symbols.lds`).
- Default `DEFS=-DEPD_SUOTA=1` (= build.sh default).
- SDK 6.0.24 GCC defect: `ldscript_DA14585_586.lds.S` emits byte counts.
  The consumer, `startup_DA14xxx.c:281` `__PROGRAM_START`, is CMSIS 5.9.0
  `__cmsis_start` (`wlen`). The GCC asm `startup_DA14585_586.S` is not used.
  `fix_ldscript.py` converts to `((x)+3)/4` and fails if any of the 4
  patterns is missing.
- `make check-startup` on the ELF:
  - copy `.data` 60 B, table 15 words;
  - zero `.bss` 17092 B, table 4273;
  - zero `.ret_data` 2028 B, table 507;
  - all OK.
- LTO failure fixed: the `ldr r1, =HardFault_HandlerC` / `=NMI_HandlerC`
  literals in naked handlers (`startup_DA14xxx.c`) ended up 0x5000+ bytes
  away in the single ltrans unit ("invalid offset, value too big"). The
  startup file, chacha20.c and jump_table.c are built without `-flto`.
- `ld` "Forcing branch to absolute symbol in Thumb mode" (da14585_586.lib
  smpc_util.o into ROM): 12 `bl` sites to 5 ROM symbols checked in the `.lst`,
  all targets equal the symbol addresses. Benign.
- Size: text 47048, data 1288, bss 24760; `.bin` 48336 B. The Type 1 bank 1
  window is 0x2000-0x14000 (72 KiB).
- Boot-time flash writes: none. `epd_cmd_load_default()` does not set
  `s_dirty`, so `epd_persist_if_dirty()` writes nothing until a client pushes
  a script. A RAM test (`ram_load_run`) is flash-safe.

## 10. Product-driven design notes (2026-12-05)

- Pin use, variant B (`epd_ssd1680.h:556-575`): SCK P0_0, SDA P0_6, DC P0_5,
  RST P0_7, BUSY P2_0, CS P2_1, PWR P2_3. Flash: P0_0/P0_3/P0_5/P0_6. SWD
  P1_4/P1_5.
- Button candidate: **P0_4**. It is UART2 TX when CFG_PRINTF is on (off
  here). HMCLOCK's board notes put it on test pad TP7 (pin 6 of QFN40).
  Confirm by continuity on the Type 1 board. Wiring: button to GND, internal
  pull-up. The wake-up controller (wkupct_quadec) can use any GPIO.
- Pages: 122x250 at 1 bpp is about 3.8 KB, one 4 KiB sector per page. Free
  flash: 0x040000-0x07FFFF is erased on tag 1, so keys and pages go there
  (exact layout TBD).
- Vietnamese: render on the phone into 1 bpp bitmaps (the existing ESL-213
  image path, `handle_img_write`, plus the web UI's dithering). No on-tag
  fonts.

## 11. Correction: tag 1 is Type 4 (2026-12-05)

The user identified it from the ESL-213 docs. Type 4 is variant B with an A41
104x212 panel (`flash.sh --record a41-b`: +0x00 = 0x09, +0x01 = 0xFF built-in
map). Section 7.2's "Type 1 layout" was an inference from bank offsets
`0x2000/0x14000` plus the erased record. Both are consistent with a prior
reflash (HMCLOCK was installed), so neither identifies the type.

Consequence: ESL-213 `epd_board_decode()` treats an erased record as the A53
122x250 built-in, which would give the wrong geometry on this panel. Fix
options:
- write the `a41-b` record (`sflash.py write --allow-protected`; the sector
  is erased, so no information is lost);
- or change the firmware default for an erased record.

Waveform: A41 lots differ (`tag_types.h:44-47`: N192QB4 7 steps,
N194NM1 10 steps). OTP (`-DEPD_INIT_FROM_OTP=1`) drives every lot and is
temperature compensated. Refresh only on button press, so prefer OTP.

`sflash.py` `describe_layout`: removed the type guess from bank offsets; an
erased record now prints a warning. Backup renamed to
`backups/tag1-type4-as-received.bin` (sha256 unchanged).

## 12. Board record write + first RAM run (2026-12-05)

Record:
- `firmware/records/a41-b.bin` = `mksuota.board_record('a41-b')` =
  `09` + `ff`x15.
- Written with `sflash.py write --addr 0x39000 --backup
  backups/tag1-type4-as-received.bin --allow-protected --yes` ->
  "1 sector(s) changed and verified".
- `info`: "panel A41 104x212, built-in (variant B)".
- `verify --addr 0 <backup>`: "differs in sectors: 0x039000" only.
- `epd_board_decode()`: rec[0] 0x09 -> EPD_BOARD_PANEL_A41; rec[1] != 0x01
  -> default (built-in) pin map.

`tools/openocd/da14585.cfg` `ram_load_run` now does: `reset halt`; `mwh
0x50003300 0x8` (SET_FREEZE_REG FRZ_WDOG); `mwh 0x50000012 0xA2` (SYS_CTRL:
REMAP_ADR0=2, PAD_LATCH_EN, DEBUGGER_ENABLE); load_image; SP/PC from the
vectors; resume. This is the same sequence as SDK `misc/sysram_case23.ini`.
The firmware resumes the watchdog (`arch_system.c:1621 wdg_resume`).

Observed:
- After `reset halt`, pc=0x07fc0788, msp=0x07fd0000: the stub's vectors, so
  REMAP=2 and RAM survived SYSRESETREQ, as HMCLOCK noted.
- Image segments are all inside 0x07FC0000-0x07FD7BF0; the last
  (0x07fd4808) is NOLOAD.
- SP=0x07fd09a0, PC=0x07fc7af1 (Reset_Handler).
- BLE (host hci0, `bluetoothctl scan`): `Tag-6861E4` at 18:BC:5A:68:61:E4,
  service UUIDs 0xFEF5 (Dialog SUOTA) and 677fb260-... (ESL-213 custom).
- PC samples, two halts 0.7 s apart: PC=0x07fc7576 (`main+0x8b6`, the
  instruction after `wfi` in the idle loop), IPSR=0, LR=0x07f1b755 (ROM
  `ke_sleep_check`). Healthy idle.

## 13. Blank-screen diagnosis (2026-12-05)

RAM run of the default build (`-DEPD_SUOTA=1`, Waveshare 7-step). The state
was read by halting and reading .data/.bss (symbols from `nm -S`):
- s_verdict=1 (AGREES), epd_pins_from_board=1, epd_width=104,
  epd_height=212.
- s_pin = P2_1, P1_1, P0_7, P0_0, P0_6, P0_5, P2_0, P2_3. This is the same as
  HMCLOCK-EN `user_periph_setup.c:78-84`.
- s_last_jedec=0xA14013, s_script_len=160, epd_last_paint=2 (FULL).
- **s_poll_count=4**, i.e. BUSY dropped within about 200 ms
  (EPD_POLL_DELAY = 50 ms).
- This matches `tag_types.h`: "A 7-step table on the 10-step controller runs
  zero frames and leaves the glass blank".

Rebuilt with `-DEPD_SUOTA=1 -DEPD_INIT_FROM_OTP=1` (48120 B; startup check
OK). After the RAM run: epd_last_paint=2, **s_poll_count=73 (about 3.65 s)**.
That is consistent with lot E213A41N194NM1 (OTP 3642 ms, 10-step), which is
unconfirmed until the user reads the ribbon. The Makefile default DEFS now
includes `-DEPD_INIT_FROM_OTP=1`.

## 14. Find My step 1: fixed key (2026-12-05)

Files:
- `firmware/hema_epd_clock/src/findmy.{h,c}`: key-store format, loader
  (claims the bus via epd_store_flash_claim, bitwise CRC-32), address and
  payload builders.
- `tools/findmy/genkeys.py`: `secrets.randbelow(n-1)+1` over the P-224 order;
  skips a '/' in the first 7 base64 chars of the hash, like macless-haystack.
  Writes `.keys`, `_devices.json` (macless-haystack TEMPLATE layout: last key
  leads, the others are additionalKeys), `_keyfile` (count byte + keys) and
  `_flash.bin`. Output dir 0700, private files 0600, refuses to overwrite.
- `tools/findmy/test_findmy.py`: builds findmy.c with -DFINDMY_HOST_TEST
  against a Python-supplied flash. 5 tests pass. Gotcha: one copy of the .so
  per case, because dlopen dedups hard links by inode, so findmy_load's cache
  leaked between cases.

App glue (`user_empty_peripheral_template.c`):
- `USER_CFG_ADDRESS_MODE` = `APP_CFG_ADDR_STATIC`, with
  `user_gapm_conf.addr` all zero, so app.c calls
  `app_on_generate_static_random_addr` → `user_generate_static_random_addr`
  → `findmy_load()` plus the key-derived address, or the SDK default when
  there is no key.
- `user_advertise_operation`: in the beacon phase with key OK →
  `findmy_beacon_start()`. Otherwise the ESL-213 connectable path, and it
  arms `FINDMY_SETUP_SECS` (60 s).
- On timeout: `app_easy_gap_advertise_stop()`, then
  `user_on_adv_undirect_complete(GAP_ERR_CANCELED 0x44)` starts the beacon.
  The SDK `..._with_timeout_start` is not used, because its handler calls
  the callback straight after sending the cancel.
- `user_on_connection` ends the setup phase, so the tag beacons after the
  disconnect.
- `findmy_beacon_start`: `app_easy_gap_non_connectable_advertise_get_active()`,
  then mode = `GAP_BROADCASTER_MODE` (no Flags, 31 bytes allowed per the
  app.c assert), intv = `MS_TO_BLESLOTS(2000)`, adv_data from
  `findmy_make_adv`, scan_rsp_len = 0.
- `findmy_diag` (volatile; read over SWD): undirect_status, nonconn_status,
  beacon_starts, setup_timeouts.

Tag:
- New reference dump `backups/tag1-type4-with-record.bin` (crc32
  0x3fef9104, sha256 10c3d109…). It differs from as-received only at 0x39000.
  `sflash write` requires the backup's 0x38000-0x3A000 to match the live
  flash, which is why the new dump was needed.
- `keys/keychain1/keychain1_flash.bin` (44 B) written at 0x041000 and
  verified.
- Beacon key 0: address <key-0 address>.

RAM run results:
- t < 60 s: `Tag-XXXXXX` at <key-0 address>, services 0xFEF5 + ESL custom.
- After 70 s: findmy_diag = 44 ff 01 01.
- A plain `bluetoothctl scan on` does NOT list it. Linux general discovery
  drops adverts with no LE discoverable flags. Use `menu scan; transport le;
  duplicate-data on; back; scan on` (a discovery filter, i.e. service
  discovery).
- With the filter: ManufacturerData 0x004c = `12 19 00 <22 key bytes> <bits> 00` (exact bytes: keys/keychain1),
  which equals genkeys' predicted payload[4:]. bluetoothctl printed one stray
  `00` line after the 27 bytes. The AD length byte (0x1E) bounds the field
  at 27, so it is treated as a display artefact; recheck with btmon (root)
  if it matters.

## 15. No clock; flash install; boot from flash (2026-12-05)

macless-haystack requirements (its README, fetched 2026-12-05): Docker,
Python3/pip, an Apple ID with 2FA where "Only sms/text message as second factor
is supported". No Mac and no iPhone are needed. The frontend imports
`PREFIX_devices.json`.

`EPD_CLOCK` (user_config.h, default 0):
- gates `epd_on_second` and both `epd_time_init()` calls (boot and
  connection);
- `epd_cmdparser.c` gets static DEFAULT_FACE_LOW/HIGH ("KEYCHAIN" scale 3,
  "no pictures yet").
- `epd_time_now()` stays 0. It is only used by the EPD_PARTIAL sweep (off) and
  by `epd_slot_now`.
- RAM run: after 75 s, s_secs=0 and s_poll_count=73 (one boot refresh).

Image bank (`firmware/gcc/make_bank.py`, `make bank DUMP=`):
- imports `mksuota.build_header` (synthesised header, version = HEMA-COMPAT
  "U1-O", timestamp = crc) and `bootloader_picks`;
- locates the product header in the dump, computes the other bank's validity,
  and picks the smallest id that wins.

Before the write (dump tag1-type4-with-record):
- bank1 0x2000: id 1, size 64512, CRC OK (HMCLOCK v5);
- bank2 0x14000: id 2, size 64512, CRC BAD.

Written: `bank2.bin` (64 + 48704 B, id 2, crc 0xf65b4bac) at 0x14000, 12
sectors verified. `info`: bank 0x014000 valid, id 2, 48704 B, version 'U1-O'.

Boot from flash without a power cycle:
- Datasheet rev 3.4 §POR/HW/SW reset: only POR and HW reset run the BootROM.
  SW reset (AIRCR or SYS_CTRL_REG[15]) restarts at whatever REMAP_ADR0 maps
  to 0.
- So: halt; `mww 0x07FC8000 0xDEADBEEF` (marker inside the image);
  `mwh 0x50000012 0x00A0` (REMAP=0 → ROM, keep DEBUGGER_ENABLE and
  PAD_LATCH_EN); `mwh 0x50000012 0x80A0` (SW_RESET).
- After 6 s: 0x07FC8000 = 0x70072702 (= image word at offset 0x8000) and
  SYS_CTRL = 0xAA (the bootloader set REMAP=2). So ROM → OTP bootloader →
  bank 2 ran.
- Then: `Tag-XXXXXX` connectable; after 70 s ManufacturerData 0x004c equal to
  the prediction; findmy_diag 44 ff 01 01; s_secs 0.
- Not yet observed: a true power-on reset (needs the user).

Power: ESL-213 is still `ARCH_SLEEP_OFF`, so the CPU idles in WFI and never
uses extended sleep. Battery life is days.

## 16. Sleep, button, page store, phone page (2026-12-05)

### Sleep
- `user_config.h`: `app_default_sleep_mode = ARCH_EXT_SLEEP_ON` (`-DKC_NO_SLEEP=1`
  restores ARCH_SLEEP_OFF for bench work).
- `keychain.c` `kc_awake_hold/release`: refcount → `arch_set_sleep_mode(ARCH_SLEEP_OFF)`
  / back to the default. Held by `epd_panel_acquire()` (start of `epd_begin_refresh`,
  after the s_suota / s_refreshing / empty-script checks) and released by
  `epd_panel_release()` on every exit: empty script, `EPD_PAINT_NONE`, and poll
  completion with nothing queued. SUOTA holds for the whole session
  (`epd_suota_begin/end`); a refresh it abandons keeps its hold until the
  session's closing repaint ends.
- Panel power (`epd_ssd1680.c`): `epd_gpio_off_init()` at boot (no panel init at
  boot any more), `epd_power_on()` = gpio init + SPI claim + 10 ms + `epd_init(true)`,
  `epd_power_off()` = deep sleep cmd 0x10/0x01 then all lines low, BUSY pulled
  down. `epd_pins_restore()` re-applies whichever state after flash access/wake.
- `periph_init()` runs on every wake. A `static bool s_ready` splits the first-boot
  path from wake: on wake only `epd_pins_restore()` (if the board is readable) and
  the pad latch. `set_pad_functions()` also drives flash CS P0_3 high (lost in
  sleep otherwise → input pull-down → flash selected) and configures the button.
- `epd_store.c flash_bus_release()`: `spi_flash_power_down()` first, then
  `epd_pins_restore()` instead of `epd_spi_claim()`.
- Measured via SWD (`kc_diag.sleeps`, RAM build, then flash build): beacon phase
  +5 per 10 s (= one per 2 s advert); `awake_holds` 0 between refreshes; refresh
  still 73 polls; Find My bytes unchanged. No current measurement yet.

### Button (P0_4, INPUT_PULLUP, to GND)
- `wkupct_enable_irq(P0_4, polarity low, 1 event, 30 ms debounce)`. The ISR
  only sets a flag. `kc_on_system_powered()` (app_on_system_powered) starts a 50 ms
  `app_easy_timer` poll. `kc_btn_poll` reports LONG once at 1500 ms while held,
  SHORT on an earlier release; on release the wkupct is re-armed.
- `user_callback_config.h`: `.app_on_system_powered = kc_on_system_powered`,
  `.app_going_to_sleep = kc_going_to_sleep`.
- Short: `KC_OP_NEXT` (or leave drawing mode if not connected). Long: drawing mode
  on/off.
- Drawing mode: shows a script screen (ROTATE 270, "DRAWING MODE", device name);
  if beaconing, sets `s_beacon_phase=false` and `app_easy_gap_advertise_stop()` →
  `user_on_adv_nonconn_complete(GAP_ERR_CANCELED)` → `user_advertise_operation()`
  connectable, with `s_setup_timer = KC_DRAW_SECS (180 s)` → `findmy_setup_timeout`.
  End (timeout/disconnect/button): `kc_draw_ended()` restores the page if the
  draw screen is still on the glass.
- Bench test without a button: P04_MODE_REG (0x5000300E) 0x100 → 0x200 (pull-down)
  makes the pin read low without driving it.
  - `-DKC_NO_SLEEP=1 -DFINDMY_SETUP_SECS=20` build: a 2.2 s fake hold →
    presses_long 1, nonconn_status 0x44, connectable, status flags drawing=1;
    upload + PAGE_SAVE(5) OK; disconnect → beacon_starts 2, bytes correct;
    0.3 s fake presses → current 5 → 7 → 3.
  - Sleep build: a single write mostly lands while the peripheral domain is off
    (no effect; writes do not fault). Rewriting 0x200 for 2.5 s (792 writes) →
    presses_short 2, pages 3 → 5 → 7, result 0, sleep resumed. Two shorts
    because each wake's `periph_init` re-applies the pull-up; a real button
    holds the pad low.

### Page store
- 16 × 4 KiB sectors from 0x042000 (keys at 0x041000). Header "PG01", u16 w, u16
  h, u16 len, u16 0xFFFF, u32 crc32 (zlib); bitmap at +16. Bitmap written and
  verified first, header last; `slot_valid` re-checked after writing.
- Page operations never run in a BLE callback: `kc_queue()` + `kc_op_cb()` retries
  every 100 ms while `s_refreshing`; refused (`KC_ERR_BUSY`) during SUOTA.
- Commands on CMD_CHAR (one per write, intercepted before the script parser so
  they do not reset `s_image_mode`): `PAGE_SAVE(n)` (requires a complete
  uploaded image, saves `epd_framebuffer`), `PAGE_SHOW(n)`, `PAGE_DEL(n)`,
  `PAGE_NEXT()`.
- Status grows to 26 bytes (`EPD_RUNTIME_STATUS_LEN = EPD_STATUS_LEN + 12`):
  [20] slots 16, [21] current (0xFF none), [22-23] mask, [24] last result
  (kc_res_t; 0xFE pending, 0xFF none), [25] flags: bit0 drawing mode, bit1
  Find My key OK, bit2 image shown.
- Boot: `kc_pages_scan()`, first valid page shown as framebuffer, else the
  default face.
- Host tests `tools/findmy/test_keychain.py` (9, pass): header layout/roundtrip,
  rejects (other panel, length, erased, oversize), next-page wrap, button
  short/long/once/idle/overflow.

### Tools
- `tools/keychain_ble.py` (bleak, in `tools/.venv`): several steps over one
  connection (`status`, `upload <slot> <png|test>`, `show`, `next`, `delete`,
  `raw`). The image is packed landscape → native with px = y, py = H−1−x (the
  firmware's ROTATE 270). One connection, because connecting ends the
  connectable window.
- `bluetoothctl` lost track of the tag after `remove` in a 10 s scan; a 20 s LE
  scan finds it.
- Test pages written to flash: slot 3, slot 5 (test pattern), slot 7 (Vietnamese
  "Xin chào!", rendered with DejaVu Sans Bold by Pillow).

### Phone page `web/index.html`
- Single file, no external resources. Web Bluetooth `requestDevice({filters:
  [{services:[CMD_SERVICE]}], optionalServices:[IMG_SERVICE]})`.
- Landscape canvas H×W (212×104), kept strictly 1-bit (threshold after each
  stroke). Text uses the system fonts (Vietnamese OK). Photos: cover-fit plus
  Floyd–Steinberg dithering. `packFrame()` uses the same mapping as the PC tool.
- Upload: 20 B `writeValueWithoutResponse`, wait for `refreshing == 0`, then
  `PAGE_SAVE(n)`, poll the result. Thumbnails in localStorage keyed by
  tag name + geometry + slot.
- Checked: `node --check` on the script. Not yet run in a browser against the
  tag.

### Flash install
- `make bank DUMP=../../backups/tag1-type4-with-record.bin` → id 2, 52176 B,
  crc 0x4577704f; written at 0x14000 (13 sectors verified). `info`: bank 1 id 1
  valid (fallback), bank 2 id 2 valid 'U1-O'.
- ROM restart (`mwh 0x50000012 0x00A0; 0x80A0`; OpenOCD then reports "Failed to
  write memory at 0x50000014", which is expected because the reset cuts the
  access): marker → 0x4ca19407 = new image word at 0x8000. kc_diag.pages 3,
  current 3, poll 73, then beacon at 60 s (findmy 44 ff 01 01) and sleeping.

## 17. GitHub, Apple-side checks, beacon logger, resume commands (2026-12-05)

### Repository
- https://github.com/anhtu0310/epaper_openhaystack (public, `main`). Pushed over
  SSH as anhtu0310 (key ~/.ssh/id_ed25519). The `gh` CLI is not installed.
  Commits use `anhtu0310@users.noreply.github.com`.
- `.gitignore`: keys/, backups/, sdk/, docs/datasheets/, firmware/gcc/build*/,
  tools/sflash/build/, tools/.venv/, logs/, __pycache__.
- Submodules: vendor/DA14585-ESL-213 @ 6bd35b9, vendor/HMCLOCK-EN @ a424ca6.
- Licence GPL-3.0 (ESL-213 is GPL-3.0).
- The notes are redacted before publishing: the key-0 address → `<key-0 address>`,
  `Tag-58D8C5` → `Tag-XXXXXX`, payload → `<22 key bytes>`. Real values: keys/keychain1.
- Phone page moved web/index.html → docs/index.html (GitHub Pages: branch main,
  folder /docs). It shows an `isSecureContext` error when opened over plain http.
  File:// in desktop Chrome works (user confirmed).

### OpenHaystack Mac app (v0.5.3, seemoo-lab, main branch source)
- `AccessoryController.importAccessories()`: JSON (JSONDecoder) or plist array of
  `Accessory`. Required: `name` String, `id` Int, `privateKey` Data (base64; the
  raw P-224 scalar, `BN_bin2bn`). Everything else is optional.
  keychain1_devices.json has these, so it imports as is.
- Reports are fetched for all accessories (`fetchReports(for: self.accessories)`).
- List dot (`AccessoryListEntry.swift:76`): green = `isNearby` (the Mac's own BLE
  scan matched `getAdvertisementKey()[6...]` within 120 s,
  `AccessoryNearbyMonitor`); orange = `isActive`; red otherwise.
  The user's keychain showed green.
- Search-party token: `ReportsFetcher` directly, else the settings token, else
  the Mail plug-in (`useMailPlugin`). The README requires macOS 11; the Mail
  plug-in does not load on macOS 14+.
- iOS 18.2: finders accept only random static addresses (Chapoly1305/FindMy
  README). Ours sets addr[5] |= 0xC0, so it is random static.
- Status: after 1 h with an iPhone 7 (iOS ≤ 15.8) nearby, no report. Not yet
  diagnosed (finder settings vs the app's fetch path).

### tools/beacon_log.py
- bleak 3.1.0, BlueZ. `bluez={"filters": {"DuplicateData": True}}`, because bleak
  sets DuplicateData False by default, which suppresses repeated identical
  adverts.
- Devices: keys/*/*_flash.bin (FMK1 blob) and keys/*/*.advkey (base64 adv key per
  line). Options: `--keys`, `--adv-key L=B64`, `--only`. Address =
  key[0]|0xC0, key[1..5].
- Check: md[0]==0x12, md[3:25]==key[6:28], (md[25]&3)==key[0]>>6.
- Measured: keychain gaps 2.00 s (multiples when missed); RSSI −40…−58 dBm at
  ~1 m. ESP32 node: 4 packets in 30 s, shortest gap 4.01 s.

### Grey levels (planned, approved, not started)
- SSD16xx 4-grey: RAM 0x24 (BW) + 0x26 (RED) as 2 bits per pixel, and a custom LUT
  whose LUT0..LUT3 drive the four combinations. The driver already supports
  custom 10-step LUTs (`EPD_LUT_STEPS == 10`, group-major), as measured on A41.
- Plan: a build flag (e.g. `EPD_GREY=0` by default), a 2-plane upload, the page
  format extended (2 sectors per grey page, or a separate area above 0x52000),
  and a phone-page option. Tune on the bench with one test image first.
- Normal B/W refreshes keep the OTP waveform.

### Resume commands
```
make -C firmware/gcc                                   # build (sleep on, OTP waveform)
make -C firmware/gcc B=$PWD/firmware/gcc/build-bench DEFS="-DEPD_SUOTA=1 -DEPD_INIT_FROM_OTP=1 -DFINDMY_SETUP_SECS=600"
make -C firmware/gcc B=$PWD/firmware/gcc/build-nosleep DEFS="-DEPD_SUOTA=1 -DEPD_INIT_FROM_OTP=1 -DKC_NO_SLEEP=1 -DFINDMY_SETUP_SECS=20"
python3 -I tools/findmy/test_findmy.py; python3 -I tools/findmy/test_keychain.py; make -C tools/sflash test
tools/openocd/ocd.sh -c 'ram_load_run firmware/gcc/build/hema_epd_clock.elf'     # RAM test, nothing written
E=firmware/gcc/build/hema_epd_clock.elf; arm-none-eabi-nm $E | grep -E ' (kc_diag|findmy_diag|s_poll_count|s_current)'
tools/openocd/ocd.sh -c 'echo "[read_memory 0x<kc_diag> 8 12]"'                  # sleeps(u32) short(u16) long(u16) holds result pages
tools/openocd/ocd.sh -c 'mwh 0x5000300E 0x200' -c 'sleep 2200' -c 'mwh 0x5000300E 0x100'  # fake long press (no-sleep build)
make -C firmware/gcc bank DUMP=$PWD/backups/tag1-type4-with-record.bin
python3 -I tools/sflash/sflash.py --speed 400 write firmware/gcc/build/bank2.bin --addr 0x14000 --backup backups/tag1-type4-with-record.bin --yes
tools/openocd/ocd.sh -c halt -c 'mwh 0x50000012 0x00A0' -c 'mwh 0x50000012 0x80A0'   # boot from flash (ROM path)
tools/.venv/bin/python tools/keychain_ble.py --name Tag-XXXXXX "status" "upload 3 test" "next"
tools/.venv/bin/python tools/beacon_log.py --minutes 5
```
- kc_diag layout: u32 sleeps, u16 presses_short, u16 presses_long, u8 awake_holds,
  u8 last_result, u8 pages, u8 reserved.
- findmy_diag: u8 undirect_status, nonconn_status, beacon_starts, setup_timeouts.
