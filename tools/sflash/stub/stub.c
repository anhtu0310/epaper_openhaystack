/*
 * stub.c - SPI-flash helper for the DA14585 e-paper tag, run from RAM.
 *
 * OpenOCD halts the tag, loads this into SysRAM, points SP/PC at it and lets it
 * run. It then serves commands from the mailbox (mbox.h) until power is cut.
 * Nothing of the tag's own firmware is used: GPIOs are driven directly
 * (bit-banged SPI), so it does not matter what state the firmware left the SPI
 * controller in.
 *
 * Register addresses: DA14585 datasheet rev 3.4 (2022-03-14), Renesas.
 *   P0_DATA_REG 0x50003000, P0_SET_DATA_REG 0x50003002,
 *   P0_RESET_DATA_REG 0x50003004, P0n_MODE_REG 0x50003006 + 2n  (tables 200-210)
 *   P2_SET_DATA_REG 0x50003042, P2n_MODE_REG 0x50003046 + 2n    (tables 221-232)
 *   PMU_CTRL_REG 0x50000010 bit1 PERIPH_SLEEP                  (table 135)
 *   SYS_CTRL_REG 0x50000012 bit5 PAD_LATCH_EN, bits1:0 REMAP    (table 136)
 *   SYS_STAT_REG 0x50000014 bit3 PER_IS_UP                      (table 137)
 *   WATCHDOG_REG 0x50003100 (write 0xFF with bits15:9=0 reloads)(table 445)
 *   SET_FREEZE_REG 0x50003300 bit3 FRZ_WDOG                     (table 248)
 *   Px_MODE_REG: bits9:8 PUPD (00 in, 01 in+pull-up, 11 out), bits4:0 PID 0=GPIO
 *
 * Flash wiring, same on both board variants (DA14585-ESL-213 README and
 * user_periph_setup.h): SCK P0_0, CS P0_3, MISO P0_5, MOSI P0_6.
 * The panel's CS is P2_1 on both variants; it is held high so the panel, which
 * shares SCK/MOSI on variant B, ignores the bus.
 */
#include <stdint.h>
#include "mbox.h"

/* ---------------------------------------------------------------- hardware */
#ifdef HOST_SIM
#include "../test/sim.h"
#define RD16(a)      sim_rd16(a)
#define WR16(a, v)   sim_wr16((a), (uint16_t)(v))
#define MBOX         (sim_mbox())
#define BUF          (sim_buf())
#define DMB()        do { } while (0)
#else
#define RD16(a)      (*(volatile uint16_t *)(uintptr_t)(a))
#define WR16(a, v)   (*(volatile uint16_t *)(uintptr_t)(a) = (uint16_t)(v))
#define MBOX         ((mbox_t *)MBOX_ADDR)
#define BUF          ((uint8_t *)BUF_ADDR)
#define DMB()        __asm volatile ("dmb" ::: "memory")
#endif

#define P0_DATA_REG        0x50003000u
#define P0_SET_DATA_REG    0x50003002u
#define P0_RESET_DATA_REG  0x50003004u
#define P0_MODE_REG(n)     (0x50003006u + 2u * (n))
#define P2_SET_DATA_REG    0x50003042u
#define P2_MODE_REG(n)     (0x50003046u + 2u * (n))
#define PMU_CTRL_REG       0x50000010u
#define SYS_CTRL_REG       0x50000012u
#define SYS_STAT_REG       0x50000014u
#define WATCHDOG_REG       0x50003100u
#define SET_FREEZE_REG     0x50003300u

#define MODE_IN_PU         0x0100u
#define MODE_OUT           0x0300u

#define PIN_SCK            0u
#define PIN_CS             3u
#define PIN_MISO           5u
#define PIN_MOSI           6u
#define PANEL_CS_P2        1u

#define BIT(n)             (1u << (n))

static inline void wdog_kick(void)
{
    WR16(WATCHDOG_REG, 0xFFu);
}

/* --------------------------------------------------------- bit-banged SPI */
/* Mode 0: clock idles low, both sides sample on the rising edge, the flash
 * shifts its next bit out on the falling edge. */
static uint8_t spi_xfer(uint8_t out)
{
    uint8_t in = 0;
    for (int i = 0; i < 8; i++) {
        if (out & 0x80u) {
            WR16(P0_SET_DATA_REG, BIT(PIN_MOSI));
        } else {
            WR16(P0_RESET_DATA_REG, BIT(PIN_MOSI));
        }
        out = (uint8_t)(out << 1);
        WR16(P0_SET_DATA_REG, BIT(PIN_SCK));
        in = (uint8_t)((in << 1) | ((RD16(P0_DATA_REG) >> PIN_MISO) & 1u));
        WR16(P0_RESET_DATA_REG, BIT(PIN_SCK));
    }
    return in;
}

static inline void cs_low(void)  { WR16(P0_RESET_DATA_REG, BIT(PIN_CS)); }
static inline void cs_high(void) { WR16(P0_SET_DATA_REG, BIT(PIN_CS)); }

static void spi_cmd(uint8_t op)
{
    cs_low();
    spi_xfer(op);
    cs_high();
}

static void spi_cmd_addr(uint8_t op, uint32_t addr)
{
    spi_xfer(op);
    spi_xfer((uint8_t)(addr >> 16));
    spi_xfer((uint8_t)(addr >> 8));
    spi_xfer((uint8_t)addr);
}

/* ------------------------------------------------------------ flash layer */
#define OP_WREN     0x06u
#define OP_RDSR     0x05u
#define OP_READ     0x03u
#define OP_PP       0x02u
#define OP_SE4K     0x20u
#define OP_JEDEC    0x9Fu
#define OP_RDP      0xABu   /* release from deep power-down */

#define SR_WIP      0x01u
#define SR_WEL      0x02u

#define PAGE        256u
#define SECTOR      4096u

/* Status polls before giving up. One poll is 16 bit-banged clocks plus
 * register traffic, ~10-30 us at 16 MHz, so these are several seconds:
 * well past any datasheet maximum for a 4 KiB erase or a page program. */
#define POLLS_ERASE   400000u
#define POLLS_PROG     40000u

static uint8_t rdsr(void)
{
    cs_low();
    spi_xfer(OP_RDSR);
    uint8_t sr = spi_xfer(0xFFu);
    cs_high();
    return sr;
}

static uint32_t wait_idle(uint32_t polls, uint8_t *sr_out)
{
    uint8_t sr = 0;
    while (polls--) {
        wdog_kick();
        sr = rdsr();
        if (!(sr & SR_WIP)) {
            *sr_out = sr;
            return ST_OK;
        }
    }
    *sr_out = sr;
    return ST_TIMEOUT;
}

static uint32_t write_enable(uint8_t *sr_out)
{
    spi_cmd(OP_WREN);
    uint8_t sr = rdsr();
    *sr_out = sr;
    return (sr & SR_WEL) ? ST_OK : ST_WEL_FAIL;
}

static uint32_t read_jedec(void)
{
    cs_low();
    spi_xfer(OP_JEDEC);
    uint32_t id = (uint32_t)spi_xfer(0xFFu) << 16;
    id |= (uint32_t)spi_xfer(0xFFu) << 8;
    id |= spi_xfer(0xFFu);
    cs_high();
    return id;
}

static void flash_read(uint32_t addr, uint8_t *dst, uint32_t len)
{
    cs_low();
    spi_cmd_addr(OP_READ, addr);
    while (len--) {
        *dst++ = spi_xfer(0xFFu);
        if ((len & 0x3FFu) == 0u) {
            wdog_kick();
        }
    }
    cs_high();
}

/* CRC-32 (IEEE, reflected, init/xorout 0xFFFFFFFF) - same as Python's
 * zlib.crc32, so the host can compare without a table of its own. */
static uint32_t crc32_update(uint32_t crc, uint8_t b)
{
    crc ^= b;
    for (int k = 0; k < 8; k++) {
        crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc;
}

/* ------------------------------------------------------------- commands */
static int range_ok(const mbox_t *m, uint32_t addr, uint32_t len)
{
    if (m->flash_size == 0u) {
        return 0;
    }
    return addr < m->flash_size && len <= m->flash_size - addr;
}

static int touches_protected(uint32_t addr, uint32_t len)
{
    return len != 0u && addr < PROT_END && addr + len > PROT_START;
}

static uint32_t do_erase(mbox_t *m)
{
    uint32_t addr = m->addr;
    uint8_t sr;
    uint32_t st;

    if ((addr & (SECTOR - 1u)) != 0u || !range_ok(m, addr, SECTOR)) {
        return ST_BAD_ARGS;
    }
    if (touches_protected(addr, SECTOR) && !(m->flags & FLAG_ALLOW_PROTECTED)) {
        return ST_PROTECTED;
    }
    if ((st = write_enable(&sr)) != ST_OK) {
        m->detail = sr;
        return st;
    }
    cs_low();
    spi_cmd_addr(OP_SE4K, addr);
    cs_high();
    if ((st = wait_idle(POLLS_ERASE, &sr)) != ST_OK) {
        m->detail = sr;
        return st;
    }
    /* Blank check, read back through the same pins. */
    cs_low();
    spi_cmd_addr(OP_READ, addr);
    for (uint32_t i = 0; i < SECTOR; i++) {
        if (spi_xfer(0xFFu) != 0xFFu) {
            cs_high();
            m->detail = addr + i;
            return ST_ERASE_FAIL;
        }
    }
    cs_high();
    return ST_OK;
}

static uint32_t do_program(mbox_t *m)
{
    uint32_t addr = m->addr, len = m->len, done = 0;
    const uint8_t *src = BUF;
    uint8_t sr;
    uint32_t st;

    if (len == 0u || len > BUF_SIZE || !range_ok(m, addr, len)) {
        return ST_BAD_ARGS;
    }
    if (touches_protected(addr, len) && !(m->flags & FLAG_ALLOW_PROTECTED)) {
        return ST_PROTECTED;
    }
    while (done < len) {
        uint32_t a = addr + done;
        /* Never cross a page boundary: the flash would wrap to the start of
         * the same page and overwrite what was just written. */
        uint32_t n = PAGE - (a & (PAGE - 1u));
        if (n > len - done) {
            n = len - done;
        }
        if ((st = write_enable(&sr)) != ST_OK) {
            m->detail = sr;
            return st;
        }
        cs_low();
        spi_cmd_addr(OP_PP, a);
        for (uint32_t i = 0; i < n; i++) {
            spi_xfer(src[done + i]);
        }
        cs_high();
        if ((st = wait_idle(POLLS_PROG, &sr)) != ST_OK) {
            m->detail = sr;
            return st;
        }
        /* Verify this page now, so a failure names the first bad byte. */
        cs_low();
        spi_cmd_addr(OP_READ, a);
        for (uint32_t i = 0; i < n; i++) {
            if (spi_xfer(0xFFu) != src[done + i]) {
                cs_high();
                m->detail = a + i;
                return ST_VERIFY_FAIL;
            }
        }
        cs_high();
        done += n;
    }
    return ST_OK;
}

static uint32_t run_cmd(mbox_t *m, uint32_t cmd)
{
    switch (cmd) {
    case CMD_JEDEC:
        m->result = read_jedec();
        return ST_OK;

    case CMD_RDSR:
        m->result = rdsr();
        return ST_OK;

    case CMD_READ:
        if (m->len > BUF_SIZE || !range_ok(m, m->addr, m->len)) {
            return ST_BAD_ARGS;
        }
        flash_read(m->addr, BUF, m->len);
        return ST_OK;

    case CMD_ERASE4K:
        return do_erase(m);

    case CMD_PROGRAM:
        return do_program(m);

    case CMD_CRC_FLASH: {
        if (!range_ok(m, m->addr, m->len)) {
            return ST_BAD_ARGS;
        }
        uint32_t crc = 0xFFFFFFFFu, n = m->len;
        cs_low();
        spi_cmd_addr(OP_READ, m->addr);
        while (n--) {
            crc = crc32_update(crc, spi_xfer(0xFFu));
            if ((n & 0x3FFu) == 0u) {
                wdog_kick();
            }
        }
        cs_high();
        m->result = ~crc;
        return ST_OK;
    }

    case CMD_CRC_BUF: {
        if (m->len > BUF_SIZE) {
            return ST_BAD_ARGS;
        }
        uint32_t crc = 0xFFFFFFFFu;
        for (uint32_t i = 0; i < m->len; i++) {
            crc = crc32_update(crc, BUF[i]);
        }
        m->result = ~crc;
        return ST_OK;
    }

    default:
        return ST_BAD_CMD;
    }
}

/* ------------------------------------------------------------ bring-up */
void stub_init(void)
{
    mbox_t *m = MBOX;

    /* The watchdog: freeze it if this build allows (NMI mode), and kick it
     * regardless, since a reset-mode watchdog cannot be frozen. */
    WR16(SET_FREEZE_REG, BIT(3));
    wdog_kick();

    /* Peripheral power domain up, pads transparent - the tag may have been
     * halted by a firmware that had parked them. */
    WR16(PMU_CTRL_REG, RD16(PMU_CTRL_REG) & ~BIT(1));
    for (uint32_t t = 0; t < 100000u && !(RD16(SYS_STAT_REG) & BIT(3)); t++) {
    }
    WR16(SYS_CTRL_REG, RD16(SYS_CTRL_REG) | BIT(5));

    /* Panel CS high first, so the panel never sees our traffic. */
    WR16(P2_SET_DATA_REG, BIT(PANEL_CS_P2));
    WR16(P2_MODE_REG(PANEL_CS_P2), MODE_OUT);

    WR16(P0_SET_DATA_REG, BIT(PIN_CS));
    WR16(P0_RESET_DATA_REG, BIT(PIN_SCK));
    WR16(P0_MODE_REG(PIN_CS), MODE_OUT);
    WR16(P0_MODE_REG(PIN_SCK), MODE_OUT);
    WR16(P0_MODE_REG(PIN_MOSI), MODE_OUT);
    WR16(P0_MODE_REG(PIN_MISO), MODE_IN_PU);

    /* The firmware may have put the flash into deep power-down, where it
     * ignores everything but this. tRES1 is a few tens of microseconds. */
    spi_cmd(OP_RDP);
    for (volatile uint32_t d = 0; d < 2000u; d++) {
    }

    m->version = STUB_VERSION;
    m->buf_addr = BUF_ADDR;
    m->buf_size = BUF_SIZE;
    m->status = ST_OK;
    m->result = 0;
    m->detail = 0;
    m->seq = 0;
    m->jedec = read_jedec();

    uint32_t cap = m->jedec & 0xFFu;
    if (m->jedec == 0u || m->jedec == 0xFFFFFFu || cap < 16u || cap > 24u) {
        m->flash_size = 0;            /* refuses every flash command */
    } else {
        m->flash_size = 1u << cap;
    }
    m->cmd = CMD_NONE;
    DMB();
    m->magic = STUB_MAGIC;
}

/* Serve one command if there is one. Returns 1 if it ran one. */
int stub_poll(void)
{
    mbox_t *m = MBOX;
    uint32_t cmd;

    wdog_kick();
    cmd = m->cmd;
    if (cmd == CMD_NONE) {
        return 0;
    }
    DMB();
    m->detail = 0;
    m->result = 0;
    if (m->flash_size == 0u && cmd != CMD_JEDEC && cmd != CMD_RDSR &&
        cmd != CMD_CRC_BUF) {
        m->status = ST_NO_FLASH;
    } else {
        m->status = run_cmd(m, cmd);
    }
    m->seq = m->seq + 1u;
    DMB();
    m->cmd = CMD_NONE;
    return 1;
}

/* ------------------------------------------------------- target entry */
#ifndef HOST_SIM
void Reset_Handler(void) __attribute__((noreturn));
void Reset_Handler(void)
{
    __asm volatile ("cpsid i");
    /* Silence the firmware we interrupted: disable and clear every NVIC
     * interrupt and stop SysTick, so nothing vectors into code we may be
     * overwriting. */
    *(volatile uint32_t *)0xE000E180u = 0xFFFFFFFFu;   /* NVIC ICER */
    *(volatile uint32_t *)0xE000E280u = 0xFFFFFFFFu;   /* NVIC ICPR */
    *(volatile uint32_t *)0xE000E010u = 0u;            /* SysTick CTRL */
    /* Map SysRAM1 at 0x0 so exceptions use our vector table below. */
    WR16(SYS_CTRL_REG, (RD16(SYS_CTRL_REG) & ~3u) | 2u);

    stub_init();
    for (;;) {
        stub_poll();
    }
}

static void NMI_Handler(void)
{
    wdog_kick();        /* the watchdog's NMI in development builds */
}

static void HardFault_Handler(void) __attribute__((naked));
static void HardFault_Handler(void)
{
    __asm volatile (
        "ldr  r0, [sp, #24]   \n"   /* stacked PC */
        "ldr  r1, =%c0        \n"
        "str  r0, [r1, #0x2C] \n"   /* mbox->detail */
        "movs r0, #0xFF       \n"
        "str  r0, [r1, #0x14] \n"   /* mbox->status = ST_FAULT */
        "movs r0, #0          \n"
        "str  r0, [r1, #0x08] \n"   /* mbox->cmd = 0, so the host stops waiting */
        "1: b 1b              \n"
        ".ltorg               \n"
        :: "i" (MBOX_ADDR));
}

__attribute__((section(".vectors"), used))
static const void *const vectors[16] = {
    (void *)STACK_TOP,
    (void *)Reset_Handler,
    (void *)NMI_Handler,
    (void *)HardFault_Handler,
};
#endif
