/* Linker script for the RAM-resident SPI-flash stub (DA14585 SysRAM). */
ENTRY(Reset_Handler)

MEMORY
{
    /* 0x07FC0000..0x07FC00FF vectors, 0x07FC0100 mailbox (NOLOAD),
     * 0x07FC0200..0x07FC0FFF code. BUF follows at 0x07FC1000 (mbox.h). */
    VEC  (rx)  : ORIGIN = 0x07FC0000, LENGTH = 0x100
    MBX  (rw)  : ORIGIN = 0x07FC0100, LENGTH = 0x100
    CODE (rwx) : ORIGIN = 0x07FC0200, LENGTH = 0xE00
}

SECTIONS
{
    .vectors : { KEEP(*(.vectors)) } > VEC
    .text    : { *(.text*) *(.rodata*) . = ALIGN(4); } > CODE
    /* No initialised data and no zeroed data: the stub sets every field it
     * reads, so there is no startup copy to get wrong. The asserts make a
     * change that adds either fail the build rather than the tag. */
    .data    : { *(.data*) } > CODE
    .bss     : { *(.bss*) *(COMMON) } > CODE
    ASSERT(SIZEOF(.data) == 0, "stub must not use initialised data")
    ASSERT(SIZEOF(.bss) == 0, "stub must not use zeroed data")
    /DISCARD/ : { *(.ARM.exidx*) *(.comment) }
}
