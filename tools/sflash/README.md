# sflash: back up and write the tag's SPI flash with a DAPLink

OpenOCD can talk to the DA14585 through a CMSIS-DAP / DAPLink probe, but it
cannot program the separate SPI flash chip that holds the firmware. This tool
loads a 1.5 KB helper (`stub/stub.c`) into the tag's RAM and drives it through
a mailbox. The design and register sources are in
`notes/TECHNICAL-NOTES.md` section 7.

## Build and test (no hardware needed)

```sh
make          # build/stub.elf, needs arm-none-eabi-gcc
make test     # stub + host tool against a simulated GPIO/SPI flash
```

## Wiring

| DAPLink | Tag |
|---|---|
| SWDIO | SWDIO pad (DA14585 pin 25) |
| SWCLK | SWCLK pad (pin 26) |
| GND | GND |
| VTref / 3V3 | tag VCC. Power the tag from its battery **or** the probe, not both. |

## Use (run from the project root)

```sh
python3 tools/sflash/sflash.py check                 # who is on the probe? no halt
python3 tools/sflash/sflash.py info                  # flash id, banks, board record
python3 tools/sflash/sflash.py dump backups/tag1-stock.bin
python3 tools/sflash/sflash.py verify backups/tag1-stock.bin --addr 0
python3 tools/sflash/sflash.py write IMG --addr 0x4000 --backup backups/tag1-stock.bin
```

Each command except `check` stops the tag's own firmware. **Power-cycle the
tag** when you are done.

Add `--speed 500` if reads disagree or transfers fail CRC. The ESL-213 notes
saw a corrupted write at 4 MHz. The default here is 400 kHz: on the first tag, 1 MHz never connected. The tool retries a connection that fails (the tag may be asleep between radio events).

## Safety rails

- It refuses any chip that is not a DA14585 before halting it. It checks
  DPIDR, CPUID and the chip's own "585" ID registers.
- `dump` reads twice and also computes a CRC on the tag. All three must
  agree. It never overwrites an existing file.
- `write` requires `--backup`, a full dump of this tag. Its product header and
  board record must match the live flash.
- `0x38000`-`0x39FFF` (product header and board record) can't be changed
  without `--allow-protected`. Both the tool and the stub enforce this.
- Only sectors whose content changes are erased. The first sector of the
  range is written last, so an interrupted write never leaves a valid image
  header over a half-written image.
- Data is CRC-checked on the tag before erasing, so a transfer corrupted on
  the SWD link never reaches the flash. Every sector is CRC-checked after
  programming.
