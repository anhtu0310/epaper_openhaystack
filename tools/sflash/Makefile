# Build the RAM stub for the DA14585, and the host simulator used by the tests.
#   make          -> build/stub.elf (+ .bin, .lst)
#   make test     -> C simulator tests, then the Python tests against the simulator
CROSS   ?= arm-none-eabi-
CFLAGS_T = -mcpu=cortex-m0 -mthumb -Os -g -ffreestanding -nostdlib \
           -fno-common -fno-jump-tables -ffunction-sections -Wall -Wextra -Werror
B = build

all: $(B)/stub.elf

$(B)/stub.elf: stub/stub.c stub/mbox.h stub/stub.ld | $(B)
	$(CROSS)gcc $(CFLAGS_T) -T stub/stub.ld -Wl,--gc-sections -o $@ stub/stub.c
	$(CROSS)objcopy -O binary $@ $(B)/stub.bin
	$(CROSS)objdump -d $@ > $(B)/stub.lst
	$(CROSS)size $@

$(B)/libsim.so: stub/stub.c stub/mbox.h test/sim.c test/sim.h | $(B)
	cc -O1 -g -Wall -Wextra -Werror -DHOST_SIM -shared -fPIC -o $@ stub/stub.c test/sim.c

$(B)/test_stub: test/test_stub.c $(B)/libsim.so
	cc -O1 -g -Wall -Wextra -Werror -DHOST_SIM -o $@ test/test_stub.c stub/stub.c test/sim.c

test: $(B)/stub.elf $(B)/test_stub $(B)/libsim.so
	./$(B)/test_stub
	python3 -I test/test_sflash.py

$(B):
	mkdir -p $(B)

clean:
	rm -rf $(B)

.PHONY: all test clean
