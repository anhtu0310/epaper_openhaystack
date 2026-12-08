# Porting log: OpenHaystack on the e-paper keychain tag

Plain-English record of what was done, why, and what it means.
Technical detail (file lines, addresses, code) is in
[TECHNICAL-NOTES.md](TECHNICAL-NOTES.md).

## Goal

Make the small 2.13" e-paper tag, which runs a Dialog/Renesas **DA14585**
Bluetooth chip, show up on Apple's **Find My** network the way an AirTag does.
The way to do this is **OpenHaystack**. Ideally the tag also keeps working as an
e-paper clock or display.

Starting point: the open-source tag firmware at
https://github.com/seriaTvT/DA14585-ESL-213 (copied into `vendor/` here).

---

## Session 1 - 2026-12-05: feasibility check (no code changed, nothing flashed)

### What was done

1. Downloaded the e-paper firmware and read its main code, its settings files,
   and its README.
2. Looked up the exact radio packet that OpenHaystack sends.
3. Checked this computer for the tools the build needs.

### What we found

**Short answer: yes, it can be done, and this firmware is a good base.** The
chip can send the exact packet Find My needs. There is lots of free flash for
keys. The firmware already supports wireless updates, so after the first wired
flash you will rarely need the programmer again.

Three things have to be fixed along the way:

1. **The tag never sleeps today.** The firmware keeps the chip fully awake. On
   a coin cell that lasts about a week, which is fine on a shelf with a big
   battery and bad on a keychain. The chip *can* sleep: it has the 32 kHz
   crystal that sleep needs. But the startup code re-initialises the screen
   every time the chip wakes, and in sleep mode the chip wakes every couple of
   seconds. That code has to be split into a "first boot only" part and an
   "every wake" part. This is probably the hardest and riskiest step.
2. **Two kinds of Bluetooth advertising must take turns.** Find My needs all 31
   bytes of a non-connectable advertisement. The web control panel needs a
   connectable one. The chip can only do one at a time, so the firmware will
   switch between them, for example 8 seconds of Find My, then 2 seconds open
   for the web panel.
3. **The tag's Bluetooth address must come from the key.** Find My hides the
   first 6 bytes of the key inside the device's address. The firmware currently
   uses a fixed "public" address, so it must switch to a "random static" one
   built from the key. Changing keys over time (rotation) means changing the
   address while running. That has not been proven on this chip yet.

**Screen updates cost the most power once sleep works.** Redrawing every
minute could use about 10 times more power than all the Bluetooth activity put
together. A keychain should probably redraw once an hour, or only when you
connect to it.

**Privacy note.** A tag that always sends the same key can make nearby iPhones,
including your own, show "unknown accessory moving with you" warnings. Rotating
through many keys reduces this. Only use this to track your own things.

### What you need before any code can be tested

- A debug probe: a **J-Link**, or the **DAPLink** you already have (see part 2 below). The J-Link software is
  not installed on this computer yet.
- The **Renesas SDK 6.0.22.1401**. It needs a free Renesas account, so you must
  download it yourself. It is not on this computer.
- A **flash dump of your own tag**, taken first, twice, and compared. It is your
  backup, and it holds the tag's identity record.
- Which tag **type** you have (1-4; see the firmware's README), and a photo of
  the board.
- **macless-haystack** on a computer with Docker and an Apple ID. It makes the
  keys and shows the locations.

### Proposed plan

| Step | What | Done when |
|---|---|---|
| 0 | Install tools, dump the flash, and build and flash the **unchanged** firmware | Tag shows the clock and the web panel connects |
| 1 | Beacon only: one key, Find My packet, key-based address | Phone scanner sees the right bytes, and a location appears in macless-haystack |
| 2 | Take turns with the web-panel advertising | Both work |
| 3 | Make sleep work and measure current | Average current in the tens of µA |
| 4 | Key rotation from a key list stored in flash | Address and key change on schedule |
| 5 | Nice-to-haves: upload keys over Bluetooth, show battery or key number on screen | - |

### Decisions still open (yours)

- Should the tag stay an e-paper clock, or become a Find My tag that shows a
  mostly static picture? The second option is simpler and saves battery.
- One fixed key, or rotating keys? Rotating keys reduce tracking warnings and
  need step 4.

---

## Session 1, part 2 - 2026-12-05: can a DAPLink replace the J-Link?

### Question
You have a DAPLink (CMSIS-DAP) probe and asked whether it can be used instead of
a J-Link.

### Answer: yes, with one extra piece of software we have to write

- The DAPLink speaks the same 2-wire debug protocol (SWD) as a J-Link. With
  **OpenOCD** (already installed here, version 0.12.0) it can connect to the
  DA14585, stop it, read and write its RAM, and load a program into RAM and
  run it.
- What it **cannot** do by itself is read or write the tag's **flash memory
  chip**. The DA14585 has no flash inside it. Its program lives on a separate
  small SPI flash chip, and the J-Link only manages this with a helper program
  from Dialog. OpenOCD has no such helper for this chip.
- The fix is to write our own small helper ("stub"). OpenOCD copies it into the
  tag's RAM and runs it. The helper then reads or writes the flash chip in
  pieces, passing the data through RAM. This handles both jobs we need:
  **backing up the flash first**, and **installing the new firmware**.
- After the first install, the firmware can update itself over Bluetooth
  (SUOTA), so the probe is rarely needed again.
- Someone else's firmware for the same tag (HMCLOCK-EN) uses a DAPLink this
  way. It loads into RAM, then the firmware copies itself into flash. That
  confirms the RAM-loading part works on these tags.

### What we checked on your desk
- Your probe is plugged in: "CMSIS-DAP_LU", firmware 1.0. That is the older,
  slower USB mode, but it is fast enough for a ~40 KB firmware.
- It connected, but **to a different board**: a GigaDevice Cortex-M3 chip
  (probably a GD32 board), not the tag. The tag would report a Cortex-M0. We
  only read identity registers, so nothing on that board was stopped or
  changed.

### Wiring the tag to the DAPLink
| DAPLink | Tag test pad |
|---|---|
| SWDIO | SWD / SWDIO (chip pin 25) |
| SWCLK | SWC / SWCLK (chip pin 26) |
| GND | GND |
| 3V3 / VTref | VCC, or power the tag from its battery and connect VTref only |

Do not power the tag from both the probe and a battery at the same time.

### Added
- `tools/openocd/da14585.cfg`: an OpenOCD setup for the tag over the DAPLink,
  with a "load into RAM and run" command.

---

## Session 1, part 3 - 2026-12-05: the flash helper for the DAPLink (built and tested; not yet run on the tag)

### What was built
A tool called **sflash** (`tools/sflash/`) that lets the DAPLink back up and
write the tag's flash chip. It has two parts:

- **The stub**: a tiny program, 1.5 KB, that the tool puts into the tag's RAM.
  It talks to the flash chip by switching the chip's pins on and off directly.
  It does not depend on anything the tag's own firmware set up.
- **sflash.py**: the program you run on the PC. It starts OpenOCD, loads the
  stub, and passes it commands and data through a shared area of RAM (the
  "mailbox").

### Where the numbers came from
Every chip address the stub uses (pins, power control, watchdog, chip ID) was
looked up in the **official DA14585 datasheet** (Renesas, revision 3.4,
March 2022), not written from memory. A copy is saved in
`docs/datasheets/`. The flash wiring (which pins go to the flash chip) comes
from the ESL-213 firmware's own source code.

### Safety rails built in
- **It refuses the wrong chip.** Before stopping anything, it checks that the
  chip is a DA14585. It checks three ways, including the chip's own "585"
  label.
- **The backup is read three ways.** The flash is read twice over the wire,
  and the tag also computes a checksum itself. All three must agree, or the
  backup is rejected.
- **It never touches the tag's identity.** The two areas that make the tag
  bootable and say which screen it has can't be changed without an extra
  switch. Both the PC tool and the stub check this.
- **Writing needs a backup of this same tag**, checked by comparing those
  identity areas.
- **Data is checked before anything is erased**, so a glitch on the wires
  can't put bad data into flash. Every written block is checked afterwards.
- **Only blocks that actually change are erased**, and the start of a firmware
  image is written last. If power is lost half-way, the tag still boots its
  other copy of the firmware.

### How it was tested without the tag
- A **simulator** written for this: a software model of the chip's pins and
  of the flash chip, accurate down to each clock tick. The real stub code
  and the real PC tool run against it. Results: 4,241 checks in C and 18
  Python tests, all passing.
- **Proof that the tests can catch mistakes**: three bugs were planted on
  purpose (reading the data at the wrong clock moment, writing past a page
  boundary, removing the identity protection). The tests caught all three.
- **On your real probe**: `sflash.py check` started OpenOCD, read the chip ID,
  and correctly refused the GD32 board. Nothing on that board was halted or
  written.

### Not yet proven (needs the tag)
- That the stub starts on the real chip and reads the flash ID (expected
  `A14013`).
- Speed: roughly a minute for a full backup is expected, but not measured.
- If the tag's firmware has the chip in a deep-sleep state when the probe
  connects, connecting may need a retry or a power-cycle.

### Next steps when you are back
1. Wire the tag (see `tools/sflash/README.md`) and run `sflash.py check`.
2. `sflash.py info`: flash size, firmware banks, which board type.
3. `sflash.py dump backups/tag1-stock.bin`: the backup. Keep it safe.
4. Power-cycle the tag and check it still works normally.

---

## Session 1, part 4 - 2026-12-05: first contact with the real tag

### What was done
The tag was wired to the DAPLink. We identified it, read its layout, made the
backup, and checked the backup against the tag. Nothing was written to the
tag.

### What happened
- **The first connection failed** ("cannot read IDR", meaning no answer on the
  debug wires). At the probe's default speed (1 MHz) it never answered in 10
  tries. At 400 kHz it answered on the 3rd try, and after that every run
  worked first time. Likely causes: the firmware sleeping between radio
  bursts, or wiring that is fine but not perfect. The tool now uses 400 kHz by
  default and retries automatically.
- **The chip is confirmed**: DA14585, revision A.
- **The helper (stub) worked on the real chip at the first attempt.** It read
  the flash chip's ID, `A14013` (512 KiB), exactly what was predicted.
- **Tag type: Type 1** (board variant B, 2.13" 122x250 "A53" screen). *(Wrong - corrected in part 8: it is Type 4, 104x212.)* The
  firmware banks are at 0x2000 and 0x14000.
- **Backup made**: `backups/tag1-type1-as-received.bin`, 512 KiB. It was read
  twice, both reads plus the tag's own checksum agreed, and it took 165
  seconds. A second check ("verify") compared every 4 KB block with the tag:
  all match. The file is now read-only, with a SHA-256 checksum beside it.

### Surprise: this tag no longer has its factory firmware
- Bank 1 holds **HMCLOCK-EN version 5**, the open-source clock firmware
  mentioned in part 2. Its checksum is valid, so this is what the tag runs.
- Bank 2 holds an older e-paper clock firmware whose checksum does not match
  its header, so the bootloader most likely ignores it.
- So the backup is "as received", not "factory original". That is fine: it is
  still a working, complete copy of this tag.

### Good news for the Find My plan
The whole upper half of the flash (from 0x40000) is empty, 388 KiB free in
total. That is plenty of room for the Find My keys.

### Leave the tag in a normal state
The helper stopped the tag's firmware. **Power-cycle the tag** (battery out
and back in) and it boots HMCLOCK again.

---

## Session 1, part 5 - 2026-12-05: can we use SDK 6.0.24.1464 instead of 6.0.22.1401?

**Short answer: probably yes, after a few checks once it is unpacked.**

- The ESL-213 firmware was built and tested on 6.0.22. In its build scripts the
  version appears only in default folder paths, which can be overridden.
- Renesas lists four changes in 6.0.24 (SDK Porting Guide, "Key Updates in
  SDK6.0.24"), all security features: image signing in `mkimage`, a secondary
  bootloader that can boot signed images, SUOTA "anti-rollback" (refusing
  older firmware), and a Secure Storage API. None of them is about the
  DA14585 linker script, the startup code, the compiler, advertising or sleep.
- **One trap to check by hand.** The ESL-213 project generator patches a bug
  in the SDK's linker script: startup clears 4x too much RAM. If 6.0.24 fixed
  the same bug in the *startup code* instead, the patch would make startup
  clear only a quarter of what it should, and nothing would warn us. Before
  running the generator, read the linker script and the startup code together.
- Also: regenerate the e2 studio project from 6.0.24's own example rather than
  reuse the committed one, and check that SUOTA anti-rollback is off (or
  compatible) before the first over-the-air update.
- The risk is low: we have a verified backup and a working way to rewrite the
  flash over the DAPLink, so a bad build can always be undone.

---

## Session 1, part 6 - 2026-12-05: SDK 6.0.24 unpacked and checked

### What was done
- The SDK zip (`SDK_6.0.24.1464.zip`) was copied from Downloads to `sdk/`,
  checksummed, checked for unsafe paths, unpacked to
  `sdk/DA145xx_SDK/6.0.24.1464/` (103 MB), and the zip made read-only as the
  clean copy. Your Downloads copy was left as it was.

### Results of the checks
1. **The startup bug is already fixed in 6.0.24.** In 6.0.22, startup cleared
   4x too much RAM, and ESL-213 patched that. In 6.0.24 Renesas fixed it in the
   same place, for every entry our build uses. So the ESL-213 patch must
   **not** be applied. As written, the generator would stop with an error
   (the safe kind of failure), so it needs a small change: treat the new form
   as "already fixed".
2. **Project generator inputs are all there.** All three places it edits
   exist in 6.0.24's example project, and all 8 SDK files it links exist.
3. **Over-the-air updates:**
   - Anti-rollback is a new optional check that only runs if the firmware
     switches it on. ESL-213 does not, and it must stay off, because
     ESL-213's version text ("U1-W10") would be rejected as a bad format.
   - The firmware header format is unchanged (64 bytes, the same as on the
     tag), so the tag's own bootloader will still accept updates.
   - Image signing and secure storage are separate and not built in.
4. **Build tools:** like 6.0.22, the main project expects Renesas' e2 studio
   with LLVM. 6.0.24 also ships a GCC version of the same example, which could
   use the compiler already installed here. Waiting for your choice.

---

## Session 1, part 7 - 2026-12-05: firmware builds with plain GCC; product defined

### Build route: plain GCC (your choice)
- New build in `firmware/` (our working copy of the ESL-213 firmware;
  `vendor/` stays untouched):
  - `firmware/gcc/Makefile` builds it with the arm-none-eabi-gcc already
    installed, using the same settings as Renesas' own GCC example project.
  - `firmware/gcc/sources.mk` and `includes.mk` hold the file lists, taken
    from ESL-213's project.
- **Found and fixed a startup bug in the SDK's GCC files.** In 6.0.24 Renesas
  fixed the "clear 4x too much RAM" bug only for e2 studio. The GCC linker
  script still has it (plus a 4x over-copy). Our build makes a corrected copy
  at build time (`fix_ldscript.py`); the SDK itself is not edited.
- **Proven on the built file**, not just by reading code: `make
  check-startup` reads the finished firmware and shows every startup table
  entry is a word count that matches its memory region.
- One more GCC-only fix: the startup file is compiled without link-time
  optimisation, because its fault handlers would not assemble otherwise.
- Linker warnings about "absolute symbols" were checked: 12 calls into the
  chip's ROM land exactly on the right ROM addresses. Harmless.
- Result: `firmware/gcc/build/hema_epd_clock.bin`, 48 KB (ESL-213's LLVM
  build is about 40 KB). It fits easily in this tag's 72 KB firmware bank.
- **Not yet run on the tag.**

### What the product should do (your clarification)
- Mainly a **Find My (OpenHaystack) tracker**.
- The screen shows a **picture or text and is never refreshed on its own**.
  E-ink keeps the image with no power.
- **A button** (you will add it):
  - **hold** = "drawing mode": the phone connects and draws a picture or
    writes text;
  - **short press** = show the next stored page.
- **Vietnamese text.**
- ESL-213 is just the base, for its screen driver and Bluetooth plumbing. Its
  clock, drawing language and Chinese/Japanese fonts are not needed.

### What this changes (all for the better)
- **No clock, no timed redraws.** The biggest power cost is gone. The screen
  only changes when you press the button.
- **No advertising conflict.** Normally the tag only sends Find My packets. It
  is connectable only in drawing mode, after a long press.
- **Vietnamese the easy way (proposed):** the phone turns text into a picture
  using its own fonts, which already have every Vietnamese accent. The tag
  then only stores and shows pictures. No font tables on the tag, and any
  font or size works.
- **Pages:** one full-screen picture is about 4 KB, so the free flash (388 KB)
  holds dozens of pages next to the Find My keys.
- **Button pin (proposed): P0_4**, the debug-serial pin. It is usually brought
  out to a test pad on these boards, and it can wake the chip from sleep.
  Needs checking on your board.

---

## Session 1, part 8 - 2026-12-05: CORRECTION - the tag is Type 4, not Type 1

### What was wrong
Part 4 said "Tag type: Type 1 (122x250 screen)". **That was wrong.** You
identified the board as **Type 4** from the ESL-213 documentation: board
variant B with the **smaller 104x212 "A41" screen**.

### Why the earlier guess was wrong
It rested on two clues in the flash, and both are explained by the tag having
been reflashed before it reached us (it was running HMCLOCK, not factory
firmware):
- The firmware banks sit at 0x2000/0x14000, the layout ESL-213 saw on Type 1
  tags. Whoever installed HMCLOCK may have rewritten that. The location of the
  banks does not prove the type.
- The board record (the tag's "identity card" at 0x39000) is blank. ESL-213
  warns that a full-flash write erases it. On a factory Type 4 it would say
  "A41 104x212".

### What this means
- **ESL-213 firmware would draw for the wrong screen size** on this tag,
  because a blank record means "122x250" to it. This must be fixed before the
  firmware is useful. Two options: write the correct record back (`a41-b`:
  panel byte 0x09, built-in pins), or make our firmware assume 104x212.
- **Screen waveform:** two Type 4 tags can need different settings, depending
  on the screen's production lot (printed on its ribbon cable). The panel's
  own built-in waveform ("OTP") works on every lot. It is slower (about 3
  seconds) but adjusts for temperature. Since our screen only changes when you
  press the button, the speed does not matter, so OTP is the safe choice.

### Fixed
- The backup is renamed `backups/tag1-type4-as-received.bin` (same bytes;
  checksum re-verified).
- `sflash.py info` no longer claims a type from the bank layout, and now warns
  loudly when the board record is blank.

---

## Session 1, part 9 - 2026-12-05: your decisions; identity record fixed; new build runs on the tag

### Your decisions
- **Identity record:** write the correct Type 4 record (`a41-b`) back.
- **Find My keys:** one fixed key first, rotating keys later.
- **Button:** on **P0_4** (test pad; check it with a multimeter).
- **RAM test** after the record fix.

### Identity record written
- Wrote 16 bytes at 0x39000: `09` then fifteen `FF`. That is "A41 104x212
  screen, built-in pin map", made with ESL-213's own tool function, so the
  bytes are exactly what its firmware expects.
- The sector was completely blank before, so nothing was lost.
- Checks afterwards:
  - `sflash.py info` reads it back as "panel A41 104x212, built-in (variant B)".
  - Comparing the whole flash to the backup shows exactly one 4 KB block
    differs, the record's. Nothing else was touched.
- The backup file stays as received (blank record). To return the tag to
  exactly how it arrived, restore the backup with `--allow-protected`.

### New firmware tested from RAM (nothing written to flash)
- Loaded our GCC build into the tag's working memory and started it.
- The loading steps now follow Renesas' own debug script: stop the watchdog
  (the safety timer that resets a stuck chip), point the chip's start-up
  address at RAM, then load.
- **It works:**
  - The PC's Bluetooth sees it advertising as **`Tag-6861E4`** (address
    18:BC:5A:68:61:E4) with ESL-213's services.
  - Peeking at the processor twice shows it idling normally in our
    firmware's main loop, waiting for the next event. No crash.
- This proves the whole GCC build route on the real chip, including the
  startup fix.
- The test copy disappears at power-off. Power-cycling brings back HMCLOCK
  from flash.
- **Still to confirm by eye:** whether the screen drew ESL-213's start-up
  picture at the right size (104x212).

---

## Session 1, part 10 - 2026-12-05: screen did not change - wrong waveform, fixed

### What happened
You reported the screen did not change during the RAM test.

### What I found (by reading the firmware's memory while it ran)
- The firmware itself was fine: it read the identity record, chose the right
  size (104x212) and the right pins (the same pins HMCLOCK uses), and sent a
  full picture.
- But the screen said "done" after only about 0.2 seconds. A real e-ink
  refresh takes about 3 seconds.
- ESL-213's own notes explain it: Type 4 screens come from different
  production batches. Some have a controller that expects a 10-step drive
  pattern (the "waveform", the sequence of voltages that moves the ink). The
  default build sends a 7-step one, which on those screens does nothing at
  all.

### Fix
- Rebuilt with the screen's **own built-in waveform** ("OTP": stored inside
  the screen at the factory). It works on every batch and adjusts for
  temperature.
- Result: the screen now stays busy for **about 3.65 seconds**, a real
  refresh. That matches ESL-213's measurement for screen batch
  `E213A41N194NM1`, so your screen is probably that batch (the code is
  printed on the screen's ribbon cable).
- Our build now uses the built-in waveform by default. It is slower than the
  fast table, but our screen only changes when you press the button, so
  speed does not matter.
- **Confirmed by you: the screen now shows the clock.** The GCC build works on
  your tag from start to finish: start-up, Bluetooth, flash and screen.

---

## Session 1, part 11 - 2026-12-05: Find My beacon works (one fixed key, from RAM)

### Also decided by you
- **No clock and no calendar** in this project. They will be removed next,
  which also saves battery (the clock redraws the screen every minute).

### What was built
- **Key generator** `tools/findmy/genkeys.py`. Makes the Find My key pair on
  your PC. Writes the same files as the macless-haystack tool, so its web app
  can import them, plus a small file for the tag holding only the **public**
  half. It uses proper cryptographic randomness (macless-haystack's own
  script does not).
- Your tag's key: `keys/keychain1/`. **Private:** `keychain1.keys` and
  `keychain1_devices.json` let anyone holding them see where the tag is. Keep
  them on your PC.
- **Firmware Find My module** (`findmy.c`):
  - reads the public key from the empty half of the flash (0x041000);
  - checks it with a checksum;
  - builds the Bluetooth address and the 31-byte Find My packet from it.
- **How the tag behaves now:**
  - for 60 seconds after power-up: connectable as before (so a phone can
    still reach it until the button exists);
  - then: only Find My packets, every 2 seconds;
  - with no key stored: exactly as before.
- **Tests on the PC:** the firmware code was checked against the generator for
  1, 2 and 50 keys. It also refuses blank, damaged or cut-off key stores and
  flash read errors. All 5 tests pass.

### What happened on the tag
- To write the key, the write tool demanded a backup matching the tag. The
  identity record we added earlier no longer matched the old backup, so I made
  a **fresh full backup**, `backups/tag1-type4-with-record.bin`. It differs
  from the as-received one only in the identity record. Then I wrote the
  44-byte public key store to 0x041000 (verified).
- Loaded the new firmware into RAM (flash firmware untouched):
  - **First 60 s:** connectable as `Tag-XXXXXX` at address
    **<key-0 address>**, exactly the address the key calls for.
  - **After 60 s:** the first normal PC scan saw nothing. Linux hides
    advertisements that do not say "discoverable", and Find My packets
    deliberately do not. A scan with a Bluetooth-LE filter showed the tag
    sending Apple Find My data, and **the bytes match the generator's
    prediction exactly**.
  - Also added a small diagnostic record in the firmware (`findmy_diag`) that
    shows what the Bluetooth stack answered: "connectable advertising
    cancelled", one beacon started, no refusal.

### What this means
The tag can now act as an OpenHaystack tracker. It is not tracking in real
life yet, for two reasons:
1. The firmware runs from RAM only, so a power-cycle brings back the old
   clock firmware. It has to be written to flash (next steps).
2. Seeing its location needs macless-haystack (Docker + an Apple ID). You
   import `keys/keychain1/keychain1_devices.json` there. Reports appear once
   iPhones have passed by the tag.

---

## Session 1, part 12 - 2026-12-05: clock removed; firmware now permanent in flash

### Your question: do you need a Mac or an iPhone?
No. macless-haystack's README lists only **Docker, Python and an Apple ID with
two-factor login by SMS (text message)**; it says other second-factor methods
are not supported. The location reports come from other people's iPhones that
pass by your tag, and macless-haystack downloads them with your Apple ID.

### Clock and calendar removed
- New setting `EPD_CLOCK` (off). With it off, the 1-second clock never starts,
  so the screen is drawn **once at power-up** and again only when a phone
  sends something.
- The clock face is replaced by a still placeholder: **"KEYCHAIN / no
  pictures yet"**. It will be replaced by your stored pictures in the next
  steps.
- Tested from RAM: after 75 seconds the clock counter was still 0, and the
  screen refreshed exactly once (about 3.6 s, at power-up).

### Firmware written to flash (permanent)
- Checked first what ESL-213's image tool copies from the tag's existing
  firmware slots. It copies **nothing**. ESL-213 found by taking apart the
  chip's built-in start-up program (the "bootloader") that it reads only six
  fields, and their tool now builds those fresh.
- How the tag chooses: it has two firmware slots and starts the valid one
  with the newer number, *if its checksum is right*, otherwise the other one.
- Slot 1: HMCLOCK (number 1, checksum OK). **Kept as the safety net.**
- Slot 2: an old firmware with a broken checksum (never used). **Our firmware
  now goes here**, number 2, so it is chosen. If it were ever damaged, the
  tag would fall back to HMCLOCK instead of being stuck.
- New helper `firmware/gcc/make_bank.py` (`make bank`). It builds the slot
  image with ESL-213's own header code, picks the number, and refuses if
  there is no working fallback.
- Written and verified (12 sectors, 48 KB).

### Tested: starting from flash
- I made the chip restart through its normal start-up path, without you
  pulling the battery (details in the technical notes).
- Before the restart, I put a marker value into the tag's working memory. After
  the restart it had been replaced by our firmware's own data, so the firmware
  really was copied from flash, and it is ours, not HMCLOCK.
- From flash it behaves as in the RAM test: connectable as `Tag-XXXXXX`,
  then Find My packets with exactly the expected bytes, and no clock.
- **Still to do: one real power-off/on by you**, to confirm the screen shows
  "KEYCHAIN" after a cold start.

### Important: battery life is still short
The chip still never sleeps (ESL-213 shipped with sleep turned off), so a coin
cell lasts days, not months. Turning sleep on is a later step on the list.
Until then, use a fresh battery or the probe's power for longer tests.
*(Update, part 13: sleep is now on.)*

---

## Session 1, part 13 - 2026-12-05: sleep, button, picture pages, phone page

You asked for all three next steps. All three now run on the tag and are
permanently installed in firmware slot 2 (HMCLOCK is still the fallback in
slot 1).

### Your question: does Chrome on iPhone do Web Bluetooth?
No. Every browser on iPhone, Chrome included, has to use Apple's Safari
engine, and Apple has declined to add Web Bluetooth. On iPhone use the free
**Bluefy** browser app. On Android, normal Chrome works.

### 1. Sleep is on
- The chip now goes into "extended sleep" between radio packets, and wakes for
  each Find My packet (every 2 s), a button press, or a timer.
- It is kept awake only while something needs it: while the screen is being
  redrawn (sleeping in the middle of a redraw damages the picture, which the
  HMCLOCK author also found), and during a Bluetooth firmware update.
- The screen and the flash chip are now switched off when not in use. Before,
  the screen controller was left powered all the time.
- **Tested:** in Find My mode the sleep counter went up once per radio
  packet (5 times in 10 s, packets every 2 s), so the chip sleeps between
  every packet. The keep-awake count returned to 0 after every redraw. The
  Find My packet bytes were still exactly right.
- **Not measured yet:** the actual current. That needs a meter (a µA meter or
  a "power profiler"). Until then, the battery life is an estimate: months
  rather than days.

### 2. The button (P0_4 to GND)
- **Short press:** next stored picture.
- **Hold for 1.5 s:** drawing mode. The screen shows "DRAWING MODE / connect
  your phone to / Tag-XXXXXX", the Find My signal pauses, and a phone can
  connect for 3 minutes. Hold again (or wait, or disconnect) to go back.
  If nothing new was sent, the previous picture comes back.
- **Tested without soldering:** I imitated the button by switching the pin's
  internal resistor from "pull up" to "pull down" through the debug probe, so
  the pin reads as pressed without anything being driven. Results:
  - a long press entered drawing mode; the PC connected and saved a picture;
    after disconnecting, Find My started again with the right bytes;
  - short presses cycled through the saved pictures (5 → 7 → 3);
  - with sleep on, a press woke the sleeping chip and changed the picture.
    (My fake press looked like two short presses there, because each
    wake-up resets the pin to "pull up". A real button holds the pin low, so
    it will not do that.)
- **Update:** you soldered the button and confirmed it works.

### 3. Picture pages
- The tag keeps up to **16 pictures** in its flash chip (4 KB each, from
  address 0x42000). Each one is checked with a checksum, so a picture that was
  only half saved (for example the battery fell out) is ignored instead of
  shown broken.
- At power-up it shows the first saved picture, or "KEYCHAIN / no pictures
  yet" if there are none.
- **Saved on the tag now (test pictures):** slot 3 (a test pattern), slot 5
  (the same pattern) and slot 7 ("Xin chào!" plus Vietnamese letters,
  made on the PC). You can delete them from the phone page.

### The phone page (`web/index.html`)
- One file. It connects to the tag, and lets you draw with a pen/eraser, type
  text, or load a photo (turned into black and white dots). Then you pick a
  slot and press Save.
- Text is drawn by your phone's own fonts before it is sent, as a picture. So
  Vietnamese accents look exactly as typed, and the tag does not need any
  Vietnamese font of its own.
- The tag cannot send pictures back, so the page keeps its own small copies
  (thumbnails) in the browser.
- **To open it on a phone it must come from an "https" address.** Options:
  put it on GitHub Pages (free), or for a quick try open it on this PC in
  Chrome at `http://localhost`. I have not tested it in a real phone browser
  yet; its code was checked, and it uses exactly the same commands as the PC
  tool `tools/keychain_ble.py`, which was tested on the tag.

### What this means
The keychain does everything you described except rotating keys: a Find My
tracker that sleeps, shows saved pictures, changes them with a button, and
takes new ones from a phone. What is left: solder the button, try the phone
page on your phone, measure the current, set up macless-haystack, and later
rotating keys.

---

## Session 1, part 14 - 2026-12-05: the phone page works; can the screen do grey?

- You opened `web/index.html` as a local file in Chrome; it connected to the
  tag and works. Next: put it on GitHub Pages so phones can use it.
- **Grey levels:** the screen is officially black-and-white, but its
  controller has two picture memories. With a hand-made waveform (instead of
  the one built into the screen) the four combinations of the two memories
  can be shown as **white, light grey, dark grey and black**. Other people do
  this on the same kind of controller. Costs and risks:
  - the waveform has to be tuned by trial on your screen, and greys can look
    uneven, depend on temperature, and drift slightly over days;
  - each picture needs twice the space (8 slots instead of 16, unless we use
    more of the empty flash);
  - a badly balanced waveform can leave faint "ghosts" if used a lot, so it
    would be an option per picture, not the default.
- Until then, photos already look grey-ish through dithering (dot patterns).

---

## Session 1, part 15 - 2026-12-05: getting the project ready for GitHub

You asked to put the whole project on your GitHub and host the phone page
there, then to try grey levels (as a setting in the code).

- **Kept off GitHub** (listed in `.gitignore`): `keys/` (your Find My private
  key), `backups/` (copies of your tag's memory), `sdk/` (Renesas does not
  allow sharing it), the Renesas datasheet, and build outputs.
- **Hidden in the notes:** the tag's Find My address and packet bytes are
  replaced by placeholders such as `<key-0 address>` and `Tag-XXXXXX`, so
  readers of a public repository cannot recognise your keychain's signal.
  The real values are still in `keys/`.
- **Phone page moved** from `web/index.html` to `docs/index.html`, because
  GitHub Pages can publish a `docs` folder directly. The earlier `publish/`
  folder is no longer needed and was removed.
- The two projects we build on (ESL-213 and HMCLOCK-EN) are linked as
  "submodules", pointers to their own GitHub pages at the exact version used,
  not copied.
- Licence: GPL-3.0, because ESL-213 is GPL-3.0 and our firmware is built from
  it.
- A README explains what the project is, how to build it, and how to install it.
- Pushed to https://github.com/anhtu0310/epaper_openhaystack. The phone page
  address will be https://anhtu0310.github.io/epaper_openhaystack/ after you
  switch on GitHub Pages.

---

## Session 1, part 16 - 2026-12-05: how to see the tracker on an iPhone

- An OpenHaystack tag **cannot be added to Apple's Find My app**. Apple only
  lists its own devices and certified accessories there.
- Passing iPhones still report the tag's location to Apple without knowing
  it is not an AirTag. Those reports are encrypted with the tag's key.
- To read them you run **macless-haystack** on a computer (this PC is fine):
  two Docker containers, one that logs in to Apple with an Apple ID (2FA by
  SMS) and one that fetches and decrypts the reports. Its web page then shows
  the tag on a map, and works on an iPhone in Safari.
- Docker is not installed on this PC yet.
- The file you load into it, `keys/keychain1/keychain1_devices.json`, holds
  the private key. It stays on your own devices and never goes to GitHub.
- **With a real Mac?** Still not in Apple's Find My app. The original
  OpenHaystack Mac app can show it, but it relies on a Mail-app plug-in, and
  Apple removed support for that kind of plug-in in macOS 14 (Sonoma). So it
  only works on macOS 13 or older (13 needs a community patch).
  macless-haystack remains the recommended way.
- **You have a Big Sur (macOS 11) Mac**, the system the OpenHaystack app
  was made for. I read the app's source code (v0.5.3): its "Import
  accessories" button takes a JSON list with `name`, `id` and a base64
  `privateKey` (the raw 28-byte key). Our `keychain1_devices.json` already
  has exactly that, so it can be imported without converting. The app
  fetches reports for every imported accessory. Not yet tried on the Mac.

---

## Session 1, part 17 - 2026-12-05: first checks with real Apple devices, beacon logger, ESP32

### Viewing the tracker from a Mac (OpenHaystack app)
- You have a **Big Sur (macOS 11)** Mac, the system the original
  OpenHaystack app was made for.
- I read the app's source code (v0.5.3). Its "Import accessories" button
  reads a JSON list with `name`, `id` and `privateKey` (the raw 28-byte key in
  base64). Our `keychain1_devices.json` already has exactly that, so it
  imports without conversion.
- I copied that file (it holds the private key) to your USB stick, next to
  your oscilloscope files, checked the copy, and unmounted the stick.
  **Delete it from the stick after importing.**
- **Result: the keychain shows a green dot in the app.** In the app's code,
  green means "the Mac's own Bluetooth heard a Find My packet matching this
  key in the last 2 minutes". So the key, the packet and the import are
  right. (Orange would mean "reports received but not heard now"; red means
  neither.)

### Questions answered
- **Can a friend's iPhone test it?** Yes. Any iPhone with Bluetooth, internet,
  location and the Find My network on reports the tag. The location shows
  up in the Mac app, not on that iPhone.
- **Minimum iOS:** iOS 13 (when Apple started the offline-finding network),
  so an iPhone 6s or newer.
- **How often does it advertise?** Find My packet every 2 s on all three
  advertising channels; connectable advertising every 0.69 s during the first
  60 s after power-up and in drawing mode. A setting (`FINDMY_ADV_MS`) can
  change the 2 s; a longer gap saves battery.
- **Viewing on a phone:** possible with macless-haystack. A small server on
  this PC does the Apple login; the phone only shows the map (Android app,
  or the web page on iPhone, which needs an https server address, e.g. via
  Tailscale). Not set up yet; Docker is not installed on this PC.

### Beacon and signal-strength logger (`tools/beacon_log.py`)
- Prints every packet the PC hears from your devices (time, device, Find My or
  connectable, signal strength, gap since the previous one), saves them to a
  CSV in `logs/` (kept off GitHub, it contains the addresses), and prints a
  summary every minute.
- Finds devices from **public** keys only: the keychain's key file, and
  `keys/<name>/<name>.advkey` files for other OpenHaystack devices.
- First test on the keychain: packets exactly 2.00 s apart, all matching the
  key, about -45 dBm next to the PC. Longer gaps are packets the PC missed,
  not packets the tag skipped.

### Your ESP32 OpenHaystack test node
- You pasted its keys. I saved only the advertisement key (public) as
  `keys/esp32/esp32.advkey`; the private key was not stored anywhere.
  (Because it was pasted into this chat, make a new key for that node if you
  ever share the conversation.)
- The logger now watches both. 30 s test: both heard, every packet matches
  its key; the ESP32 was heard 4 times (shortest gap 4 s).

### No location yet
- After an hour with an iPhone 7 next to the tag, no location appeared in
  the Mac app.
- Ruled out: Apple's iOS 18.2 change (iPhones only accept "random static"
  Bluetooth addresses). Our address is random static, and an iPhone 7 runs at
  most iOS 15 anyway.
- Proven fine: the tag's packet and key (green dot).
- Open questions for you: the iPhone's Find My settings (iCloud signed in,
  Find My iPhone and Find My network on, Location Services on), and whether
  the Mac app shows its Mail plug-in as active (green) and any error on
  reload. The app is from 2023 and may no longer be able to download reports.
- The ESP32 node is a useful comparison: if it gets a location and the
  keychain does not, the problem is on our side.
- Reliable fallback test: macless-haystack on this PC with the same key file.

---

## Session 2 - 2026-12-06: status screen, QR code, password, slideshow, elder mode

**What you asked for:** remove the test pages; when there is no picture show a
status screen with the battery; a QR code to the website in drawing mode; a
password so strangers cannot change the tag; a slideshow that can be switched
off; more technical information on the website; an "elder mode" with contact
pages for an elderly person or a child who gets lost. You also picked grey
levels, a battery display and phone-page upgrades from my list, then asked to
keep those for later (saved, not started).

**Your design choices (asked 2026-12-06):**
- Security: an owner password. The browser remembers it. The tag checks it
  with a challenge/answer (see glossary), so the password itself never goes
  over the air.
- Elder mode: "locked contact mode". Only the contact pages show. The button
  cycles through them, and the tag goes back to contact page 1 two minutes
  after a press. Drawing mode needs a 5-second hold, so the wearer does not
  open it by accident. Normal pictures are kept, only hidden.
- Slideshow: off, 1 h, 3 h, 6 h, 12 h, 1 day, 2 days or 7 days.
- Status screen: shown when there are no pictures, and as the last stop of the
  button cycle. Redrawn once a day while it is showing, so the battery number
  stays fresh.

### What the tag now does (new firmware "kc 2.0", built but not yet on the tag)

- **Status screen** instead of the old "KEYCHAIN / no pictures yet" text. It
  shows the battery (volts and percent, in a black band at the top), whether
  Find My is on, the tag's name, pages used, the slideshow setting, normal or
  elder mode, whether a password is set, the temperature, how long it has run,
  and the firmware version. A short press after the last picture shows it.
- **Drawing mode screen** now has a QR code. Scanning it with a phone opens
  the website (https://anhtu0310.github.io/epaper_openhaystack/). Next to it:
  the tag's name, "open for 3 min", "press: cancel", and a black "NO
  PASSWORD!" warning while no password is set. (On an iPhone the camera opens
  Safari, which has no Bluetooth; open the page in the Bluefy app instead.)
- **Password.** Once set, nobody can draw, change pages, change settings or
  update the firmware without it. Three wrong tries and the tag hangs up.
  Holding the button is still needed too: the tag is only reachable in drawing
  mode or in the first minute after the battery goes in.
- **Slideshow.** The tag changes to the next picture on its own after the
  chosen time. Off by default. It never changes while a phone is connected.
- **Elder mode** as described above.
- **More information for the website:** battery, signal strength, settings,
  running time, sleep and button counters (the "status report", 64 bytes now).

### What the website now does

- Asks for the password when the tag has one, and can remember it.
- A **Tag info** panel, updated every 4 seconds: battery (volts, percent, a
  bar that turns red below 20%), signal strength (how well the tag hears the
  phone), temperature, Find My, name and firmware, running time, which page is
  showing, mode and slideshow, password state, sleep and button counters.
- **Settings:** set, change or remove the password; slideshow; elder mode on
  or off; a "Show status screen" button.
- **Elder / child contact pages:** fill in a form (name, up to 3 people to
  call, home address, medical notes, Vietnamese or English labels). The page
  makes up to 4 screen pages: "TÔI BỊ LẠC - Xin hãy gọi giúp" with the main
  number in large digits, the other relatives, the address, the medical notes.
  Each phone number gets a QR code: a helper scans it and the phone offers to
  call. The pages go into the top slots (16, 15, …) and elder mode is
  switched on. The form is remembered in the browser so it can be edited
  later.
- Fixed an old display bug: rows meant to be hidden (the text options) were
  always visible.

### How it was checked (no tag needed)

- A **preview tool** draws the status and drawing-mode screens on the PC with
  the tag's own drawing code. I looked at the pictures and fixed two layout
  problems (the "%" was cut off; "DRAWING" overlapped "MODE"). A QR reader
  (OpenCV) reads the QR in the picture as the website address, for both
  screen sizes.
- The **password maths** (SHA-256/HMAC) gives exactly the same answers as
  Python's own, and the website's version (the browser's built-in crypto)
  gives the same fixed test numbers.
- **21 tests** for the button, page cycle, settings record and commands. I
  also broke the code on purpose three times; the tests caught each one.
- The **website** was opened in a real browser (Firefox, without a screen)
  with made-up tag data; I looked at every section and the contact pages. The
  QR codes on the contact pages read back as tel:0912345678 and
  tel:0987654321. I fixed a name clash that broke two page tiles and made the
  small lines on the contact page bold so they stay readable on e-ink.
- The firmware builds; about 9 KB of the chip's memory is still free.

### Not done yet (needs the tag on the probe)

- The probe did not answer today ("CMD_INFO failed"); it probably needs to be
  unplugged and plugged in again, with the tag connected.
- Then: run the new firmware from RAM first, install it in slot 2 (the old
  one is saved as `backups/bank2-v1-2026-12-05.bin`), delete the three test
  pages (slots 3, 5 and 7), set a password, and try the website on your phone.

### Things to know

- **Forgotten password:** only the debug probe can clear it. This also resets
  the slideshow and elder settings (commands in TECHNICAL-NOTES section 18).
- The very first password is sent only lightly scrambled. Set it at home, not
  with strangers nearby.
- The password is stored inside the tag's memory chip. Someone who takes the
  tag apart and has a probe can still erase it. It stops random people nearby,
  not a determined thief.
- The website address is fixed in the firmware's QR code. To change it:
  `tools/.venv/bin/python tools/make_qr.py --url <new address>`, rebuild.

Technical details: `notes/TECHNICAL-NOTES.md` section 18.

## Session 2, part 2 - 2026-12-06: the new firmware is on the tag

After you replugged the probe, the tag answered again.

**What I did, in order:**
1. Ran the new firmware from working memory first (nothing written). It
   started, slept normally and answered over Bluetooth with the new
   information (battery, signal strength, temperature).
2. Installed it permanently in firmware slot 2 and checked every written
   part. The old firmware stays in slot 1 as a fallback, and the previous
   slot-2 firmware is saved in `backups/bank2-v1-2026-12-05.bin`.
3. Tested on the real tag over Bluetooth from this PC:
   - password: set, kept after a restart, wrong password refused;
   - without the password, changing pages, settings or drawing is refused;
   - slideshow setting saved and kept after a restart;
   - elder mode: only the contact page shows, the button stays on it, the
     tag starts in it after a restart;
   - status screen drawn on request.
   Afterwards I put everything back: no password, slideshow off, elder mode
   off, so you can set your own.
4. Made a fresh full backup of the tag's memory
   (`backups/tag1-2026-12-06-v2.bin`), then deleted my two test pages
   (the checkerboard in slot 4 and "Xin chào!" in slot 8). Your own three
   pages in slots 1-3 are untouched.

**A problem found and fixed: the connection dropped while the tag drew its
status screen.** The tag itself was fine; only the Bluetooth link was lost.
- First suspect: the chip running out of "stack" (its scratch memory for
  calculations). I measured it: 1,264 of 1,536 bytes used at most, so not the
  cause.
- Second suspect: time. I measured each step of drawing the screen with the
  chip's own clock: waking the screen up takes 323 ms, drawing the status
  text 135 ms, starting the refresh 28 ms. That is about half a second during
  which the chip cannot answer the radio. A Linux PC gives up on a silent link
  after 0.42 s. Picture pages need only about 0.35 s, which is why they
  worked (just).
- Fix: right after a phone connects, the tag now asks it to wait up to 4
  seconds before giving up (a "connection parameter update"; the values also
  follow Apple's rules for iPhones). Tested: status screen and picture changes
  with constant status reads, no more drops. The new firmware with this fix is
  the one installed.

**Still to try (needs you and the real button):** hold the button for drawing
mode and check that the QR code scans with your phone; try the website from
your phone once GitHub Pages is on; set your own password there.

## Session 2, part 3 - 2026-12-06: better contact pages and an info page

You sent a photo of a contact page whose small letters looked broken, and
asked for: clearer text, a choice of header, other QR types, and a general
page you can fill in. All of this is in the phone page (`docs/index.html`);
the tag's firmware did not change.

**Why the letters broke.** The phone drew the text at the screen's real size.
Browsers soften letter edges with grey pixels, and the page then turned every
pixel into pure black or white at "half grey". Thin strokes that fell between
two pixels became light grey and disappeared. Each phone also used its own
built-in font.

**What changed:**
- **Text**: the page now draws everything 4 times bigger, then shrinks it,
  and a pixel turns black when enough of it is covered. Thin strokes now
  survive. A "Text thickness" menu (Normal / Heavy / Thin) changes how much
  "enough" is.
- **Font**: the pages now use **Be Vietnam Pro Bold**, a free font made for
  Vietnamese (licence file in `docs/fonts/`). It comes with the website, so
  every phone makes the same page. I compared it with the old method and
  another font on the same sample before choosing it.
- **Header**: a menu with "I am lost", "I need assistance", "Please contact",
  "Emergency contact" (Vietnamese or English), or "Type my own…". There is also
  a box for the line under it.
- **QR code per contact**: Call, WhatsApp, Zalo, SMS, or your own link
  (Telegram, Facebook, a web page…). WhatsApp needs the international number;
  a "Country code" box (84 by default) fixes numbers that start with 0. A tick
  box adds a small caption under the code ("Quét để gọi", "WhatsApp"…).
- **Long names** now wrap onto two lines instead of shrinking to tiny text.
- **Info page (new section)**: a general page with a title, a big line, some
  text and an optional QR code (any of the above, or plain text such as Wi-Fi
  details). Save it to any slot, and tick "Contact page" to show it in elder
  mode too.
- **Tap a preview** to copy it into the drawing area and fix it by hand.
- The form remembers what you typed, in your browser only.
- On narrow phone screens each contact now uses two lines of the form.
- The drawing tool's text also uses the new method, with the new font
  available as "Be Vietnam (crisp)".

**Checked:** sample pages drawn in a real browser (Firefox, without a
screen); every QR code read back with a QR reader to exactly what it should
open; the long Wi-Fi example correctly showed the "dots are small" warning;
no script errors; the password self-test still passes. Not yet tried from a
phone against the tag. To get it on GitHub Pages, these changes need a commit
and push.

## Session 2, part 4 - 2026-12-06: why small text sticks together

Your zoomed photo of the Wi-Fi page showed small letters running together
(the "e" filled in). I tested the causes one by one on the same text:
- the bold font is too thick at about 11 pixels: the hole in an "e" is
  only about 1 pixel;
- the "Normal" setting turns a pixel black when only 35 % of it is ink
  (chosen so thin strokes don't vanish), so small holes and gaps fill in;
- ordinary fonts don't line up with the pixel grid, so a gap between two
  letters often lands half on two pixels and both turn black.
The shrinking from 4x is not the cause. A semi-bold font with a 45 % cut and
a little extra letter spacing was the cleanest; a regular-weight font was
clean but looked thin and odd to you.

You asked me to check another DA14585 e-paper project
(github.com/T-Anh17/eink_da14585_104x212) for better Vietnamese text. It has
none to reuse: its two "Vietnamese" fonts are the same 29 small letters
without most Vietnamese marks (no ă, đ, ơ, ư, no tone marks); a third,
larger set draws broken shapes and is not used by its code; its web tool
only converts pictures and draws no text. It also has no licence, so it
could not be copied anyway.

The proper fix for small text is a "pixel font": letters drawn by hand on
the pixel grid, so nothing depends on rounding. Next step: compare free
pixel fonts that include all Vietnamese letters and marks.

## Session 2, part 5 - 2026-12-06: proper e-ink fonts on the phone page

You said both the bold and the lighter text still didn't look right, and
pointed me to CrossPoint Reader and to your Vietnamese calendar project,
where you had solved the same problem.

**What your calendar project did:** it used ready-made e-ink fonts from
CrossPoint Reader (an open e-reader firmware). CrossPoint makes them with
FreeType, the text engine most systems use, in a special way:
- each letter is drawn once at the exact pixel size it will be shown at;
- "hinting" is on: strokes are moved to sit exactly on the pixel grid, so a
  stroke is 1 or 2 full pixels wide instead of 1.5 grey ones;
- a pixel becomes black at 38 % ink;
- fairly heavy weights are used so strokes stay solid.
A browser cannot do this itself: it always draws smooth grey edges, which
the tag cannot show. So the page now carries ready-made "pixel fonts".

**What I did:**
- Compared fonts made this way. CrossPoint's Ubuntu font lacks most
  Vietnamese letters (it borrows them from a second font that looks
  different). **Noto Sans** has every Vietnamese letter in one design and a
  free licence, so I chose it.
- Wrote `tools/make_webfont.py`, which makes the pixel fonts (every size
  from 8 to 40 pixels, three weights) into `docs/fonts/`. The website now
  copies those exact pixels for every letter.
- The Thickness menu now picks a real weight: Light, Normal (Bold), Heavy.
- Added a test (`tools/findmy/test_webfont.py`). It checks that the holes in
  "e", "a", "o", "ê", "ơ" stay open. It immediately caught that the heaviest
  weight closes the "e" below 14 pixels, and Bold closes the "a" at 8 pixels.
  The page now automatically uses the next lighter weight at those sizes.
- The drawing tool's Text has the same font ("Noto Sans (sharp on e-ink)").
- Letters the font doesn't have (emoji, Chinese) still appear, drawn the old
  way.

**Correction to part 3:** the Be Vietnam Pro font I added there is gone; it
was never pushed.

**Checked:** the same sample pages as before, drawn in a real browser: text
is clean at all sizes, Vietnamese marks are clear, every QR code still reads
back correctly, no script errors, the password self-test passes.

## Session 2, part 6 - 2026-12-06: a thin (non-bold) text choice

**What you asked:** a non-bold option for the elder pages, like the small
font on the tag's status screen, and you pointed at the CrossInk project.

**What I found:** CrossInk's small menu font is Inter Regular, made for a
much sharper screen (about twice our pixels per inch) and without the
grid-snapping step ("hinting"). Copied as-is it looks blurred and bold on our
tag. Drawing the same Vietnamese text in several regular (non-bold) fonts,
Noto Sans Regular, the lighter sister of the font we already use, came out
cleanest. Inter lost an accent ("Bình" became "Binh") at the smallest size.

**What changed:**
- The thickness menu has a fourth choice, **Thin (Regular)**. It works on the
  elder/child contact pages and the info page.
- A new font file, `docs/fonts/noto-sans-regular.kcbf`, made by the same script
  (`tools/make_webfont.py`).
- A new check in `tools/findmy/test_webfont.py`: letters must not break into
  pieces. It caught that Regular breaks "w", "M" and "W" at the smallest size
  (8 px), so at that one size the page uses the next weight up, as it already
  does the other way for the heavy weights.

**Checked:** in a browser, all sample pages in Thin look clean, the white
header text is readable, and the QR codes still read correctly. Not yet seen
on the real tag.

**Then you asked for a Google Maps QR next to the address.**
- The address page now has a QR code on the right that opens Google Maps
  searching for the address. A tick box in the form turns it off.
- There is also a box for your own Google Maps share link (in Google Maps:
  Share → Copy link). That link is shorter, so the QR dots are bigger and
  easier to scan, and it points at the exact spot rather than a search.
- A long address makes a dense QR code with small dots; the page then shows
  a warning so you remember to test it with a phone.

**A bug found on the way:** the QR library turned each letter into one byte,
which garbled Vietnamese letters inside a QR code (for example a plain-text
QR on the info page). It now uses UTF-8, the normal way to store such
letters. Checked: a QR with "Mật khẩu Wi-Fi: hoa hồng" and the map link with a
Vietnamese address both read back exactly.

---

## Session 2, part 7 - 2026-12-06: battery use while idle (your recording)

**What you sent:** a 24.5-second current recording of the tag sitting idle.

**What it shows:**
- On average the tag used **15.5 µA**. A coin cell (CR2032, about 220 mAh)
  would last about **1.6 years** at that rate, before counting screen changes.
- Most of the time the chip is asleep at about **7 µA**. That is the floor.
- Every **0.69 s** the radio wakes for a few milliseconds to send a Bluetooth
  packet. These short bursts add about 8 µA on average.

**Something to check:** 0.69 s is the rhythm of the *connectable* signal
(the one a phone uses to connect, as in drawing mode and the first minute
after power-up). In normal life the tag should only send the Find My signal
every **2 s**, which costs less. So the recording was probably taken in the
first minute after power-up or in drawing mode. If the tag was not in either
of those states, it is a bug and I need to look at it.

**Why the true figure may be higher:** the meter's range stops at about 1 mA
and it takes a reading only every few milliseconds, while a radio burst peaks
at several mA for a few ms. So the bursts were cut short in the recording,
and they may really cost 2-3 times more.

**Estimates for normal use** (Find My every 2 s): about **9-12 µA**, or **2 to
nearly 3 years** on a CR2032. An hourly slideshow adds about 3 µA (an
estimate); a daily status redraw is negligible. The 7 µA sleep floor is then
the biggest part, and it is higher than the chip alone should need, so there
may be something to save there (to be investigated).

**New tool:** `tools/power_analyze.py` prints this summary for any recording
from the meter. Numbers and reasoning: `notes/TECHNICAL-NOTES.md`, "Measured
idle current".

---

## Session 2, part 8 - 2026-12-06: battery use in elder mode (second recording)

**What you sent:** a 4-minute recording in elder mode, in normal Find My
beacon mode. The meter overloads when the screen refreshes, but there was no
refresh in this file.

**What it shows:**
- The radio now wakes every **2.0 s**: this is the normal Find My signal, as it
  should be. So the 0.69 s rhythm of the first recording was the connectable
  mode, not a bug.
- Asleep: about **7.5 µA**. Radio bursts add about **2.8 µA** on average.
- In total about **10.3 µA**, so a CR2032 should last about **2.4 years**
  before counting screen changes (about 1.9 years if the radio bursts cost
  twice what the meter could show).
- The sleep current is now about three quarters of everything, so that is
  where savings would come from.

**Something about the meter:** this file has holes. For most of the
recording the meter only kept about a quarter of each second (0.23 s on,
0.77 s off). For the first 2.5 minutes every radio burst happened in a hole,
so they don't appear at all. I changed `tools/power_analyze.py` to notice
holes and compute the average from the sleep level and the bursts it did
catch.

**Screen refreshes** are still not measured, because they overload this meter
range. My estimate is that a refresh costs about as much as 20 minutes of
sleeping. In elder mode each button press causes two (the press, then the
return to page 1 after 2 minutes), so 10 presses a day would add roughly
2 µA.

**A quick check for the meter:** the sleep current again jumps between two
levels (5.8 and 8.7 µA). Measuring a plain resistor (for example 470 kΩ on a
3 V supply, about 6.4 µA) on the same range would show whether that jumping
comes from the meter or from the tag.

---

## Session 2, part 9 - 2026-12-06: home page, safer contact pages, sleep current

**What you asked:** fix the website as suggested, add a way to choose the home
page (firmware and website), then look at the sleep current.

**Website:**
- Slots 11-16 are now kept for the elder/child contact pages. The info page
  can only be saved to slots 1-10, so saving the contact pages again never
  overwrites or deletes an info page. Info pages marked "Contact page" stay
  in elder mode.
- New **Make home page** button under the page grid. Select a page, press it,
  and that page becomes the home page of its mode (a contact page → elder
  mode, any other page → normal mode). The home page has a ⌂ mark. Press it
  again ("Clear home page") to go back to the old order.
- Saving the contact pages makes contact page 1 the elder home page
  automatically.

**Firmware 2.1** (installed on the tag):
- Each mode remembers a home page. The tag shows it first after a restart
  or a mode change, the button goes round starting from it, and in elder
  mode the 2-minute return goes back to it.
- The slideshow no longer runs in elder mode, so the "please call" page stays
  on the screen. The button still shows the other pages.
- Settings saved by the old firmware still work (they simply have no home).
- Tested on the tag: setting a home page, the order of pages, refusing bad
  values, keeping the setting after a restart, and both modes. Then it was
  written to the tag's memory (after a full backup) and started from there.
  The tag is back to how it was: elder mode on, your pages untouched, no home
  page chosen yet.

**Sleep current:** I read the state of every pin of the sleeping tag with the
probe, looking for an input left "floating" (not held high or low), which is
a common cause of extra sleep current and of a current that jumps between
two levels.
- Only one pin is a plain input, and the board itself holds it high, so it
  is not floating. Every other pin is held properly.
- The memory chip and the screen are switched to their lowest-power states
  after each use, and the chip does not wake up between radio signals.
- The power-saving options of the chip's software kit are already on.
- So I found nothing in the firmware to fix: the ~5.8 µA is what the chip,
  its memory and the board need. The extra ~2.9 µA that comes and goes is
  still unexplained. Two tests would narrow it down: measure a plain resistor
  with the same meter range, and measure the tag with the probe cable
  unplugged.
- One choice I did not make for you: sending the Find My signal every 3-4 s
  instead of 2 s would save about 1-1.4 µA (10-14 %), at the cost of the tag
  being heard a little less often by passing iPhones.

---

## Session 3 - 2026-12-08: firmware update over Bluetooth (OTA)

You asked for an OTA ("over the air") function: put new firmware on the tag
by Bluetooth, without opening it and attaching the debug probe.

### What was already there
- The tag's firmware **already contains the receiving half**: Renesas'
  SUOTA service, inherited from ESL-213. It has been in every build so far
  (2.0 and 2.1 included) but was **never used**: there was no program that
  could *send* an update. Since session 2 it also refuses to start unless
  you are logged in with the owner password.
- How it works: the tag has two firmware slots (see the flash map below). An
  update is always written into the slot that is *not* running, and only
  marked "good" after the last byte has arrived and its checksum matches.
  The start-up program then picks the newer good slot. If the transfer stops
  half-way (out of range, flat battery, page closed), the half-written slot
  is never marked good, and the tag keeps starting the old firmware.
- On this tag, the first update goes into slot 1 (where the old HMCLOCK
  backup firmware is), and the firmware now in slot 2 (2.1) becomes the
  fallback. The next update goes back into slot 2, and so on.

### Plan for this session
1. A build step that makes the update file (`.img`).
2. A sender on the PC (`tools/keychain_ble.py ... "ota <file>"`).
3. A sender on the website ("Firmware update" under Settings).
4. Firmware 2.2: small safety changes to the receiving side.
5. Tests on the PC with a pretend tag that follows the Renesas code, then a
   real update on the tag (needs you: button hold, or the probe).

### What was built
- **Update file:** `make -C firmware/gcc ota` makes
  `firmware/gcc/build/keychain-2.2.img` (57,776 bytes). It is the firmware
  with a 64-byte label in front (size, checksum, and which screen driver it
  is for, "U1-O").
- **From the PC:** `tools/keychain_ble.py ... "ota keychain-2.2.img"`. It
  checks the file, checks the tag uses the same screen driver, sends the
  file with a progress line, restarts the tag, then reconnects in the tag's
  first minute after the restart and tells you which version it now runs.
- **From the phone page:** Settings → *Firmware update* → *Choose update
  file* → *Update the tag*. It shows the file's version, asks before
  sending, keeps the phone screen on while sending, and says clearly if the
  connection was lost ("nothing was changed").
- **Firmware 2.2** (the tag side):
  - It refuses a file made for a different screen driver. Before, only the
    sender checked that. A wrong driver could leave the screen blank.
  - After a good update it no longer starts a screen refresh that the restart
    would cut off half-way.
  - It restarts by itself 5 s after a good update, even if the phone page was
    closed before sending the "restart" command.

### How it was checked (no tag needed)
- A **pretend tag** on the PC copies the Renesas receiving code step by step,
  including how its flash chip erases and writes, plus a copy of the tag's
  start-up program that picks a slot. **16 tests pass**. They cover: slow and
  fast Bluetooth links; updates going to slot 1, then 2, then 1…; sending the
  same file twice (refused); a wrong screen driver (refused before anything is
  erased); the link dropped at four different moments (old firmware still
  starts, and a retry works); one damaged byte (refused, the new slot is
  never switched on); wrong flash pins (fails safely).
- The **website's sender and the PC's sender send exactly the same bytes in
  the same order** (checked byte by byte).
- **Planted-bug check:** 11 deliberate mistakes put into the two senders were
  all caught by the tests. The first run missed one (the website not checking
  the file's checksum), so a test for that was added.
- The **phone page was run in a real browser engine** (Firefox, without a
  screen) against a pretend Bluetooth tag: a good update, a wrong-driver file,
  a lost connection, and a damaged file all showed the right message.
- The new firmware 2.2 **builds** (57,712 bytes; a slot holds 73,664), and all
  older tests still pass.

### What this means
- After **one** update to 2.2 (done over the air too, no probe needed), every
  later firmware change can go over Bluetooth from your phone or PC.
- The **very first** update is received by the firmware already on the tag
  (2.1). Its receiving part has never been used on a real tag before, so the
  first real try is the real test. If it fails half-way, the tag simply keeps
  running 2.1.
- One thing is lost with the first try, even a failed one: the old **HMCLOCK
  backup firmware in slot 1** is erased to make room. From then on, the
  fallback is our own previous version, which is more useful anyway.
- Like the drawing functions, an update needs the **owner password** when one
  is set.

### The real update (2026-12-08, 16:52)
You put the tag in drawing mode and the PC sent firmware 2.2 over
Bluetooth: **57,777 bytes in 9.8 seconds** (244 bytes per packet). The tag
checked it, marked it good and restarted. The PC found it again after the
restart and read **firmware 2.2**. No probe was used. Your pages, elder
mode and settings were untouched (the tag was in elder mode with no
password at the time).

So the tag now runs 2.2 from slot 1, with 2.1 kept in slot 2 as the
fallback, and HMCLOCK is gone. From now on, firmware updates can go over
Bluetooth.

### The website's update button, on the real tag (17:33)
At your request Chromium was installed on this PC (`apt install chromium`).
It can use Web Bluetooth here, even without a screen ("headless"). A small
script drove the **live GitHub Pages site**: it pressed Connect, picked
Tag-… in Chrome's device list, chose `keychain-2.2.img` and pressed *Update
the tag*, the same way a person would. The script is kept as
`tools/web_ota_test.py`, so this test can be repeated after future changes.
- The page showed the file correctly and asked "the tag already runs this
  version number"; the script answered OK.
- It sent the firmware in **10 s** and said "the tag accepted it. It is
  restarting".
- Read from the PC right after: the tag had restarted (its counters were
  back near zero), runs **2.2**, and shows its elder home page; all 6 pages
  and the elder setting were still there.

This second update went into **slot 2**, through 2.2's own receiving side
with its new screen-driver check, so both slots now hold 2.2 and both
untried parts have now been used once. Not tried: the page on an actual
phone (same page, same Bluetooth protocol, only the browser differs).

## Fixes and mistakes during parts 13-17 (all corrected)

1. **Edit did not apply:** my first scripted change to the start-up code
   (`user_periph_setup.c`) did not match the file's actual text, so nothing
   was changed. I re-read the file and redid it. Same for one change in
   the firmware-update start code.
2. **Build error, flash chip-select name:** the start-up code used a name
   (`FLASH_CS_PORT`) that only exists in another file. Fixed by naming the
   pin directly (P0_3) with a comment.
3. **Build error, missing declaration:** `user_advertise_operation` was used
   before it was declared. Added the declaration to the header file.
4. **Simplified the end of drawing mode:** the first version queued a
   "show page" and then cancelled it again when there was no page. Rewritten
   to choose once.
5. **PC tool could not find the tag by name:** fixed to match the advertised
   name or the address. And because connecting ends the 60 s connectable
   window, the tool now does several steps over one connection.
6. **Tag stopped being connectable during tests:** after 60 s it becomes a
   beacon. For bench tests I built a variant with a 10-minute window
   (`FINDMY_SETUP_SECS=600`); the installed firmware keeps 60 s.
7. **My own read command was wrong once:** an address calculation in my debug
   command printed a decimal number after "0x", so nothing was read. Redone
   correctly; the tag was not affected.
8. **Fake button press missed in sleep mode:** while the chip sleeps its pin
   settings are switched off, so a single write did nothing. Repeating the
   write for 2.5 s worked. A real button does not have this problem.
9. **PC Bluetooth lost the tag** in a 10 s scan right after forgetting it;
   a 20 s scan finds it.
10. **Vietnamese test picture:** a line was too wide; smaller font.
11. **Stopping the local web server also stopped my own command** (the
    stop command matched its own text), so a log update did not run. Re-ran
    it.
12. **Phone page over plain http failed on every phone:** browsers only
    allow Bluetooth on https pages. The page now explains this; the page is
    hosted on GitHub Pages instead.
13. **Logger printed a false "nothing heard"** at the very end. Fixed.
14. **My scratch folder was cleared** between steps, so two downloaded files
    from the OpenHaystack source landed in the project folder. I moved them
    out (they were never committed), and moved the debug-probe helper
    script into the project (`tools/openocd/ocd.sh`) so it cannot be lost.
15. **Not a bug:** when the tag is restarted through the debug probe,
    OpenOCD prints "Failed to write memory at 0x50000014". The restart cuts
    off that write, as intended.

---

## Where things stand (handover for the next session) - updated 2026-12-08

**Project on GitHub:** https://github.com/anhtu0310/epaper_openhaystack
(public, branch `main`). Phone page: https://anhtu0310.github.io/epaper_openhaystack/
once GitHub Pages is switched on (Settings → Pages → branch `main`, folder
`/docs`); not yet confirmed. The tag's QR code points there.

**The tag (Type 4, A41 104x212 screen), what is in its flash:**

| Address | What |
|---|---|
| 0x02000 | firmware slot 1: HMCLOCK v5 (fallback) |
| 0x14000 | firmware slot 2: our firmware **v2 "kc 2.0"** (57,272 bytes, checksum 0x6f4d6c1f), installed 2026-12-06 |
| 0x38000 / 0x39000 | product header / board record `a41-b` (written by us) |
| 0x41000 | Find My public key, `keychain1` (1 key) |
| 0x42000-0x51FFF | 16 picture slots: slots 1-3 hold your pages; the test pages were deleted |
| 0x52000 | settings (v2): no password, slideshow off, elder mode off |

Backups: `backups/tag1-type4-as-received.bin` (original),
`tag1-type4-with-record.bin` (the one `sflash.py write --backup` expects),
`bank2-v1-2026-12-05.bin` (the previous slot-2 firmware, for going back),
`tag1-2026-12-06-v2.bin` (full copy after installing v2, before deleting the test pages).

**Working and tested on the tag (v1):** Find My beacon (Mac app shows the
green dot), sleep, button, 16 picture pages, drawing mode, phone page, PC tools.

**v2, tested on the tag over Bluetooth from the PC:** status screen, password,
slideshow setting, elder mode, the new tag information. Not yet tried: the
drawing-mode QR screen (needs a button hold), the website from a phone.

**Waiting on you:**
1. Hold the button: check the drawing-mode QR screen; set your password from
   the website (once GitHub Pages is on).
2. Find My location: iPhone settings, and what the Mac app shows on reload
   (Mail plug-in dot, errors). See part 17.
3. Switch on GitHub Pages, then try the page on a phone (iPhone: Bluefy).
4. Docker on this PC (`sudo apt install docker.io`) if we set up
   macless-haystack.
5. Current measurement, when your meter is set up.

**Next work, in order:**
1. Finish v2 checks with the real button and a phone (QR screen, 5 s elder
   hold, return to page 1 after 2 min, website).
2. Kept for later at your request: grey levels, battery display, phone-page
   upgrades (delete/reorder pages, read pages back, choose the boot page).
3. macless-haystack, if the Mac app cannot download reports.
4. Battery: measure, then tune `FINDMY_ADV_MS`.
5. Rotating keys.

**Session 3 (2026-12-08): firmware update over Bluetooth** built and tested on
the PC (see "Session 3" above) and **used on the tag**: firmware 2.2 was
installed over Bluetooth in 9.8 s. Slot 1 = 2.2 (running), slot 2 = 2.1
(fallback); HMCLOCK is gone. A second update from the live website (driven in
headless Chromium on this PC) put 2.2 into slot 2 as well, in 10 s.

**How to resume:** commands in `notes/TECHNICAL-NOTES.md` sections 17, 18 and 19.

---

## Timeline

| Date | What happened |
|---|---|
| 2026-12-05 | Cloned DA14585-ESL-213 (commit `6bd35b9`) into `vendor/`. Read its code and checked feasibility: possible, with three fixes needed (sleep, shared advertising, key-based address). No SDK or J-Link software on this computer yet. Nothing built or flashed. |
| 2026-12-05 | DAPLink checked: usable via OpenOCD for RAM load and debug. Flash backup and writing need our own RAM helper. The probe (CMSIS-DAP_LU, FW 1.0) answers, but is wired to a GD32 Cortex-M3 board (DPIDR 0x1ba01477), not the tag. Added `tools/openocd/da14585.cfg`. |
| 2026-12-05 | Built `tools/sflash` (RAM stub + PC tool). Register addresses checked against the DA14585 datasheet rev 3.4. Simulator tests pass (4,241 C checks, 18 Python tests), and 3 planted bugs were all caught. On the real probe it correctly refused the GD32. Not yet run on the tag. |
| 2026-12-05 | **Correction:** the tag is Type 4 (variant B, A41 104x212), not Type 1. The board record is blank (probably erased by an earlier reflash), so ESL-213 firmware would assume 122x250. Backup renamed to `tag1-type4-as-received.bin`; sflash wording fixed. |
| 2026-12-05 | Decisions: write `a41-b` record, fixed key first, button on P0_4. Record written and verified (only 0x39000 changed). GCC build run from RAM: advertises as `Tag-6861E4`, CPU idles normally in our `main`. |
| 2026-12-05 | Screen did not change: the default 7-step waveform does nothing on this panel's 10-step controller (BUSY ~0.2 s). Rebuilt with the panel's OTP waveform: BUSY ~3.65 s, a real refresh. OTP is now the default. You confirmed the clock appears. |
| 2026-12-05 | You: no clock/calendar wanted. Find My step 1 done from RAM: key generator + firmware module (5 host tests pass); new backup `tag1-type4-with-record.bin`; public key at 0x041000; tag connectable 60 s at <key-0 address>, then sends Find My packets whose bytes match the prediction. |
| 2026-12-05 | No Mac/iPhone needed (Docker + Apple ID with SMS 2FA). Clock/calendar off (`EPD_CLOCK 0`), static placeholder face. Firmware written to slot 2 (id 2) with HMCLOCK kept in slot 1 as fallback; boot from flash proven (RAM marker replaced), Find My works from flash. |
| 2026-12-05 | First contact with the tag: DA14585 rev A, Type 1 (variant B, 122x250). It connects at 400 kHz, not 1 MHz. Stub worked first time (flash `A14013`, 512 KiB). Backup `backups/tag1-type1-as-received.bin` made (165 s, triple-checked) and verified. Found HMCLOCK-EN v5 in bank 1, not factory firmware. 0x40000 and up is empty. |
| 2026-12-05 | Checked SDK 6.0.24.1464 instead of 6.0.22: OK with checks. Its changes are security features only. The linker/startup patch must be re-checked by hand, the project regenerated, and SUOTA anti-rollback checked. |
| 2026-12-05 | SDK 6.0.24.1464 unpacked to `sdk/`. The startup bug is fixed upstream, so don't apply the ESL-213 patch. Generator anchors are OK. Anti-rollback is off for ESL-213 (callback not set). Image header unchanged. Next: choose the build route (e2 studio LLVM or plain GCC). |
| 2026-12-05 | Plain GCC build working (`firmware/gcc`, 48 KB image). Fixed the SDK's GCC startup-table bug (proven on the ELF). ROM calls verified. You defined the product: tracker + static pages, button (hold = drawing mode, press = next page), Vietnamese. Not yet run on the tag. |
| 2026-12-05 | Sleep on (extended sleep; kept awake only during redraws and firmware updates; screen and flash powered down when idle). Button on P0_4: short = next picture, hold 1.5 s = drawing mode (3 min connectable). 16 picture slots in flash from 0x42000. Phone page `web/index.html` written (draw, Vietnamese text, photos). All tested on the tag with a fake press via the probe; installed in slot 2 and booted from flash. Not yet measured: current. Not yet tried: real button, phone. |
| 2026-12-05 | You: the real button works. Phone page served from this PC for a local try (`http://192.168.1.17:8000`, only the `web/` folder); GitHub Pages hosting comes after. Current meter: you will set it up later. |
| 2026-12-05 | Local page try failed on every phone: browsers only allow Web Bluetooth on https pages (or localhost), and the page came over plain http from the PC. The page now says this clearly. Prepared `publish/`, a separate git folder holding only the page and a README, for GitHub Pages. Local server stopped. |
| 2026-12-05 | You: the phone page works when opened locally, connected to the tag. You asked about grayscale: possible (4 levels) with our own waveform, but experimental; see the answer below. GitHub push waits for your repository name. |
| 2026-12-05 | Project prepared for GitHub: private/licensed files excluded, tag address and key bytes replaced by placeholders in the notes, page moved to `docs/index.html`, GPL-3.0 licence, README, first commit made locally. Waiting for the repository name. |
| 2026-12-05 | Pushed to https://github.com/anhtu0310/epaper_openhaystack (public, branch `main`). Phone page will be at https://anhtu0310.github.io/epaper_openhaystack/ once Pages is switched on (Settings → Pages → main, /docs). |
| 2026-12-05 | Copied `keychain1_devices.json` (private key file, 248 bytes, checked identical) to your USB stick for importing on the Big Sur Mac; the stick's other files were left alone, and it was unmounted. Delete it from the stick after importing. |
| 2026-12-05 | Q: can a friend's iPhone test it? Yes: any iPhone with Bluetooth, internet, location and the Find My network on (the default) reports the tag when nearby, including your own. The tag must be in Find My mode (not the first 60 s after power-up, not drawing mode). Reports appear in the Mac app, not on the friend's phone. |
| 2026-12-05 | **First check on a real Apple device:** the key file imported into OpenHaystack on your Big Sur Mac, and the keychain shows a **green dot**. In the app's code, green means the Mac's own Bluetooth heard a Find My packet that matches this key in the last 2 minutes. So the key, the packet format and the import are all right. It does not yet prove location reports arrive from Apple (that shows as a location on the map). |
| 2026-12-05 | Q: can locations be viewed on a phone? Yes, with macless-haystack (v2.7.2, March 2026): a small server on this PC does the Apple login and download; the phone only shows the map: the Android app (APK), or the web page on iPhone (needs an https server address). Away from home the phone reaches this PC through Tailscale. Not set up yet; needs Docker. |
| 2026-12-05 | New `tools/beacon_log.py`: logs every packet the PC hears from the tag (time, Find My or connectable, signal strength, gap) to `logs/*.csv` (git-ignored), with a summary every minute. Uses only the public key file. First 30 s run: 9 Find My packets, all matching the key, gaps of exactly 2.00 s (longer gaps = packets the PC missed), signal -40 to -49 dBm next to the PC. |
| 2026-12-05 | No location after 1 h with an iPhone 7 next to the tag. Checked: the iOS 18.2 change (iPhones only accept "random static" addresses) does not affect us; our address is random static, and an iPhone 7 runs at most iOS 15. The tag side is proven (green dot). Remaining suspects: the iPhone's Find My settings, or the 2023 Mac app no longer downloading reports from Apple. Next test: macless-haystack on this PC with the same key file. |
| 2026-12-05 | You are also testing an ESP32 OpenHaystack node. Its advertisement key (public part only) is saved as `keys/esp32/esp32.advkey` (not on GitHub); the private key you pasted was not stored. `beacon_log.py` now watches several devices and has a "device" column. 30 s test: both heard, all packets match their keys (keychain every 2.00 s; ESP32 heard 4 times, shortest gap 4 s, so it either sends less often or the PC missed some). |
| 2026-12-05 | Wrote part 17 (Mac app, USB copy, questions, logger, ESP32, no location yet), the list of fixes and mistakes for parts 13-17, and a "where things stand" handover section. Added `tools/openocd/ocd.sh` (debug-probe helper with retries). |
| 2026-12-06 | Session 2 start. You chose: owner password (challenge/answer), locked elder mode, slideshow menu off…7 days, status screen when empty and in the button cycle. Grey levels, battery display and page upgrades kept for later. |
| 2026-12-06 | Firmware v2 written: status screen, drawing-mode QR code, password check, settings sector at 0x52000, slideshow, elder mode, 64-byte status report with battery and signal. PC tests: 21 keychain tests + 5 password tests pass; 3 planted bugs caught; screens previewed; QR decodes to the website. |
| 2026-12-06 | Website rewritten: login, Tag info panel, Settings, elder/child contact pages with call-me QR codes. Checked in headless Firefox; fixed the hidden-row bug, a class-name clash and thin text on contact pages. |
| 2026-12-06 | Probe on USB but not answering (CMD_INFO failed). v2 not yet on the tag. Old firmware saved as backups/bank2-v1-2026-12-05.bin. |
| 2026-12-06 | Probe replugged. v2 run from RAM, then installed in slot 2 and verified. Password, settings, elder mode and refusal without the password tested on the tag over Bluetooth, then reset. |
| 2026-12-06 | Found: the link dropped while drawing the status screen (~0.5 s busy vs Linux's 0.42 s limit; stack measured and ruled out). Fixed by asking for a 4 s timeout after connecting; reinstalled; tested. Full backup made; test pages (slots 4 and 8) deleted. |
| 2026-12-06 | All session-2 work committed (`2216941`) and pushed to GitHub `main`, so GitHub Pages can serve `docs/` (Settings → Pages → branch `main`, folder `/docs`). |
| 2026-12-06 | Phone page: crisper text (4x drawing, Be Vietnam Pro font), header menu or own header, QR per contact (call / WhatsApp / Zalo / SMS / own link), new general "Info page" maker. Tested in a browser; QR codes read back correctly. |
| 2026-12-06 | Small text sticking together: causes measured (bold weight, 35 % cut, off-grid letters). Checked T-Anh17/eink_da14585_104x212: no usable Vietnamese font (29 letters, most marks missing, no licence). Next: free pixel fonts with full Vietnamese. |
| 2026-12-06 | Phone page text redone with pixel fonts (Noto Sans made the CrossPoint way: FreeType, hinting, 38 % cut), three weights, automatic lighter weight at small sizes; new font test. Tested in a browser. |
| 2026-12-06 | Website changes committed (`13e8dc0`) and pushed; GitHub Pages serves the new page and fonts. Firmware unchanged since the 4 s link-timeout fix, so no new flash was needed. |
| 2026-12-06 | You reported that drawing mode no longer starts after turning on elder mode. In elder mode the hold is 5 s on purpose (1.5 s normally), and the code path shows nothing else that blocks it. The probe could not reach the tag to check its button counter, so this is still open. |
| 2026-12-06 | Thin (Regular) text choice added to the phone page, after comparing CrossInk's Inter, Noto Regular and Lexend Deca; new test for broken letters. Tested in a browser, not yet pushed. |
| 2026-12-06 | Google Maps QR on the address page (or your own share link); fixed Vietnamese letters inside QR codes (UTF-8). Tested in a browser, not yet pushed. |
| 2026-12-06 | Thin text, map QR and UTF-8 QR fix pushed (`99581e3`). Your idle power recording analysed: 15.5 µA average, 7 µA sleep, bursts every 0.69 s (connectable mode, not the 2 s Find My beacon); ~2-3 years expected in normal idle. New `tools/power_analyze.py`. |
| 2026-12-06 | Questions about elder mode. The slideshow also runs in elder mode, through the contact pages. An info page shows in elder mode only if saved as a "Contact page". Found two problems: saving the contact pages again deletes such info pages, and an info page in a lower slot becomes the elder home page instead of "I am lost". Not fixed yet. |
| 2026-12-06 | Second power recording (elder mode, Find My beacon every 2 s): sleep 7.5 µA + bursts 2.8 µA = ~10.3 µA, about 2.4 years on a CR2032 without refreshes. The meter export had gaps; `tools/power_analyze.py` now handles them. Refresh energy still unmeasured (meter overloads). |
| 2026-12-06 | Firmware 2.1 (home page per mode, no slideshow in elder mode) tested and installed after a full backup; website: home-page button, slots 11-16 kept for contact pages, info pages no longer deleted. Sleep current checked pin by pin: nothing to fix in firmware. |
| 2026-12-06 | Firmware 2.1, website home button and contact-slot rules, power notes and `tools/power_analyze.py` pushed (`f8dfde6`). You said the current consumption is not a big concern for now: sleep-current work saved for later (open items in the technical notes, "Sleep current: what was checked"). |
| 2026-12-08 | Session 3: you asked for firmware update over Bluetooth (OTA). Found the receiving part already in the tag's firmware (Renesas SUOTA) but never used. Built the senders (PC tool step `ota`, phone page "Firmware update"), the update file (`make ota`), and firmware 2.2 (refuses files for another screen driver, restarts by itself after an update). 16 new tests with a pretend tag pass; 11 planted bugs caught; phone page checked in headless Firefox. Not yet tried on the real tag; nothing committed. |
| 2026-12-08 | **First real update over Bluetooth:** with the tag in drawing mode, the PC sent firmware 2.2 (57,777 bytes) in 9.8 s; the tag accepted it, restarted, and reported 2.2. Slot 1 now holds 2.2, slot 2 keeps 2.1 as the fallback. Work committed. |
| 2026-12-08 | Pushed (`980f8ef`); GitHub Pages served the new page about 35 s later (live `index.html` and `ota.js` checked identical to the commit). This PC has no browser with Web Bluetooth, so the phone-page update test needs your phone; the update file `keychain-2.2.img` was sent to you for it. |
| 2026-12-08 | Chromium installed (by you). Headless Chromium on this PC drove the live website's "Update the tag" against the real tag: 2.2 sent in 10 s, accepted, tag restarted and reports 2.2 with pages and elder mode intact. This was the second update, into slot 2, through 2.2's own receiver. |
| 2026-12-08 | The browser test script was added as `tools/web_ota_test.py` and everything was pushed to GitHub. |

---

## Glossary

- **Bootloader / firmware slot (bank):** the chip's small built-in start-up program copies the firmware from one of two "slots" in the flash into working memory and starts it. Two slots let an update or a bad image fall back to the other.

- **Advertisement key / private key:** the two halves of a Find My key pair. The tag broadcasts the public "advertisement key"; nearby iPhones use it to encrypt their location report. Only the private key (kept on your PC) can read those reports.
- **Beacon / advertising:** short Bluetooth broadcasts a device sends so others can notice it, without connecting.
- **Connectable vs non-connectable:** connectable advertising invites a phone to connect (needed to upload pictures). Find My packets are non-connectable.

- **Waveform / LUT:** the timed sequence of voltages that moves the ink particles in an e-ink screen. "OTP" means the one stored inside the screen at the factory.

- **DA14585**: the Bluetooth chip in the tag, made by Dialog (now Renesas).
- **SDK**: the vendor's software kit (libraries, Bluetooth stack) that the
  firmware is built on.
- **OpenHaystack**: an open-source project that makes any Bluetooth device
  send the same "lost item" signal as an AirTag, so passing iPhones report its
  location.
- **macless-haystack**: a newer OpenHaystack variant that does not need a Mac.
  It runs in Docker and uses an Apple ID to fetch locations.
- **Advertising**: short radio packets a Bluetooth device broadcasts so others
  can see it. "Connectable" ones invite a connection. "Non-connectable" ones
  only announce.
- **Key / public key**: the 28-byte number that identifies your tag on Find My.
  Only you hold the matching private key, so only you can read its locations.
- **Key rotation**: switching to a different key every so often, so the tag
  cannot be followed by a stranger.
- **Random static address**: a Bluetooth address the device picks for itself,
  rather than a factory one. Find My hides part of the key in it.
- **Extended sleep**: the chip's low-power mode between radio events. It uses
  microamps instead of milliamps.
- **J-Link / SWD**: the programmer and the 4-wire connection used to write
  firmware into the tag.
- **DAPLink / CMSIS-DAP**: a cheaper, open standard debug probe. It speaks
  the same SWD protocol as a J-Link.
- **OpenOCD**: free software that drives a debug probe from the command line.
- **Mailbox**: a small agreed area of the tag's RAM where the PC leaves a
  command and the stub leaves the answer.
- **Simulator**: software that pretends to be the chip and flash, so code can
  be tested without hardware.
- **Planted bug (mutation) test**: deliberately breaking the code to prove the
  tests notice.
- **CRC / checksum**: a short number computed from data. If any bit changes,
  the number changes.
- **Stub / RAM helper**: a tiny program loaded into the chip's RAM only to do
  one job, here reading or writing the external flash chip.
- **SUOTA**: "software update over the air", Dialog's way of updating the
  firmware by Bluetooth.
- **Flash dump**: a full copy of the tag's memory chip, used as a backup.
- **µA / mA**: microamps and milliamps, units of current. A coin cell holds
  about 220 mAh.
- **Wake-up controller**: a tiny circuit that stays on while the chip sleeps
  and wakes it when a chosen pin changes, here the button pin.
- **Pull-up / pull-down resistor**: a weak built-in resistor that holds a pin
  high (or low) when nothing else drives it. The button pulls the "pulled-up"
  pin to ground, which reads as "pressed".
- **Debounce**: ignoring the few milliseconds of rapid on/off "bounce" a
  mechanical button makes when pressed.
- **Web Bluetooth**: a browser feature that lets a web page talk to Bluetooth
  devices. Chrome (Android, Windows, Mac, Linux) has it. iPhone browsers do
  not, except special apps such as Bluefy.
- **HTTPS**: the secure form of a web address. Browsers only allow Web
  Bluetooth on pages served over HTTPS (or from the same computer,
  "localhost").
- **Dithering**: turning grey shades into patterns of black and white dots, so
  photos look reasonable on a black-and-white screen.
- **Secure context**: a page the browser trusts enough to allow powerful
  features such as Bluetooth: one served over https, or from localhost.
- **GitHub Pages**: GitHub's free website hosting. A repository's files are
  served at https://<username>.github.io/<repository>/.
- **Git repository / commit / push**: git keeps a project's history. A commit
  is one saved snapshot; pushing copies the snapshots to GitHub.
- **Submodule**: a pointer inside one git project to another project at an
  exact version, instead of a copy of its files.
- **RSSI**: "received signal strength", in dBm. Closer to 0 is stronger:
  about -40 is right next to the receiver, -90 is the edge of range.

- **QR code**: the square barcode a phone camera reads. The tag's one holds the
  website address; the contact pages' ones hold "call this number" links.
- **Hash (SHA-256)**: a fingerprint of some data. The same input always gives
  the same 32 bytes, and you cannot work backwards from them.
- **HMAC**: a hash mixed with a secret key. Only someone who knows the key can
  produce the right value.
- **Challenge / answer (nonce)**: the tag shows a fresh random number (the
  "nonce", used once); the phone answers with an HMAC of it made with the
  password key. A listener learns nothing reusable, because the next
  connection gets a different number.
- **PBKDF2**: a deliberately slow way to turn a password into a key, so
  guessing passwords takes much longer.
- **Status screen**: the tag's own information page (battery, settings).
- **Elder mode**: the tag shows only "I am lost, please call…" pages.
- **Slideshow**: the tag changes picture by itself after a set time.
- **Supervision timeout**: how long a Bluetooth device waits for the other side
  before it declares the connection lost.
- **Stack**: a small scratch area of the chip's memory used while functions
  run. If it overflows, other data gets damaged.
- **Font licence (SIL OFL)**: a free licence that lets anyone use and share a
  font, including on a website, as long as the licence file goes with it.
- **Anti-aliasing**: the grey pixels a screen adds at letter edges to make
  them look smooth. An e-paper with only black and white cannot show them.
- **Pixel font (bitmap font)**: a font where each letter is drawn dot by dot
  for one exact size, so it looks sharp on a screen with big pixels, but it
  cannot be scaled smoothly.
- **Hinting**: instructions that nudge a letter's strokes onto whole pixels
  at small sizes, so they come out sharp instead of blurry.
- **FreeType**: the free text-drawing library used by Linux, Android and many
  devices; it turns font outlines into pixels.
- **Regular / SemiBold / Bold / ExtraBold:** weights of the same font, from thinnest to heaviest strokes.
- **UTF-8:** the usual way to store text as bytes; Vietnamese letters take 2-3 bytes each. A QR code stores bytes, so the page must use UTF-8 for letters outside plain English.
- **Google Maps share link:** a short link (maps.app.goo.gl/…) made by Share → Copy link in Google Maps; it opens one exact place.
- **Sleep current / floor:** what the tag draws while everything is asleep; it never stops, so it decides battery life when little else happens.
- **µC (microcoulomb):** an amount of charge; 1 µA flowing for 1 second is 1 µC.
- **Connectable vs beacon advertising (power):** the connectable signal is sent more often (every 0.69 s) and listens for a reply after each packet; the Find My beacon is sent every 2 s and only transmits, so it costs less.
- **Home page:** the page the tag shows first, and goes back to, in its current mode (normal or elder).
- **OTA (over the air):** updating a device's firmware by radio (here Bluetooth) instead of by cable or probe.
- **Update file (`.img`):** the firmware with a 64-byte label in front: its size, a checksum, and which screen driver it is built for.
- **Compatibility identity ("U1-O"):** a short code saying how a firmware drives the screen ("O" = with the screen's own built-in waveform). A tag only accepts an update with the same code, so a wrong file cannot leave its screen blank.
- **XOR checksum:** a simple check value: all bytes combined with "exclusive or". The sender adds one byte so that the total comes out as 0; any changed byte makes it non-zero.
- **Notification:** a short message the tag sends to the phone by itself, here "block received OK" after each piece of the update.
- **MTU:** the largest Bluetooth packet the two sides agreed on. Bigger packets make the update faster (244 bytes per write instead of 20).
- **Floating input:** a chip pin that nothing holds high or low; it can drift and waste current while the chip sleeps.
