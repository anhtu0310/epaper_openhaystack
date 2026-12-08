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

### Measured idle current (2026-12-06)

Recording from the user: `power_profile.csv` (upload, 8,763 samples, 24.5 s,
meter range 82 Ω, voltage column empty). Summary by
`python3 -I tools/power_analyze.py <csv>`:

| Quantity | Value |
|---|---|
| Average current | 15.5 µA |
| Quiet (sleep) level | 7.1 µA mean (two levels: ~5.8 and ~8.8 µA, switching irregularly, ~45 % of the time at the higher one, not tied to the radio bursts) |
| Radio bursts | 35, every 693 ms (685-700) |
| Charge per burst, as recorded | median 6.1 µC (≈5 ms wide, readings up to 999 µA) |
| Bursts' share of the average | 8.4 µA |
| CR2032 220 mAh at 15.5 µA | 1.6 years (no refreshes, no self-discharge) |

Reading it:
- **693 ms = the connectable advertising interval** (`user_adv_conf`, 687.5 ms
  + the stack's random 0-10 ms delay), not the Find My beacon
  (`FINDMY_ADV_MS` 2000, non-connectable). So the tag was in the setup phase
  (first `FINDMY_SETUP_SECS` = 60 s after power-up), in drawing mode
  (`KC_DRAW_SECS` 180 s), or without a valid Find My key. Not normal idle.
  Open question to the user; if it stays like this for long, that is a bug.
- **Bursts are under-read.** The 82 Ω range tops out near 1 mA (one overload
  flag at 999 µA) and samples every 1-10 ms (median 2 ms), while a DA14585
  advertising event peaks at several mA for a few ms. The recorded ~6 µC per
  event is a lower bound; the true value may be 2-3x.
- Estimates from this (CR2032 220 mAh, sleep 7.1 µA):

| Case | Average | CR2032 |
|---|---|---|
| As recorded (connectable, 0.69 s) | 15.5 µA | ~1.6 y |
| Same, bursts 2-3x higher than recorded | ~24-32 µA | ~0.8-1.0 y |
| Normal idle: beacon every 2 s (no listen window, so shorter bursts) | ~9-12 µA | ~2-2.8 y |
| + slideshow every hour (refresh ~10 mC, estimate) | +~3 µA | |
| + status screen redrawn daily | +~0.1 µA | |

- The sleep floor (7.1 µA) is now the larger part in normal idle. Suspects,
  not yet tested: RAM retention + 32 kHz crystal (chip), SPI flash not in
  deep power-down, panel (SSD1680 deep sleep), a floating input; the 5.8/8.8 µA
  switching is unexplained.
- Next measurement wanted: ≥ 2 min, starting > 60 s after power-up and not in
  drawing mode (bursts every ~2 s), and if the meter allows, a range that
  does not clip at 1 mA for the bursts.

Second recording (elder mode, Find My beacon), `power_profile.csv` upload
faf81354: 25,500 samples over 241.7 s, 82 Ω range, no overload flags.
- **The export has gaps:** until ~230 s the meter recorded ~230 ms of samples
  then nothing for ~765 ms, every second (234 gaps, samples cover 26 % of the
  time); continuous only for the last ~12 s. With a 2 s burst period and a 1 s
  window rhythm, the bursts fell in the gaps for the first 150 s and inside
  the windows after that. `tools/power_analyze.py` now detects gaps and then
  computes the average as sleep + charge per burst / period (plain
  time-weighting would give the sample before each gap ~765 ms of weight).
- Bursts every 2004 ms (2000-2010): the Find My beacon, as expected.
- Charge per burst as recorded: median 5.7 µC (connectable bursts in the first
  recording: 6.1 µC). Peaks ~950 µA, so still clipped.
- Sleep: 7.45 µA mean; the two levels again: 5.80 µA (43 % of quiet
  samples) and 8.74 µA (56 %).
- **Average: 7.45 + 5.7 / 2.004 = 10.3 µA → CR2032 220 mAh ≈ 2.4 years**
  (no refreshes, no self-discharge). If the real burst charge is 2x the
  recorded one: ~13 µA, ~1.9 years.
- No screen refresh is in the file. The user reports the meter overloads
  during a refresh, so refresh energy is still unmeasured (estimate ~10 mC
  each). Elder mode refreshes on a button press and again on the 2-minute
  return, e.g. 10 presses a day ≈ 20 refreshes ≈ +2.3 µA (estimate).
- The sleep floor is ~72 % of the total. To tell whether the 5.8/8.7 µA
  switching is the tag or the meter: record a plain resistor on the same
  range (e.g. 470 kΩ at 3 V ≈ 6.4 µA) and see if it shows two levels.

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

## 18. Status screen, QR, password, slideshow, elder mode (2026-12-06)

Firmware version "kc 2.0" (status byte 35 = 0x20). **Installed in bank 2 on
2026-12-06** (57 272 B payload, crc 0x6f4d6c1f) after the probe was replugged
(it first answered "CMSIS-DAP command CMD_INFO failed"). See "Hardware results"
at the end of this section.

### Design decisions (user, 2026-12-06)
- Security: owner password, challenge/answer (password never sent).
- Elder mode: locked contact mode (only contact pages; back to page 1 after
  120 s; drawing mode needs a 5 s hold; normal pictures hidden, not deleted).
- Slideshow menu: off / 1 / 3 / 6 / 12 / 24 / 48 / 168 h (firmware accepts 0..720).
- Status screen: when no picture, and as the last stop of the button cycle
  (normal mode only); redrawn every 24 h while showing.
- Deferred by the user: grey levels, battery display beyond the status
  screen, phone-page upgrades (delete/reorder/read-back/boot page).

### Files
| File | What |
|---|---|
| `src/kc_auth.c/.h` | SHA-256, HMAC-SHA256, AUTH/WRAP MAC (pure C) |
| `src/kc_screens.c/.h` | status + drawing-mode screens as DSL scripts; QR blit |
| `src/kc_qr.h` | generated by `tools/make_qr.py` (QR v3-L, 29x29, the Pages URL) |
| `src/keychain.c/.h` | + settings record, command parser, `kc_cycle_next`, button `long_ms` |
| `src/user_empty_peripheral_template.c` | keychain section rewritten; status format 5; auth gates; RSSI |
| `src/epd/epd_cmdparser.h` | `EPD_RUNTIME_STATUS_LEN` 66 (64 in 2.0), format 5 |
| `test/kc_preview.c` | renders the two screens to PGM with the real renderer (`make -C test preview`) |
| `tools/findmy/test_kc_auth.py` | 5 tests vs hashlib/hmac + fixed vector |
| `tools/findmy/test_keychain.py` | 25 tests (cycle incl. home page, settings, parser, elder hold) |
| `tools/keychain_ble.py` | `--password`, `setpw`, `slide`, `elder`, `home`, `statusscreen` steps |
| `docs/index.html` | login, Tag info, Settings, elder pages; `docs/qrcode.js` (qrcode-generator 2.0.4, MIT, Kazuhiko Arase) |

### Flash map additions
| Address | What |
|---|---|
| 0x042000-0x051FFF | 16 page slots (unchanged) |
| **0x052000** | settings sector (`KC_SETTINGS_ADDR`), 32 bytes used |

Settings record: `+0 "KS01"`, `+4 u16 slide_hours`, `+6 u8 elder`, `+7 u8 pw_set`,
`+8 u16 elder_mask`, `+10 u8 home_normal`, `+11 u8 home_elder` (2.1; 0xFF = no
home, which is what 2.0 wrote there, so old records read as "no home"),
`+12 key[16]`, `+28 u32 CRC-32(0..27)`.
Erased/bad CRC/flag > 1 → defaults (off, normal, no password). Saved by erase +
write + read-back compare, from `kc_op_cb` (never inside a BLE callback).

### Commands (command characteristic, one per write)
`PAGE_SAVE(n)` `PAGE_SHOW(n)` `PAGE_DEL(n)` `PAGE_NEXT()` `SHOW_STATUS()`
`AUTH(32 hex)` `SETPW(32 hex)` `SLIDE(hours)` `ELDER(on,mask)`
`HOME(mode,slot)` (2.1: mode 0 normal / 1 elder, slot 0-15 or 255 = none; it
redraws only if the new home of the shown mode is not already on the glass).
Parser: `kc_parse_cmd()`; needs the closing `)` (old firmware accepted
`PAGE_NEXT(`). Anything else goes to the drawing-script parser.
Results (status byte 24): 0 ok, 1 slot, 2 size, 3 flash, 4 empty, 5 no image,
6 busy, **7 auth**, **8 bad argument**, 0xFE pending.

Gates: with a password set and no AUTH yet, every command except AUTH, every
script write and every image write is refused (result 7). A SUOTA start
without AUTH → the tag disconnects (`on_suotar_status_change`, before any
block is written). Status reads are always allowed (they carry the nonce).

### Password protocol
- key K = PBKDF2-HMAC-SHA256(password, "epaper-keychain/v1", 100000)[:16]
  (computed on the phone/PC only; the tag stores K).
- nonce N: 16 bytes from `co_rand_word()` (ChaCha20 CSPRNG); new on every
  connection and after every AUTH/SETPW.
- `AUTH(hex(HMAC(K, "AUTH"||N)[:16]))`; 3 wrong per connection → disconnect.
- `SETPW(hex(Knew XOR HMAC(K, "WRAP"||N)[:16]))`; Knew = 0 → no password.
  With no password, K = 16 zero bytes, so the first SETPW can be unwrapped by
  anyone who sniffed it.
- Fixed vector (both test_kc_auth.py and the page's self-test): password "1234"
  → K c61de2ed0ae7156dc85461472b37a6c0; N 00112233…eeff → AUTH
  2011522a904e5c3d25a3a293041e030a.
- Limits: K sits unencrypted in the external flash (anyone with the tag and a
  probe can read it or erase it); the link itself is not encrypted, so after a
  successful AUTH a sniffer sees the drawing traffic; offline guessing of a
  sniffed AUTH is slowed only by PBKDF2 (100 000 rounds).

**Forgotten password (needs the probe):** erase the settings sector. This also
clears the slideshow and elder settings (contact pages stay, but are then
treated as normal pages until they are saved again from the website):
```
python3 -c "open('/tmp/ff4k.bin','wb').write(b'\xff'*4096)"
python3 -I tools/sflash/sflash.py --speed 400 write /tmp/ff4k.bin --addr 0x52000 --backup backups/tag1-type4-with-record.bin --yes
```

### Status report, format 5 (66 bytes from 2.1, 64 before)
Bytes 0-25 as before (byte 0 = 5; byte 21 = 0xFE when the status screen shows).
| Byte | What |
|---|---|
| 26-27 | battery mV (sampled at the read when the panel is idle) |
| 28 | battery % (SDK CR2032 curve) |
| 29 | flags: 0 pw set, 1 logged in, 2 elder, 3 status screen shown, 4 slideshow on |
| 30-31 | slideshow hours |
| 32-33 | elder (contact) mask |
| 34 | RSSI, int8 dBm (0x7F unknown) – the phone as heard by the tag |
| 35 | firmware version (0x20 = 2.0, 0x21 = 2.1) |
| 36-37 | uptime, hours (hourly tick) |
| 38-39 | Find My interval, ms |
| 40-43 | extended-sleep entries |
| 44-45 / 46-47 | short / long presses |
| 48-63 | nonce |
| 64-65 | home page normal / elder (2.1; 0xFF = none) |

RSSI: each status read sends `GAPC_GET_INFO_CMD(GAPC_GET_CON_RSSI)` (one at a
time, only while connected); the answer `GAPC_CON_RSSI_IND` arrives in
`user_catch_rest_hndl`, so the value lags one read. Risk noted: the SDK's
`gapc_cmp_evt_handler` asserts on a failed GAPC operation and this build has
`CFG_DEVELOPMENT_DEBUG`; a disconnect racing the request could hit it. Not seen.

### Page cycle and timers
- `kc_cycle_next(mask, from, with_status, home)`: slots in order starting at
  the home page (h, h+1 … 15, 0 … h-1; a home that is not in the mask = slot
  0, i.e. ascending), then `KC_STATUS_PAGE` (0xFE) if with_status, wrap.
  Start (boot, mode change) and the elder 2-minute return go to the home page.
  Normal mode: mask = pages & ~elder_mask, with status. Elder mode: pages &
  elder_mask, no status. `kc_home()` picks `settings.home[elder]`.
- Hourly tick (`KC_HOUR_TICKS` = 360000 × 10 ms, below `KE_TIMER_DELAY_MAX`
  4194300): uptime, slideshow step (pictures only, skipped while connected or
  in drawing mode, and from 2.1 never in elder mode), status redraw after 24 h. A button press resets the
  slideshow wait.
- Elder: short press arms a 120 s timer that shows the first contact page.
- Easy timers in use at most 7 of 10.
- Boot: settings → button (hold time from mode) → page scan → hourly tick →
  first page of the mode, else the status screen. The ESL-213 stored-script
  restore (3 KB buffer) was removed.

### Screens (preview: `make -C firmware/hema_epd_clock/test preview`)
- Status: header band "BATT x.xxV nn%" (scale 2, INVERT), then Find My,
  name, pages/slideshow, mode/password, temperature/uptime, firmware, footer
  "Hold button 1.5 s (5 s) to draw".
- Drawing mode: QR at (8,8), 3 px/module (87 px); text from x=103; "NO
  PASSWORD!" inverted when none is set. The QR decodes to the Pages URL
  (checked with OpenCV on the rendered framebuffer, both panel sizes).
- To change the URL: `tools/.venv/bin/python tools/make_qr.py --url …`,
  rebuild. Must stay ≤ 53 bytes for QR version 3 at level L, or the QR grows
  (v4 = 33 modules = 99 px, still fits 104 px but touches the edge).

### Website
- Elder pages are drawn on the phone, stored in the top slots (n pages →
  slots 17-n … 16, at most 6: 3 contacts + address + medical), then
  `ELDER(on, mask)` and, on 2.1, `HOME(1, first contact slot)`. Slots 11-16
  (`CONTACT_FIRST` = 10) are kept for them: the info page can only go to
  slots 1-10, saving contact pages deletes unused old contact pages only in
  11-16, and keeps the elder bits of slots 1-10 (info pages marked as
  contact pages).
- "Make home page" / "Clear home page" button under the page grid: `HOME(mode,
  slot)` for the selected slot, mode from the slot (contact page → elder).
  Home slots carry ⌂ in the grid. Disabled on firmware 2.0 (66-byte status
  needed).
- **Page drawing engine.** First version (2026-12-06, after the user's photo
  of broken letters): browser text drawn at 4x with Be Vietnam Pro Bold and
  cut at 35 % ink. Better, but small text merged (holes in "e" filled, letters
  touching) and the user found both the bold and lighter cuts not right.
  **Replaced the same day by pixel fonts** (see "Pixel fonts" below). What
  stayed: black bands are drawn at 4x and reduced (`reduce`, cut 50 %), QR
  codes are added last at whole-pixel module size (`drawQR`: largest scale
  that fits; error level M, else L; < 3 px per module → warning);
  `fitLine` shrinks a line until it fits; `block` wraps onto 2 lines instead
  of going below 11 px (contact names).
- **Header choices** (page 1): I am lost / I need assistance / Please contact /
  Emergency contact (vi + en), or free text; plus an optional line under it
  (default "Xin hãy gọi giúp:" / "Please call:"). Pages 2-3 header:
  "NGƯỜI THÂN" / "ALSO CONTACT".
- **QR types** (`qrPayload`), per contact and on the info page:
  | type | QR content |
  |---|---|
  | Call | `tel:<digits, + kept>` |
  | WhatsApp | `https://wa.me/<international digits>`; a number starting with 0 gets the country code box (default 84) instead of the 0 |
  | Zalo | `https://zalo.me/<digits>` |
  | SMS | `sms:<digits>` |
  | Own link | as typed; `https://` added when it has no scheme |
  | Plain text (info page only) | as typed, e.g. `WIFI:T:WPA;S:…;P:…;;` |
  Optional small label under the QR ("Quét để gọi", "WhatsApp", …).
- **Info page**: title (black band), big line, wrapped text, optional QR,
  left/centre; saved to any slot, optionally marked as a contact page (adds
  the slot to the elder mask with `ELDER(current, mask)`).
- Tap any preview → it is copied into the drawing area for hand edits.
- Form contents are kept in the browser (`kc-elder-form`, `kc-info-form` in
  localStorage) so they survive a reload; nothing is sent anywhere but the tag.
- Tested in headless Firefox with sample data: all QR codes decode with
  OpenCV to the expected content (wa.me/84912345678, tel:+6583540000,
  zalo.me/0987654321, sms:0912345678, https://t.me/…, github link, a long
  WIFI: string with the small-dots warning); no script errors; password
  self-test OK; phone-width layout checked.
- All GATT operations go through one queue (`gatt()`), because Web Bluetooth
  rejects overlapping operations and the info panel polls every 4 s.
- The browser stores K (not the password) in localStorage as `kcpw:<name>`
  when "remember" is ticked.
- Fixed: `[hidden]` was overridden by `.row {display:flex}` (the text-options
  row was always visible on the old page too).
- Checked by rendering in headless Firefox with sample data; not yet against
  a tag.

### Memory
ER_IROM3 55 624 B, .bss 14 952 B; about 9.3 KB free before the end of the
code RAM area (0x07FD4804). Bank image 57 272 B, crc 0x6f4d6c1f (installed).
Stack (1 536 B, 0x07FD1D9C-0x07FD239C): peak 1 264 B while drawing the status
screen with a phone connected (measured by filling it with 0xDEADBEEF).
The previous installed image is kept as `backups/bank2-v1-2026-12-05.bin`.

### Resume (next session)
```
make -C firmware/gcc && make -C firmware/gcc bank DUMP=$PWD/backups/tag1-type4-with-record.bin
python3 -I tools/findmy/test_keychain.py; python3 -I tools/findmy/test_kc_auth.py; make -C firmware/hema_epd_clock/test
tools/openocd/ocd.sh -c 'ram_load_run firmware/gcc/build/hema_epd_clock.elf'     # RAM test first
python3 -I tools/sflash/sflash.py --speed 400 write firmware/gcc/build/bank2.bin --addr 0x14000 --backup backups/tag1-type4-with-record.bin --yes
tools/.venv/bin/python tools/keychain_ble.py --name Tag-XXXXXX "status" "delete 3" "delete 5" "delete 7" "statusscreen"
tools/.venv/bin/python tools/keychain_ble.py --name Tag-XXXXXX "setpw <new>"      # then always --password <new>
```

### Hardware results (2026-12-06, tag on the probe, booted from flash)
- RAM test, then bank 2 written (14 sectors) and verified; boot from flash via
  REMAP=0 + SW reset (the OpenOCD "Failed to write memory at 0x50000014" on
  that line is the debug link dropping at the reset; harmless).
- Status format 5 read over BLE: battery 3.30 V / 100 % (probe-powered), RSSI
  -49…-65 dBm at ~1 m, temperature 28 °C, Find My on, 2000 ms.
- Password: SETPW stored, survives reboot; wrong password → login refused;
  without AUTH: PAGE_NEXT, ELDER, a script line → result 7, nothing changed.
- SLIDE(6) stored and survives reboot. ELDER(1, 0x80): tag shows slot index 7,
  PAGE_NEXT stays on it, boots into it. All reset afterwards (elder off,
  slideshow off, password removed).
- Test pages deleted: slot indexes 3 (checkerboard) and 7 ("Xin chào!").
  Remaining: indexes 0, 1, 2 (the user's own). Full dump before deleting:
  `backups/tag1-2026-12-06-v2.bin` (crc32 0xa888d1b6, read twice + on-tag CRC).
- **Bug found and fixed: link dropped while drawing the status screen.**
  `SHOW_STATUS()` over BlueZ → "GATT Protocol Error: Unlikely Error", then
  disconnect; the tag itself kept running (s_current = 0xFE, refresh done).
  Stack ruled out (peak above). Timing probe (`-DKC_TIMING=1`, `kc_t[]`,
  `lld_evt_time_get()` 625 µs ticks): panel power-on/wake 323 ms, script run
  135 ms, display start 28 ms → ~490 ms in one go. BlueZ's default supervision
  timeout is 420 ms (a picture page, ~350 ms, only just survived). The SDK
  config had 1 250 ms but the firmware never requested it. Fix:
  `user_connection_param_conf` = 15-30 ms, latency 0, **4 s** timeout, and
  `kc_param_update_cb()` sends `app_easy_gap_param_update_start()` 1 s after
  connecting. After the fix: SHOW_STATUS, PAGE_SHOW, SHOW_STATUS with reads
  every 0.3 s – no errors.
- `-DKC_TIMING=1` is left in the source (off by default) for future timing.
- Not yet tried on the tag: the drawing-mode screen with the QR (needs a real
  button hold), the 5 s elder hold, the 2-minute return to page 1, an hourly
  slideshow step, the website from a phone.

### Small text: findings (2026-12-06)
- Text under ~14 px with Be Vietnam Pro Bold at cover 0.35 merges ("e"
  filled, "rr" joined): stroke ~1.6 px vs ~1 px counters/gaps, a black-leaning
  cut, and an unhinted font off the pixel grid. Same text tried: 700/50 %
  (strokes break), 700/35 %/+0.6 px spacing (still filled "e"), 600/45 %/+0.5
  px (clean), 500/45 % (clean but faint; the user finds it not right either).
- Checked https://github.com/T-Anh17/eink_da14585_104x212 (commit 133bd03,
  2026-03-31) for Vietnamese rendering. Nothing to reuse:
  - `src/Fonts/font12VI.c` and `font24VI.c` hold the *same* 29 bitmaps
    (8x19, from Roboto Condensed): lowercase only, accents only on â ê ô;
    no ă đ ơ ư and no tone marks (sắc, huyền, …). The struct type (`CH_CN`,
    with a 3-byte index) does not match the data (no index bytes).
  - `font16VI.c` `EPD_FontUTF8_8x14_VN`: 270 entries, auto-generated, mixed
    row lengths; the drawn glyphs are tiny broken shapes; not used by any code.
  - The web tool (`webtool/`, React) only converts pictures (threshold,
    ordered or Floyd-Steinberg dithering); it draws no text.
  - The repo has no licence file, so its files could not be copied anyway.
- Real fix for small sizes: a bitmap ("pixel") font designed on the grid,
  with full Vietnamese, under a free licence. Not chosen yet.

### Pixel fonts for the phone page (2026-12-06)
- Idea from the user's own calendar project
  (github.com/anhtu0310/7.5-in-Epaper-Vietnam-Calendar-, `SOURCE.md`), which
  imported CrossPoint Reader's 1-bit Ubuntu Bold font. CrossPoint
  (github.com/crosspoint-reader/crosspoint-reader, MIT, commit 68d2bc0)
  `lib/EpdFont/scripts/fontconvert.py`: FreeType, `FT_LOAD_FORCE_AUTOHINT`,
  exact size, 1-bit cut at 6/15 (≈38 %) of the grey level, heavier weights
  (SemiBold/ExtraBold) for UI text "so its strokes stay solid at the 1-bit
  cutoff".
- Compared at 11-24 px (`fontwork/` in the session scratchpad): Noto Sans
  SemiBold/Bold/ExtraBold vs Ubuntu Sans + Ubuntu-Vietnamese. Ubuntu Sans has
  only 12 of 98 Vietnamese letters; the add-on Vietnamese cut has 90 and a
  different design ("tuổi" mismatched). Noto Sans: all 98, one design, OFL
  1.1 with no reserved font name. Spacing: whole-pixel (hinted) advances gave
  more even gaps than CrossPoint's fractional ones at 10-13 px.
- `tools/make_webfont.py` (needs `pip install freetype-py`): Noto Sans 2.015
  SemiBold / Bold / ExtraBold (sha256 in the script), 305 characters (ASCII,
  Latin-1, all Vietnamese, – — ‘ ’ “ ” • … ₫ € № ™), sizes 8-40 px →
  `docs/fonts/noto-sans-{semibold,bold,extrabold}.kcbf` (~440 KB each, ~180 KB
  gzipped; the page loads only the weights it uses). Format in the script.
  Licence: `docs/fonts/OFL-NotoSans.txt`. Be Vietnam Pro files removed.
- Page (`docs/index.html`, "page drawing engine"): `loadBitFont(weight)`,
  `bfWidth`, `bfDraw` (baseline = top + round(0.93 px), text NFC-normalised);
  `textCtx` gives the layout code a canvas-like object (font / measureText /
  fillText answered from the bitmap font; fillRect to the 4x band canvas).
  Characters not in the font (emoji, Chinese…) fall back to the browser's
  font at 4x, cut at 40 % (`fallbackGlyph`).
- Thickness menu = real weights: Light = SemiBold, Normal = Bold,
  Heavy = ExtraBold. **Step-down** (`STEP_DOWN` / `weightAt`): ExtraBold → Bold
  below 14 px, Bold → SemiBold below 9 px, because
  `tools/findmy/test_webfont.py` found closed holes: ExtraBold "e"/"ê" at
  10-13 px, Bold "a" at 8 px.
- Drawing tool: font "Noto Sans (sharp on e-ink)" (default), Bold box =
  Bold, else SemiBold; other fonts keep the 4x browser method (cut 40 %).
- Test: `python3 -I tools/findmy/test_webfont.py` (files parse, sizes 8-40,
  all Vietnamese letters, holes in e a o ê ơ open at every size and choice,
  and the step-down still needed).
- Checked in headless Firefox: both sample scenarios (contact pages, info
  page, heavy weight, drawing-tool text incl. emoji/Chinese fallback); all
  QR codes decode as before; no script errors; password self-test OK.
  Note: Firefox `--screenshot` ends before the fonts load; the test runs the
  browser for 10-20 s and the page posts its result to a small local server.
- Known limit: at 9 px the space is 2 px and can look like 1 px next to round
  letters; 10 px and up read well.

### Thin (Regular) weight (2026-12-06)
- Asked for: non-bold text for elder pages, like the firmware status screen
  (its 5x7 font has 1 px strokes). CrossInk (github.com/uxjulia/CrossInk,
  MIT, commit d53849e, a CrossPoint fork) was checked: its small UI font is
  Inter Regular, made 1-bit **without** hinting and cut at 2/16 grey (≈12 %),
  for a ~220 ppi screen. On our ~110 ppi panel that comes out blurred and
  bold (comparison: `thin/cmp11.png` in the session scratchpad).
- Compared at 10 and 12 px, all with full Vietnamese: Noto Sans Regular
  (hinted, 38 %), Inter Regular (CrossInk way / hinted 38 % / hinted 25 %),
  Lexend Deca Regular. Noto Regular was cleanest; Inter lost the grave on
  "Bình" at 10 px and drew "ỉ" oddly; Lexend is wide.
- Added `regular` (Noto Sans Regular 2.015, same CrossPoint source, sha256
  in the script) to `tools/make_webfont.py` →
  `docs/fonts/noto-sans-regular.kcbf` (408,514 B). Re-running the script
  rebuilt the other three files byte-identical.
- Menu: "Thin (Regular)" (`fine`) in every thickness menu (`THICK`).
- New test `test_strokes_stay_whole`: one-piece letters
  (`acehmnosuvwxzACEGHMNOSUW0235689`) stay one piece at every size. It found
  Regular w, M, W broken at 8 px, so `STEP_DOWN` also has
  `regular: [9, 'semibold']` (Regular uses SemiBold below 9 px). The test
  fails without that rule (checked).
- Headless Firefox, contact + info pages in Thin: clean, white header text
  readable, QR codes decode (wa.me, tel:, zalo.me, link). Side by side with
  Bold: `thin/bold-vs-thin.png` in the session scratchpad.

### Map QR on the address page, and a QR text bug (2026-12-06)
- Form: `emap` (checkbox, on by default) and `emaplink` (optional own link,
  e.g. a `maps.app.goo.gl/…` share link; `https://` added if no scheme). Both
  are remembered with the rest of the form.
- `mapsUrl(addr)` in `docs/index.html`: `https://maps.google.com/?q=` + the
  address with whitespace collapsed, `% & # + ?` %-escaped, spaces as `+`,
  letters left as UTF-8. Sample Hà Nội address: 108 bytes this way vs 206
  fully %-escaped; with the label that is a version 6 QR at 2 px per dot
  (the page warns "dots are small"). A share link (~34 bytes) is version 3.
- Address page: QR drawn first at the right (`drawQR`, label "Bản đồ" /
  "Map"), then the header band and text in the remaining width.
- **Bug fixed:** qrcode-generator's default `stringToBytes` keeps only the
  low byte of each character, so any QR with Vietnamese letters (plain-text
  QR on the info page, and the map QR) held wrong bytes. The page now sets
  `qrcode.stringToBytes = qrcode.stringToBytesFuncs['UTF-8']`. ASCII payloads
  are unchanged.
- Checked in headless Firefox, decoded with OpenCV: the map URL with the
  Vietnamese address, the own share link, and the plain text
  "Mật khẩu Wi-Fi: hoa hồng" all read back exactly; every earlier QR as
  before. Pages: `thin/map-pages.png` in the session scratchpad. Not yet
  scanned with a phone from the real screen.

### Info pages in elder mode: two problems found (2026-12-06, fixed in 2.1 + website, see below)
- An info page shows in elder mode only if saved with "Contact page" ticked
  (`gsave` in `docs/index.html` adds its slot to `elder_mask`).
- Problem 1: `esave` (save contact pages) deletes every slot in the old
  `elderMask` that is not in the new contact set, so it also deletes info
  pages saved as contact pages, and its `ELDER(on, newMask)` drops their bits.
- Problem 2: elder mode cycles slots in ascending order (`kc_cycle_next`), and
  "page 1" (start, and the 2-minute return in `kc_home_cb`) is the lowest
  slot in the mask. Contact pages sit in the top slots (`contactSlots`: 16-n…16),
  so an info page in any lower slot comes first and becomes the home page
  instead of the "I am lost" page.

### Firmware 2.1: home pages, no slideshow in elder mode (2026-12-06)
- Code: `kc_cycle_next(…, home)` and settings `home[2]` in `keychain.c/.h`;
  `kc_home()`, `KC_CMD_HOME`, hourly tick and status bytes 64-65 in
  `user_empty_peripheral_template.c`; `EPD_RUNTIME_STATUS_LEN` 66.
  Image 56,244 B text (+620 B over 2.0).
- Host tests: `tools/findmy/test_keychain.py` 25 tests (new: home first then
  round, home not a page = ascending, from a deleted page, 2.0 record has no
  home, HOME parse/bad). Checked to fail when the rotation is removed.
- Website (headless Firefox, simulated tag with mocked `command`): grid marks
  ⌂, button text/enable, `HOME(0,1)`; contact save with an info contact page
  in slot 4 and old contact pages 13-16 → saves 14-16, deletes only 13,
  `ELDER(1,0xE008)`, `HOME(1,13)`; on 2.0 (no home bytes) the button is
  disabled and no HOME is sent; info page save limited to slots 1-10.
- On the tag (RAM run, then flash): old settings read as no home; `HOME(1,14)`
  → shown 14, next 15 → 13 → 14; `HOME(1,16)` and `HOME(2,3)` → bad
  argument; `HOME(0,2)` in elder mode → no redraw; after a restart home kept;
  normal mode from home 2: 2 → 0 → 1 → status → 2. Restored afterwards to
  elder on, mask 0xE000, no homes.
- Flash: full dump `backups/tag1-2026-12-06-v3-before-2.1.bin` (sha256
  e900b795…), bank 2 at 0x14000 (57,552 B payload, crc 0x20c52107, 15
  sectors changed), booted from flash: status fw 2.1.

### Sleep current: what was checked (2026-12-06)
- Pin states read from the running tag over SWD (P0 0x50003006…, P1
  0x50003026…, P2 0x50003046…, P3 0x50003086…, data 0x50003000/20/40/80):
  P0_0, P0_5, P0_6, P0_7, P2_1, P2_3 (panel SCK, DC, SDA, RST, CS, PWR) output
  low; P0_3 (flash CS) output high; P0_4 (button) pull-up; P2_0 (BUSY) and
  every unused pin pull-down; P1_5 pull-up and P1_4 pull-down (SWD).
  **One plain input: P0_2 (SPI_DI parked).** It reads 1 even with the
  internal pull-down or pull-up switched on, so the board drives it high;
  a pull-down there would waste current, a plain input there costs nothing.
  Left as it is. No floating input found.
- Flash: deep power-down after every use (`flash_bus_release()`); panel:
  deep-sleep command then its supply (P2_3) off and all lines low.
- Wake-ups: the recordings show nothing between radio bursts (no stray
  timers); the hourly tick is negligible.
- `CFG_POWER_OPTIMIZATIONS` (shorter wake-up before each radio event) is
  already on: defined in the SDK's `common_project_files/da1458x_stack_config.h`.
  `CFG_XTAL16M_ADAPTIVE_SETTLING` and `LP_CLK_XTAL32` are on too.
- RAM retention: all three switchable blocks are kept, but the image uses
  them (code + data + bss ≈ 80 KB of 96 KB), so none can be dropped.
- Conclusion: no software waste found; the ~5.8 µA floor is the chip asleep
  with its RAM, the flash in deep power-down and the board. The extra
  ~2.9 µA about half the time is unexplained: next, the resistor test of
  the meter, and a recording with the probe cable unplugged.
- Possible trade-off, not done: Find My every 3-4 s instead of 2 s would save
  ~1-1.4 µA (bursts 2.8 µA now) but make the tag a little less likely to be
  heard by passing iPhones.


## 19. Firmware update over Bluetooth (OTA, SUOTA) (2026-12-08)

The receiver was already in every build (`-DEPD_SUOTA=1` → `CFG_PRF_SUOTAR`,
service 0xFEF5, Renesas SDK 6.0.24 `app_suotar.c`); the ESL-213 sender
(`hema-local/tools/suota.py`) was never published. Added the senders and a
few receiver changes (firmware **2.2**). Not yet run against the real tag.

### Files
| File | What |
|---|---|
| `firmware/gcc/make_ota.py`, `make ota` | `build/keychain-<x.y>.img` = `mksuota.build_header(payload, 1)` + payload (same header as `make bank`; id is assigned by the receiver) |
| `tools/kc_ota.py` | image checks, block plan, `send()` / `reboot()` over an abstract link |
| `tools/keychain_ble.py` | step `ota <file.img> [force]` (last step); reconnects after the restart and checks the version |
| `docs/ota.js` | browser twin of kc_ota.py (`window.KcOta`) |
| `docs/index.html` | Settings → Firmware update; `optionalServices` += 0xfef5, `device_information` |
| `tools/findmy/test_ota.py`, `ota_trace.js` | 16 tests: pretend SDK receiver + bootloader, JS vs Python byte-for-byte |

### Protocol (as `app_suotar.c` / `app_suotar_task.c` implement it)
1. Notifications on STATUS `5f78df94-…`.
2. MEM_DEV `8082caa8-…` ← u32 `0x13000000` (SPI-flash image, bank field 0 =
   the receiver picks) → STATUS 0x10. Our `on_suotar_status_change(START)`
   hangs up here if not AUTHed (password set and no AUTH).
3. GPIO_MAP `724249f0-…` ← u32 `0x05060300` = MISO P0_5, MOSI P0_6, CS P0_3,
   CLK P0_0 (nibbles port<<4|pin; same as the SDK default `SUOTAR_FLASH_GPIO_MAP`).
4. PATCH_LEN `9d84b9a3-…` ← u16 block size; PATCH_DATA `457871e8-…` ← the
   block in writes without response; STATUS 0x02 per block. Chunk =
   min(MTU−3 (MTU char `b7de1eea-…`), 244 (PATCH_DATA_SIZE char `42c3dfdd-…`));
   block = largest multiple of the chunk ≤ 512 (`SUOTA_OVERALL_PD_SIZE`):
   MTU 23 → 20 × 25 = 500, MTU ≥ 247 → 244 × 2 = 488. PATCH_LEN is rewritten
   before a shorter last block.
5. Data = the .img + 1 byte, the XOR of all its bytes (the receiver XORs every
   byte received; must be 0 at the end). It writes only `code_size + 64`
   bytes (`suota_image_len`).
6. MEM_DEV ← `0xFE000000` → XOR check, `validflag` (header +2) ← 0xAA,
   `suota_secure_lock` = true, STATUS 0x02, `app_suotar_stop()` → our END.
7. MEM_DEV ← `0xFD000000` → `suotar_conditional_reboot()`: disconnect →
   `user_on_disconnect` → `platform_reset(RESET_AFTER_SUOTA_UPDATE)` = REMAP 0
   + SW_RESET, the ROM → OTP bootloader path proven in §15.
On an error STATUS the senders write `0xFF000000` (service exit).

### Which slot, which id
`app_read_image_headers()`: an invalid slot is replaced first, else the older
by `app_find_old_img(id1, id2)`; new id = other slot's id + 1 (0xFF → 0). With
tag 1 as installed (slot 1 @0x2000 HMCLOCK id 1, slot 2 @0x14000 kc 2.1 id 2):
first update → slot 1 id 3, `bootloader_picks(3, 2)` = 1; the next → slot 2
id 4, and so on (test `test_updates_alternate`: (1,3) (2,4) (1,5) (2,6)).
The receiver erases the target's first sector before writing the header with
`validflag` 0xFF, so **the first attempt, even a failed one, removes HMCLOCK**
from slot 1; kc 2.1 in slot 2 stays the fallback.
Size limit: `code_size ≤ 0x14000 − 0x2000 − 64 = 73 664` (2.2 is 57 712).
Refusals: same version string *and* timestamp (= crc) as the target slot →
0x15; after a completed image → 0x19 until restart (`SUOTAR_SECURE_LOCK_FEATURE`).
`CFG_DEVELOPMENT_DEBUG` makes `SUOTAR_ALLOW_BANK_SELECTION` 1; we always send
bank 0, so the receiver's own choice applies.
Known limit (SDK design): the receiver assumes the newest-id valid slot is the
one running. If a newer slot ever passed `validflag` but failed the
bootloader's CRC, the next update would overwrite the running slot.

### Firmware 2.2 (receiver side)
- `kc_suotar_version_check()` (`app_suotar_cb.on_suotar_version_check`):
  version[16] of the incoming header must equal this build's
  `HEMA_COMPAT_STR` ("U1-O"), zero-padded; else 0x09 before anything is erased.
  Not anti-rollback: older versions with the same identity are accepted.
  LTO inlines it into `suotar_patch_data_ind_handler` (`own.4` = "U1-O" at
  0x07fcc0f6, referenced at 0x07fc4220 next to the `movs r0,#9` path).
- After a completed image (`suota_secure_lock` at END): no closing repaint
  (2.1 starts one, which the restart cuts off), `reboot_requested` = 1, and a
  5 s timer disconnects (→ restart) if the sender never sends REBOOT.
- Disconnect path: `epd_suota_end(!reboot_requested)`.
- `KC_FW_VERSION` "kc 2.2", status byte 35 = 0x22.
- Build: text 56 408, data 1 304, bss 22 628; .bin 57 712 B;
  `keychain-2.2.img` 57 776 B, crc 0x518d5dcd.

### Senders
- Both check the file before connecting anything: `70 51` header, size =
  file, ≤ 73 664, zlib CRC-32, encryption byte 0, a `kc x.y Mmm dd yyyy`
  string inside. They read the tag's identity from Device Information
  Firmware Revision (0x2A26, `APP_DIS_FIRM_REV_STR` = `HEMA_COMPAT_STR`) and
  refuse a mismatch (PC: `force` overrides; the page: no override).
- 2.0/2.1 repaint after END, so both wait for `refreshing == 0` (≤ 15 s) on
  the keychain status before REBOOT.
- Page: one GATT queue (`gatt()`), STATUS notifications go to a waiter or a
  queue; Screen Wake Lock while sending; a lost link → "nothing was changed".

### Tests (no tag)
- `python3 -I tools/findmy/test_ota.py`: 16 pass. The pretend tag follows the
  SDK receiver over a NOR flash model (erase → 0xFF, program → AND, delayed
  sector erase); the bootloader model checks the valid flag + CRC-32 and
  `bootloader_picks`. Cases: MTU 23 and 251, alternating slots, id wrap
  (0xFE/0xFF → 0), same image (0x15), wrong identity with the 2.2 check
  (0x09, flash untouched), link lost at 4 points then retry, one flipped
  byte (0x04, slot not valid), lock (0x19), wrong pins (0x06), the real
  2.2 build, UUIDs against `suotar.c`, and the JS sender's exact write
  sequence = the Python one (MTU 23/100/251) plus its file rejections.
- Planted bugs, all caught: no XOR byte, 1024-byte blocks, PATCH_LEN not
  rewritten, chunk = MTU (no −3), swapped pins (Python and JS), JS XOR byte 0,
  JS CRC check removed, JS encryption check removed.
- PC tool `ota` step run against the pretend tag through a fake bleak client:
  MTU 247 → 119 blocks of 488 B (57 777 B); identity mismatch refused.
- Page in headless Firefox 
  (`firefox --headless -profile <user.js: browser.dom.window.dump.enabled,
  dom.allow_scripts_to_close_windows>`) with a fake `navigator.bluetooth`
  tag: success (all 57 777 bytes, map 0x05060300, commands 0x13/0xFE/0xFD,
  "accepted… restarting"), identity U1-W10 (nothing sent), link lost
  ("Nothing was changed"), truncated file (refused, button disabled).
- All other host tests still pass (keychain 25, kc_auth 5, findmy, webfont,
  firmware unit tests).

### On the tag (2026-12-08 16:52, through 2.1's receiver)
`keychain_ble.py "status" "ota firmware/gcc/build/keychain-2.2.img"` (Linux,
BlueZ, QCA61x4 adapter; tag in drawing mode, elder mode on, no password):
status fw 2.1 → MTU char 251 → 244 B writes, 119 blocks of 488 B, 57 777 B
sent in **9.8 s**, IMG_END 0x02, REBOOT; reconnect in the start-up window:
status byte 35 = 0x22 ("OK: the tag now runs firmware 2.2"). Expected layout
(not read back, no probe attached): slot 1 = 2.2 id 3 (running), slot 2 =
2.1 id 2 (fallback), HMCLOCK erased.

### Website update on the tag (2026-12-08 17:33, through 2.2's receiver)
Chromium 156 (Debian) headless, `--enable-experimental-web-platform-features`,
driven over `--remote-debugging-pipe` (DevTools protocol, no extra
libraries): `DeviceAccess.enable` → click Connect with `userGesture` →
`DeviceAccess.deviceRequestPrompted` lists `Tag-…` → `selectPrompt`;
`DOM.setFileInputFiles` on `#otafile`; click `#otago`;
`Page.handleJavaScriptDialog` accepts the confirm. Live Pages site
(`980f8ef`). Result: "sent in 10 s and the tag accepted it"; status read
from the PC 5 s later: fw 0x22, sleeps 32, presses 0/0, drawing mode off,
elder home page shown, pages and elder mask unchanged. Expected slots
(not read back): slot 2 = 2.2 id 4 (running), slot 1 = 2.2 id 3. The
identity check (U1-O = U1-O) passed. Driver: `tools/web_ota_test.py`
(`check` / `ota <file.img>` / `--url`).
