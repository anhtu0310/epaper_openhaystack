# SDK sources, from ESL-213 e2studio/.project (DA14585 config exclusions applied).
# LLVM startup replaced by sdk/platform/arch/boot/startup_DA14585_586.c for GCC.
SDK_SRCS = \
	$(SDK)/sdk/app_modules/src/app_common/app.c \
	$(SDK)/sdk/app_modules/src/app_bass/app_bass.c \
	$(SDK)/sdk/app_modules/src/app_bass/app_bass_task.c \
	$(SDK)/sdk/app_modules/src/app_bond_db/app_bond_db.c \
	$(SDK)/sdk/app_modules/src/app_default_hnd/app_default_handlers.c \
	$(SDK)/sdk/app_modules/src/app_diss/app_diss.c \
	$(SDK)/sdk/app_modules/src/app_diss/app_diss_task.c \
	$(SDK)/sdk/app_modules/src/app_easy/app_easy_msg_utils.c \
	$(SDK)/sdk/app_modules/src/app_easy/app_easy_security.c \
	$(SDK)/sdk/app_modules/src/app_easy/app_easy_timer.c \
	$(SDK)/sdk/app_modules/src/app_entry/app_entry_point.c \
	$(SDK)/sdk/app_modules/src/app_common/app_msg_utils.c \
	$(SDK)/sdk/app_modules/src/app_proxr/app_proxr.c \
	$(SDK)/sdk/app_modules/src/app_proxr/app_proxr_task.c \
	$(SDK)/sdk/app_modules/src/app_sec/app_security.c \
	$(SDK)/sdk/app_modules/src/app_sec/app_security_task.c \
	$(SDK)/sdk/app_modules/src/app_suotar/app_suotar.c \
	$(SDK)/sdk/app_modules/src/app_suotar/app_suotar_task.c \
	$(SDK)/sdk/app_modules/src/app_common/app_task.c \
	$(SDK)/sdk/app_modules/src/app_common/app_utils.c \
	$(SDK)/sdk/platform/core_modules/arch_console/arch_console.c \
	$(SDK)/sdk/platform/arch/main/arch_main.c \
	$(SDK)/sdk/platform/arch/main/arch_rom.c \
	$(SDK)/sdk/platform/arch/main/arch_sleep.c \
	$(SDK)/sdk/platform/arch/main/arch_system.c \
	$(SDK)/third_party/rand/chacha20.c \
	$(SDK)/third_party/hash/hash.c \
	$(SDK)/sdk/platform/arch/main/jump_table.c \
	$(SDK)/sdk/platform/core_modules/nvds/src/nvds.c \
	$(SDK)/sdk/platform/utilities/otp_hdr/otp_hdr.c \
	$(SDK)/sdk/platform/system_library/src/DA14531/system_library_531.c \
	$(SDK)/sdk/platform/system_library/src/DA14531_01/system_library_531_01.c \
	$(SDK)/sdk/platform/system_library/src/DA14535/system_library_535.c \
	$(SDK)/sdk/platform/system_library/src/DA14585_586/system_library_585_586.c \
	$(SDK)/sdk/platform/core_modules/rf/src/rf_585.c \
	$(SDK)/sdk/ble_stack/rwble/rwble.c \
	$(SDK)/sdk/platform/core_modules/rwip/src/rwip.c \
	$(SDK)/sdk/platform/arch/main/hardfault_handler.c \
	$(SDK)/sdk/platform/arch/main/nmi_handler.c \
	$(SDK)/sdk/platform/arch/boot/startup_DA14585_586.c \
	$(SDK)/sdk/platform/arch/boot/system_DA14585_586.c \
	$(SDK)/sdk/platform/driver/adc/adc_58x.c \
	$(SDK)/sdk/platform/driver/battery/battery.c \
	$(SDK)/sdk/platform/driver/dma/dma.c \
	$(SDK)/sdk/platform/driver/gpio/gpio.c \
	$(SDK)/sdk/platform/driver/hw_otpc/hw_otpc_58x.c \
	$(SDK)/sdk/platform/driver/i2c/i2c.c \
	$(SDK)/sdk/platform/driver/i2c_eeprom/i2c_eeprom.c \
	$(SDK)/sdk/platform/driver/spi/spi_58x.c \
	$(SDK)/sdk/platform/driver/spi_flash/spi_flash.c \
	$(SDK)/sdk/platform/driver/syscntl/syscntl.c \
	$(SDK)/sdk/platform/driver/trng/trng.c \
	$(SDK)/sdk/platform/driver/uart/uart.c \
	$(SDK)/sdk/platform/driver/wkupct_quadec/wkupct_quadec.c \
	$(SDK)/sdk/ble_stack/profiles/bas/bass/src/bass.c \
	$(SDK)/sdk/ble_stack/profiles/bas/bass/src/bass_task.c \
	$(SDK)/sdk/ble_stack/profiles/dis/diss/src/diss.c \
	$(SDK)/sdk/ble_stack/profiles/dis/diss/src/diss_task.c \
	$(SDK)/sdk/ble_stack/profiles/prf.c \
	$(SDK)/sdk/ble_stack/profiles/prf_utils.c \
	$(SDK)/sdk/ble_stack/profiles/prox/proxr/src/proxr.c \
	$(SDK)/sdk/ble_stack/profiles/prox/proxr/src/proxr_task.c \
	$(SDK)/sdk/ble_stack/profiles/suota/suotar/src/suotar.c \
	$(SDK)/sdk/ble_stack/profiles/suota/suotar/src/suotar_task.c \
	$(SDK)/sdk/app_modules/src/app_custs/app_customs.c \
	$(SDK)/sdk/app_modules/src/app_custs/app_customs_common.c \
	$(SDK)/sdk/app_modules/src/app_custs/app_customs_task.c \
	$(SDK)/sdk/ble_stack/profiles/custom/custom_common.c \
	$(SDK)/sdk/ble_stack/profiles/custom/custs/src/custs1.c \
	$(SDK)/sdk/ble_stack/profiles/custom/custs/src/custs1_task.c \
	$(SDK)/sdk/ble_stack/host/att/attm/attm_db_128.c \
	$(SDK)/sdk/platform/driver/systick/systick.c

# Built without LTO: chacha20.c and jump_table.c as in ESL-213 (per-file
# override in its .cproject); startup_DA14585_586.c because its naked fault
# handlers use `ldr r1, =sym` literal pools, which under LTO land out of
# Thumb-1 range ("invalid offset, value too big" at link).
NOLTO_SRCS = $(SDK)/sdk/platform/arch/boot/startup_DA14585_586.c $(SDK)/third_party/rand/chacha20.c $(SDK)/sdk/platform/arch/main/jump_table.c
