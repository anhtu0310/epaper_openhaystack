# GCC build of the e-paper tag firmware (ESL-213 base) against SDK 6.0.24.
#
#   make                      -> build/hema_epd_clock.{elf,bin,map,lst}
#   make DEFS="-DEPD_SUOTA=1 -DEPD_PARTIAL=1"   (build.sh's flags, by hand)
#   make check-startup        -> prove the startup tables are word counts
#   make bank DUMP=<dump>     -> build/bank2.bin, a bootable image bank
#   make ota                  -> build/keychain-<version>.img, the over-the-air update file
#
# Flags follow Renesas' own GCC project for this SDK
# (projects/target_apps/ble_examples/prox_reporter/Eclipse/.cproject, DA14585
# configuration). Sources and include paths follow ESL-213's e2studio project;
# see sources.mk / includes.mk and notes/TECHNICAL-NOTES.md section 9.

HERE  := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
ROOT  := $(abspath $(HERE)/../..)
SDK   ?= $(ROOT)/sdk/DA145xx_SDK/6.0.24.1464
APP   ?= $(ROOT)/firmware/hema_epd_clock
B     ?= $(HERE)build
NAME  := hema_epd_clock

# build.sh's default is -DEPD_SUOTA=1 alone, which picks the fast 7-step
# Waveshare waveform. On tag 1 (Type 4, A41 panel, 10-step controller) that
# runs zero frames and the glass never changes. The panel's own OTP waveform
# drives every lot (~3.6 s, temperature-compensated), so it is our default.
DEFS  ?= -DEPD_SUOTA=1 -DEPD_INIT_FROM_OTP=1

CROSS ?= arm-none-eabi-
CC    := $(CROSS)gcc

include $(HERE)sources.mk
include $(HERE)includes.mk

APP_SRCS := $(sort $(wildcard $(APP)/src/*.c $(APP)/src/*/*.c))
SRCS     := $(SDK_SRCS) $(APP_SRCS)

ARCH    := -mcpu=cortex-m0 -mthumb
FORCED  := -include da1458x_config_basic.h -include da1458x_config_advanced.h -include user_config.h
CFLAGS  := $(ARCH) -Os -g3 -std=gnu99 -fmessage-length=0 -fsigned-char \
           -ffunction-sections -fdata-sections -Wall \
           $(FORCED) $(addprefix -I,$(INC_DIRS)) $(DEFS)
LTO     := -flto
LDFLAGS := $(ARCH) -Os -g3 $(LTO) -T $(B)/ldscript_DA14585_586.lds \
           -Xlinker --gc-sections -Wl,--no-wchar-size-warning \
           -L$(SDK)/sdk/platform/system_library/output/Keil_5 \
           -L$(SDK)/sdk/common_project_files/misc \
           --specs=nano.specs --specs=nosys.specs \
           -Wl,-Map=$(B)/$(NAME).map

# One object per source, mirrored under build/ by its path, so two files
# with the same name in different folders cannot collide.
obj = $(B)/obj/$(subst $(ROOT)/,,$(abspath $(1:.c=.o)))
OBJS := $(foreach s,$(SRCS),$(call obj,$(s)))

all: $(B)/$(NAME).bin

# --- linker script: corrected copy, then preprocessed like makefile.targets
$(B)/ldscript_DA14585_586.lds.S: $(SDK)/sdk/common_project_files/ldscripts/ldscript_DA14585_586.lds.S $(HERE)fix_ldscript.py
	@mkdir -p $(B)
	python3 -I $(HERE)fix_ldscript.py $< $@

$(B)/ldscript_DA14585_586.lds: $(B)/ldscript_DA14585_586.lds.S $(APP)/src/config/*.h
	$(CC) -I $(APP)/src/config -I $(SDK)/sdk/common_project_files \
	      -I $(SDK)/sdk/common_project_files/ldscripts $(DEFS) -E -P -c $< -o $@

# --- compile
define compile_rule
$(call obj,$(1)): $(1) $(B)/.defs $(HERE)Makefile $(HERE)sources.mk $(HERE)includes.mk
	@mkdir -p $$(dir $$@)
	@echo "  CC  $$(notdir $(1))"
	@$(CC) $(CFLAGS) $(if $(filter $(1),$(NOLTO_SRCS)),,$(LTO)) -MMD -MP -c $(1) -o $$@
endef
$(foreach s,$(SRCS),$(eval $(call compile_rule,$(s))))
-include $(OBJS:.o=.d)

# Rebuild everything when DEFS change (make cannot see a define change).
$(B)/.defs: FORCE
	@mkdir -p $(B)
	@echo '$(DEFS)' | cmp -s - $@ || echo '$(DEFS)' > $@
FORCE:

# --- link
$(B)/$(NAME).elf: $(OBJS) $(B)/ldscript_DA14585_586.lds
	@echo "  LD  $@"
	@$(CC) $(LDFLAGS) -o $@ $(OBJS) -l:da14585_586.lib
	@$(CROSS)size $@

$(B)/$(NAME).bin: $(B)/$(NAME).elf
	$(CROSS)objcopy -O binary $< $@
	$(CROSS)objdump -d $< > $(B)/$(NAME).lst
	@ls -l $@

# --- proof that the startup tables hold word counts
check-startup: $(B)/$(NAME).elf
	python3 -I $(HERE)check_startup.py $<

# --- bootable bank image for this tag: make bank DUMP=backups/<fresh dump>.bin
bank: $(B)/$(NAME).bin
	@test -n "$(DUMP)" || { echo "make bank DUMP=<fresh full dump of the tag>"; exit 1; }
	python3 -I $(HERE)make_bank.py $< $(DUMP) $(B)/bank2.bin

# --- over-the-air update file: build/keychain-<version>.img (no dump needed)
ota: $(B)/$(NAME).bin
	python3 -I $(HERE)make_ota.py $< $(B)

clean:
	rm -rf $(B)

.PHONY: all clean check-startup bank ota FORCE
