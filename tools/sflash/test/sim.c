/* sim.c - see sim.h. Models SPI mode 0 at the clock-edge level: the flash
 * samples MOSI on the rising edge and shifts its next bit out on the falling
 * edge, so a stub that samples at the wrong moment reads shifted data here
 * exactly as it would on the tag. */
#include <string.h>
#include <stdlib.h>
#include "sim.h"

#define RAM_SIZE   0x18000u
#define RAM_BASE   0x07FC0000u

static uint8_t   ram[RAM_SIZE];
static uint8_t  *flash;
static uint32_t  flash_size, jedec_id;
static sim_stats_t stats;

/* GPIO model */
static uint16_t p0_latch, p2_latch;
static uint16_t p0_mode[8], p2_mode[10];
static uint16_t misc[0x400];   /* other registers, by (addr & 0x7FF) / 2 */

/* flash model */
static int      pd, wel, wel_broken, erase_ignored;
static uint32_t busy, busy_polls;
static int32_t  stuck = -1;
static int      in_bits, byte_done, out_pos, so = 1, n_byte;
static uint8_t  in_shift, out_byte, next_out, op;
static uint32_t faddr;
static uint8_t  page_buf[256];
static int      page_set[256];
static int      page_wrapped, page_count, ignoring;
static const uint8_t *jedec_seq;
static uint8_t  jedec_bytes[3];
static int      jedec_i;

#define OUT(m) (((m) & 0x0300u) == 0x0300u)

mbox_t  *sim_mbox(void)      { return (mbox_t *)(ram + (MBOX_ADDR - RAM_BASE)); }
uint8_t *sim_buf(void)       { return ram + (BUF_ADDR - RAM_BASE); }
uint8_t *sim_flash(void)     { return flash; }
uint8_t *sim_ram(void)       { return ram; }
uint32_t sim_ram_size(void)  { return RAM_SIZE; }
sim_stats_t *sim_stats(void) { return &stats; }
void sim_set_busy_polls(uint32_t n) { busy_polls = n; }
void sim_set_wel_broken(int on)     { wel_broken = on; }
void sim_set_stuck(uint32_t a)      { stuck = (int32_t)a; }
void sim_set_erase_ignored(int on)  { erase_ignored = on; }

void sim_reset(uint32_t bytes, uint32_t jedec, int powered_down)
{
    free(flash);
    flash = malloc(bytes);
    memset(flash, 0xFF, bytes);
    flash_size = bytes;
    jedec_id = jedec;
    memset(ram, 0xA5, sizeof ram);      /* garbage, like a halted tag */
    memset(&stats, 0, sizeof stats);
    memset(misc, 0, sizeof misc);
    p0_latch = 0; p2_latch = 0;
    for (int i = 0; i < 8; i++)  p0_mode[i] = 0x0200;   /* reset: pull-down */
    for (int i = 0; i < 10; i++) p2_mode[i] = 0x0200;
    misc[(0x50000010u & 0x7FFu) / 2] = 0x0006;          /* PERIPH_SLEEP=1 */
    pd = powered_down; wel = 0; wel_broken = 0; erase_ignored = 0;
    busy = 0; busy_polls = 3; stuck = -1;
    in_bits = 0; byte_done = 0; so = 1;
}

static uint8_t sr(void) { return (uint8_t)((busy ? 1 : 0) | (wel ? 2 : 0)); }

static void cs_fall(void)
{
    in_bits = 0; byte_done = 0; so = 1; n_byte = 0; ignoring = 0;
    page_wrapped = 0; page_count = 0;
    memset(page_set, 0, sizeof page_set);
}

static void cs_rise(void)
{
    if (ignoring || n_byte == 0) {
        return;
    }
    if (op == 0x02 && n_byte > 4 && wel) {
        uint32_t base = faddr & ~0xFFu;
        for (int i = 0; i < 256; i++) {
            if (page_set[i]) {
                uint32_t a = base + (uint32_t)i;
                if ((int32_t)a == stuck) continue;
                flash[a] &= page_buf[i];
            }
        }
        stats.pages++;
        if (page_wrapped) stats.page_wraps++;
        wel = 0; busy = busy_polls;
    } else if (op == 0x20 && n_byte == 4 && wel) {
        if (!erase_ignored) {
            memset(flash + (faddr & ~0xFFFu), 0xFF, 4096);
        }
        stats.erases++;
        wel = 0; busy = busy_polls;
    } else if (op == 0xB9) {
        pd = 1;
    } else if (op == 0x05 && busy) {
        busy--;
    }
}

static void handle_byte(uint8_t b)
{
    next_out = 0xFF;
    if (n_byte == 0) {
        op = b;
        if ((pd && op != 0xAB) || (busy && op != 0x05)) {
            ignoring = 1;
            stats.ignored_cmds++;
        }
        if (!ignoring) {
            switch (op) {
            case 0x06: if (!wel_broken) wel = 1; break;
            case 0x04: wel = 0; break;
            case 0x05: next_out = sr(); break;
            case 0xAB: pd = 0; break;
            case 0x9F:
                jedec_bytes[0] = (uint8_t)(jedec_id >> 16);
                jedec_bytes[1] = (uint8_t)(jedec_id >> 8);
                jedec_bytes[2] = (uint8_t)jedec_id;
                jedec_seq = jedec_bytes; jedec_i = 0;
                next_out = jedec_seq[jedec_i++];
                break;
            default: break;
            }
        }
    } else if (!ignoring) {
        switch (op) {
        case 0x05: next_out = sr(); break;
        case 0x9F: next_out = jedec_i < 3 ? jedec_seq[jedec_i++] : 0xFF; break;
        case 0x03: case 0x02: case 0x20:
            if (n_byte <= 3) {
                faddr = (faddr << 8) | b;
                if (n_byte == 3) {
                    faddr &= 0xFFFFFFu;
                    faddr %= flash_size;
                    if (op == 0x03) next_out = flash[faddr];
                }
            } else if (op == 0x03) {
                faddr = (faddr + 1) % flash_size;
                next_out = flash[faddr];
            } else if (op == 0x02) {
                uint32_t off = ((faddr & 0xFFu) + (uint32_t)page_count) & 0xFFu;
                if ((faddr & 0xFFu) + (uint32_t)page_count >= 256u) page_wrapped = 1;
                page_buf[off] = page_set[off] ? (page_buf[off] & b) : b;
                page_set[off] = 1;
                page_count++;
            }
            break;
        default: break;
        }
    }
    n_byte++;
}

static int flash_selected(void)
{
    return OUT(p0_mode[3]) && !(p0_latch & (1u << 3));
}

static void sck_edge(int rising)
{
    if (!flash_selected() || !OUT(p0_mode[0])) {
        return;
    }
    if (!(OUT(p2_mode[1]) && (p2_latch & (1u << 1)))) {
        stats.panel_violations++;
    }
    if (rising) {
        int mosi = OUT(p0_mode[6]) ? ((p0_latch >> 6) & 1) : 1;
        in_shift = (uint8_t)((in_shift << 1) | mosi);
        if (++in_bits == 8) {
            in_bits = 0;
            handle_byte(in_shift);
            byte_done = 1;
        }
    } else {
        if (byte_done) {
            out_byte = next_out; out_pos = 1; byte_done = 0;
            so = (out_byte >> 7) & 1;
        } else if (out_pos > 0 && out_pos < 8) {
            so = (out_byte >> (7 - out_pos)) & 1;
            out_pos++;
        }
    }
}

static void p0_write(uint16_t nv)
{
    uint16_t old = p0_latch;
    int was_sel = flash_selected();
    p0_latch = nv;
    int now_sel = flash_selected();
    if (!was_sel && now_sel) cs_fall();
    if (was_sel && !now_sel) cs_rise();
    if (((old ^ nv) & 1u) && now_sel) sck_edge(nv & 1u);
}

uint16_t sim_rd16(uint32_t a)
{
    switch (a) {
    case 0x50003000u: {
        uint16_t v = p0_latch & ~(1u << 5);
        int miso = OUT(p0_mode[5]) ? ((p0_latch >> 5) & 1)
                 : (flash_selected() ? so : 1);
        return (uint16_t)(v | (miso << 5));
    }
    case 0x50000014u: return 0x0008u | 0x0020u;         /* PER_IS_UP, DBG_IS_UP */
    default:
        if (a >= 0x50003006u && a <= 0x50003014u) return p0_mode[(a - 0x50003006u) / 2];
        if (a >= 0x50003046u && a <= 0x50003058u) return p2_mode[(a - 0x50003046u) / 2];
        return misc[(a & 0x7FFu) / 2];
    }
}

void sim_wr16(uint32_t a, uint16_t v)
{
    switch (a) {
    case 0x50003000u: p0_write(v); return;
    case 0x50003002u: p0_write(p0_latch | v); return;
    case 0x50003004u: p0_write(p0_latch & (uint16_t)~v); return;
    case 0x50003040u: p2_latch = v; return;
    case 0x50003042u: p2_latch |= v; return;
    case 0x50003044u: p2_latch &= (uint16_t)~v; return;
    default:
        if (a >= 0x50003006u && a <= 0x50003014u) {
            int was = flash_selected();
            p0_mode[(a - 0x50003006u) / 2] = v;
            int now = flash_selected();
            if (!was && now) cs_fall();
            if (was && !now) cs_rise();
            return;
        }
        if (a >= 0x50003046u && a <= 0x50003058u) { p2_mode[(a - 0x50003046u) / 2] = v; return; }
        misc[(a & 0x7FFu) / 2] = v;
    }
}
