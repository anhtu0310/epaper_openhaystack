# E-paper keychain: Find My tracker + picture pages on a DA14585 e-paper tag

Firmware for a 2.13" e-paper shelf label (Dialog/Renesas DA14585, SSD1680-type
panel), turned into a keychain:

- **Find My tracker** (OpenHaystack): broadcasts an Apple Find My packet every
  2 s, so passing iPhones report its location. Locations are read with
  [macless-haystack](https://github.com/dchristl/macless-haystack).
- **Pictures that stay on screen** without power (e-ink). Up to 16 stored
  pages; **short press** on the button shows the next one.
- **Drawing mode**: **hold the button 1.5 s**, then draw, write text
  (Vietnamese works) or send a photo from a phone with the
  [phone page](docs/index.html) (Web Bluetooth). The tag shows a QR code that
  opens the page.
- **Owner password** (challenge/answer; the password never goes over the air):
  without it nobody can draw, change pages or settings, or update the firmware.
- **Status screen** (battery volts and %, Find My, settings, uptime) when no
  picture is stored and as the last stop of the button cycle.
- **Slideshow**: next picture every 1 h … 7 days, or off.
- **Elder / child mode**: contact pages ("I am lost", "I need assistance",
  "Please contact" or your own header) with a QR code per contact that
  calls, opens WhatsApp / Zalo / SMS, or opens your own link; a Google Maps
  QR next to the home address; the button only cycles those pages and
  returns to the home page.
- **Home page** per mode (normal / elder): shown first, and the button goes
  round from it (firmware 2.1).
- **Info page maker**: a general page (title, big line, text, optional QR)
  for a name card, a "return to owner" note, Wi-Fi details, a link…
- Pages made on the phone use pixel fonts made from Noto Sans (SIL Open Font
  License, `docs/fonts/OFL-NotoSans.txt`) the way CrossPoint Reader makes its
  e-ink fonts, so small Vietnamese and English text stays sharp
  (`tools/make_webfont.py`). Four thicknesses, from Thin (Regular) to Heavy.
- The phone page shows battery, signal strength and the tag's settings.
- Extended sleep between radio packets for coin-cell life.

Built on [seriaTvT/DA14585-ESL-213](https://github.com/seriaTvT/DA14585-ESL-213)
(panel driver, BLE services), with ideas from
[terenceang/HMCLOCK-EN](https://github.com/terenceang/HMCLOCK-EN). Tested on a
"Type 4" tag (A41 104x212 panel).

## Phone page

Open the GitHub Pages address of this repository (`https://<user>.github.io/<repo>/`):

- Android, Windows, macOS, ChromeOS: **Chrome** (or Edge).
- iPhone / iPad: the **Bluefy** app (Safari and Chrome on iOS have no Web Bluetooth).
- Linux Chrome: enable `chrome://flags/#enable-experimental-web-platform-features`.

On the tag, hold the button until it shows DRAWING MODE, then press Connect.

## Layout

| Path | What |
|---|---|
| `firmware/hema_epd_clock/src` | the firmware (ESL-213 based; `findmy.c`, `keychain.c` are new) |
| `firmware/gcc` | plain `arm-none-eabi-gcc` build (no e2 studio needed) |
| `tools/sflash` | back up / write the tag's SPI flash through a CMSIS-DAP (DAPLink) probe + OpenOCD |
| `tools/openocd/da14585.cfg` | OpenOCD target config, RAM load (`ram_load_run`) |
| `tools/findmy` | Find My key generator and host tests |
| `tools/keychain_ble.py` | PC Bluetooth tool: upload pictures, manage pages, password, settings, firmware update (`ota`) |
| `tools/kc_ota.py`, `docs/ota.js` | firmware update over Bluetooth (Renesas SUOTA sender), PC and phone page |
| `tools/web_ota_test.py` | tests the phone page's update button against the real tag from a PC (headless Chromium) |
| `tools/make_qr.py` | regenerates the drawing-mode QR code (`kc_qr.h`) for another web address |
| `tools/beacon_log.py` | log every beacon heard: time, device, mode, RSSI, interval (CSV in `logs/`); watches the keychain key blob and any `keys/<name>/<name>.advkey` (public advertisement key, e.g. an ESP32 OpenHaystack node) |
| `docs/index.html` | the phone page (`docs/qrcode.js`: qrcode-generator, MIT, Kazuhiko Arase) |
| `notes/PORTING-LOG.md` | plain-English project log; `TECHNICAL-NOTES.md` has the evidence |
| `vendor/` | ESL-213 and HMCLOCK-EN as git submodules |

## Build

1. `git clone --recursive` (or `git submodule update --init`).
2. Download **Renesas SDK 6.0.24.1464** (free Renesas account) and unpack it so
   that `sdk/DA145xx_SDK/6.0.24.1464/` exists.
3. Install `arm-none-eabi-gcc`, OpenOCD, Python 3.
4. `make -C firmware/gcc` builds `firmware/gcc/build/hema_epd_clock.elf`.

Options go in `DEFS` (default `-DEPD_SUOTA=1 -DEPD_INIT_FROM_OTP=1`), e.g.
`-DKC_NO_SLEEP=1`, `-DFINDMY_SETUP_SECS=600`.

## Install

1. Back up the tag first: `python3 tools/sflash/sflash.py dump backups/mytag.bin`
   (read twice and checked; keep it safe).
2. Make a key: `python3 tools/findmy/genkeys.py mykeychain` (writes into `keys/`, which is
   git-ignored; **never publish the `.keys` / `_devices.json` files**), then write
   `keys/<name>/<name>_flash.bin` at `0x041000` with `sflash.py write`.
3. `make -C firmware/gcc bank DUMP=$PWD/backups/mytag.bin` and write
   `firmware/gcc/build/bank2.bin` at `0x14000`. The other firmware slot stays as a fallback.

## Update over Bluetooth (no probe)

1. `make -C firmware/gcc ota` makes `firmware/gcc/build/keychain-<version>.img`.
2. Put the tag in drawing mode (hold the button), then either
   - PC: `tools/.venv/bin/python tools/keychain_ble.py --name Tag-XXXXXX --password <pw> "ota firmware/gcc/build/keychain-<version>.img"`, or
   - phone page: Settings → Firmware update → choose the `.img` file → Update the tag.
3. The new firmware goes into the slot that is not running and is only switched on
   after it has fully arrived and checked out; a broken transfer leaves the old one
   running. The tag restarts by itself and keeps pages, password and settings.

Details, addresses and test results are in `notes/TECHNICAL-NOTES.md`.

## Licence

GPL-3.0, as the ESL-213 code this is built on. The Renesas SDK and datasheets
are not included.
