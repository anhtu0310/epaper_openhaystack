#!/bin/bash
# Run OpenOCD commands against the tag, retrying the SWD connection.
# The tag only answers reliably at 400 kHz and can miss the first attempt
# while it sleeps, so this retries up to 8 times.
#
#   tools/openocd/ocd.sh -c 'ram_load_run firmware/gcc/build/hema_epd_clock.elf'
#   tools/openocd/ocd.sh -c 'echo "[read_memory 0x07fccb4c 8 12]"'
#   tools/openocd/ocd.sh -c 'mwh 0x5000300E 0x200' -c 'sleep 300' -c 'mwh 0x5000300E 0x100'   # fake short press (P0_4 pull-down)
cd "$(dirname "$0")/../.." || exit 1
for i in 1 2 3 4 5 6 7 8; do
  out=$(timeout 60 openocd -c 'set SPEED 400' -c 'gdb_port disabled' -c 'telnet_port disabled' \
        -c 'tcl_port disabled' -f tools/openocd/da14585.cfg "$@" -c shutdown 2>&1)
  if ! echo "$out" | grep -qiE 'Error: (Error connecting DP|Failed to read|.*SWD)'; then
    echo "$out" | grep -vE '^(Open On|Licensed|For bug|\s+http|Info|Warn|DEPRECATED|none separate|cortex_m reset_config)'
    exit 0
  fi
done
echo "FAILED: $(echo "$out" | grep -m1 Error)"
exit 1
