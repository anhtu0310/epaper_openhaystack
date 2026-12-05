/*
 * mbox.h - the mailbox shared between the SPI-flash stub (running in the
 * DA14585's RAM) and the host tool (sflash.py, talking through OpenOCD).
 *
 * The host writes the arguments, then writes `cmd` LAST. The stub runs the
 * command, fills in status/result/detail, increments `seq`, and clears `cmd`
 * to 0 LAST. The host polls `cmd` until it reads 0.
 *
 * Offsets are part of the contract with sflash.py - append, never reorder.
 */
#ifndef SFLASH_MBOX_H
#define SFLASH_MBOX_H

#include <stdint.h>

/* Fixed target addresses (DA14585 SysRAM is 0x07FC0000..0x07FD7FFF). */
#define STUB_LOAD_ADDR   0x07FC0000u   /* vector table, then code            */
#define MBOX_ADDR        0x07FC0100u   /* this struct                        */
#define BUF_ADDR         0x07FC1000u   /* data buffer                        */
#define BUF_SIZE         0x00008000u   /* 32 KiB, ends at 0x07FC9000         */
#define STACK_TOP        0x07FD0000u   /* top of SysRAM3                     */

#define STUB_MAGIC       0x31534653u   /* "SFS1" little-endian               */
#define STUB_VERSION     1u

/* Commands */
#define CMD_NONE         0u
#define CMD_JEDEC        1u   /* result = JEDEC id (mfr<<16 | type<<8 | cap)  */
#define CMD_READ         2u   /* flash[addr..+len] -> buf; len <= BUF_SIZE    */
#define CMD_ERASE4K      3u   /* erase the 4 KiB sector at addr (aligned)     */
#define CMD_PROGRAM      4u   /* buf[0..len] -> flash[addr..]; verifies       */
#define CMD_CRC_FLASH    5u   /* result = CRC-32 of flash[addr..+len]         */
#define CMD_CRC_BUF      6u   /* result = CRC-32 of buf[0..len]               */
#define CMD_RDSR         7u   /* result = status register 1                   */

/* flags (host-set) */
#define FLAG_ALLOW_PROTECTED  0x1u   /* permit erase/program of 0x38000-0x39FFF */

/* status */
#define ST_OK            0u
#define ST_BAD_CMD       1u
#define ST_BAD_ARGS      2u   /* misaligned, too long, past end of flash      */
#define ST_PROTECTED     3u   /* touches product header / board record        */
#define ST_WEL_FAIL      4u   /* write-enable did not latch; detail = SR1     */
#define ST_TIMEOUT       5u   /* WIP never cleared; detail = SR1              */
#define ST_NO_FLASH      6u   /* JEDEC read 000000/FFFFFF                     */
#define ST_VERIFY_FAIL   7u   /* detail = flash offset of first bad byte      */
#define ST_ERASE_FAIL    8u   /* sector not all 0xFF; detail = offset         */
#define ST_FAULT         0xFFu/* HardFault; detail = stacked PC               */

/* The protected window: product header (0x38000) and board record (0x39000).
 * Losing either leaves a tag that will not boot or a panel that stays dark. */
#define PROT_START       0x038000u
#define PROT_END         0x03A000u   /* exclusive */

typedef struct {
    volatile uint32_t magic;     /* 0x00 STUB_MAGIC once the stub is ready   */
    volatile uint32_t version;   /* 0x04                                     */
    volatile uint32_t cmd;       /* 0x08 host writes last, stub clears last  */
    volatile uint32_t addr;      /* 0x0C                                     */
    volatile uint32_t len;       /* 0x10                                     */
    volatile uint32_t status;    /* 0x14                                     */
    volatile uint32_t result;    /* 0x18                                     */
    volatile uint32_t seq;       /* 0x1C commands completed                  */
    volatile uint32_t buf_addr;  /* 0x20                                     */
    volatile uint32_t buf_size;  /* 0x24                                     */
    volatile uint32_t flags;     /* 0x28                                     */
    volatile uint32_t detail;    /* 0x2C                                     */
    volatile uint32_t jedec;     /* 0x30 read once at start                  */
    volatile uint32_t flash_size;/* 0x34 from the JEDEC capacity byte, or 0  */
} mbox_t;

#endif
