/* test_stub.c - stub.c against the simulated GPIO + SPI flash. */
#include <stdio.h>
#include <string.h>
#include "sim.h"

static int fails, checks;
#define CHECK(c) do { checks++; if (!(c)) { fails++; \
    printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #c); } } while (0)

#define JEDEC_TAG 0xA14013u     /* the part measured on the ESL-213 tags */
#define SZ        (512u * 1024u)

static uint32_t cmd(uint32_t c, uint32_t addr, uint32_t len, uint32_t flags)
{
    mbox_t *m = sim_mbox();
    uint32_t seq = m->seq;
    m->addr = addr; m->len = len; m->flags = flags; m->cmd = c;
    CHECK(stub_poll() == 1);
    CHECK(m->cmd == CMD_NONE);
    CHECK(m->seq == seq + 1);
    return m->status;
}

static uint32_t crc32(const uint8_t *p, uint32_t n)
{
    uint32_t c = 0xFFFFFFFFu;
    while (n--) {
        c ^= *p++;
        for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return ~c;
}

static void fresh(int powered_down)
{
    sim_reset(SZ, JEDEC_TAG, powered_down);
    for (uint32_t i = 0; i < SZ; i++) sim_flash()[i] = (uint8_t)(i * 7u + (i >> 9));
    stub_init();
}

int main(void)
{
    mbox_t *m = sim_mbox();
    uint8_t *f, *b = sim_buf();

    /* 1. bring-up with the flash in deep power-down */
    fresh(1);
    CHECK(m->magic == STUB_MAGIC);
    CHECK(m->jedec == JEDEC_TAG);
    CHECK(m->flash_size == SZ);
    CHECK(m->buf_addr == BUF_ADDR && m->buf_size == BUF_SIZE);
    CHECK(stub_poll() == 0);                       /* nothing to do */
    CHECK(cmd(CMD_JEDEC, 0, 0, 0) == ST_OK && m->result == JEDEC_TAG);

    /* 2. READ, unaligned, across sector boundaries */
    f = sim_flash();
    CHECK(cmd(CMD_READ, 0x0FF3, 5000, 0) == ST_OK);
    CHECK(memcmp(b, f + 0x0FF3, 5000) == 0);
    CHECK(cmd(CMD_READ, 0, BUF_SIZE, 0) == ST_OK);
    CHECK(memcmp(b, f, BUF_SIZE) == 0);
    CHECK(cmd(CMD_READ, SZ - 16, 16, 0) == ST_OK);
    CHECK(memcmp(b, f + SZ - 16, 16) == 0);

    /* 3. ERASE then PROGRAM across page boundaries */
    CHECK(cmd(CMD_ERASE4K, 0x41000, 0, 0) == ST_OK);
    for (uint32_t i = 0; i < 4096; i++) CHECK(f[0x41000 + i] == 0xFF);
    for (uint32_t i = 0; i < 600; i++) b[i] = (uint8_t)(0x5A ^ i);
    CHECK(cmd(CMD_PROGRAM, 0x410F0, 600, 0) == ST_OK);
    CHECK(memcmp(f + 0x410F0, b, 600) == 0);
    CHECK(sim_stats()->page_wraps == 0);
    CHECK(sim_stats()->pages == 4);                /* 16 + 256 + 256 + 72 */
    CHECK(f[0x410EF] == 0xFF && f[0x410F0 + 600] == 0xFF);

    /* 4. CRCs agree with zlib's definition */
    CHECK(cmd(CMD_CRC_FLASH, 0x123, 70000, 0) == ST_OK);
    CHECK(m->result == crc32(f + 0x123, 70000));
    CHECK(cmd(CMD_CRC_BUF, 0, 600, 0) == ST_OK);
    CHECK(m->result == crc32(b, 600));
    {   /* check value of the IEEE CRC-32 */
        memcpy(b, "123456789", 9);
        CHECK(cmd(CMD_CRC_BUF, 0, 9, 0) == ST_OK && m->result == 0xCBF43926u);
    }

    /* 5. protection of 0x38000-0x39FFF */
    CHECK(cmd(CMD_ERASE4K, 0x38000, 0, 0) == ST_PROTECTED);
    CHECK(cmd(CMD_ERASE4K, 0x39000, 0, 0) == ST_PROTECTED);
    CHECK(cmd(CMD_PROGRAM, 0x37FF0, 32, 0) == ST_PROTECTED);
    CHECK(cmd(CMD_PROGRAM, 0x39FFF, 1, 0) == ST_PROTECTED);
    CHECK(f[0x39000] == (uint8_t)(0x39000u * 7u + (0x39000u >> 9)));
    CHECK(cmd(CMD_ERASE4K, 0x37000, 0, 0) == ST_OK);
    CHECK(cmd(CMD_ERASE4K, 0x3A000, 0, 0) == ST_OK);
    CHECK(cmd(CMD_ERASE4K, 0x38000, 0, FLAG_ALLOW_PROTECTED) == ST_OK);
    CHECK(sim_stats()->panel_violations == 0);

    /* 6. argument checks */
    CHECK(cmd(CMD_ERASE4K, 0x41001, 0, 0) == ST_BAD_ARGS);
    CHECK(cmd(CMD_ERASE4K, SZ, 0, 0) == ST_BAD_ARGS);
    CHECK(cmd(CMD_READ, SZ - 1, 2, 0) == ST_BAD_ARGS);
    CHECK(cmd(CMD_READ, 0, BUF_SIZE + 1, 0) == ST_BAD_ARGS);
    CHECK(cmd(CMD_PROGRAM, 0x41000, 0, 0) == ST_BAD_ARGS);
    CHECK(cmd(CMD_PROGRAM, 0xFFFFFFF0u, 0x20, 0) == ST_BAD_ARGS);   /* wrap */
    CHECK(cmd(99, 0, 0, 0) == ST_BAD_CMD);

    /* 7. failures the flash can produce */
    fresh(0);
    sim_set_stuck(0x42010);
    CHECK(cmd(CMD_ERASE4K, 0x42000, 0, 0) == ST_OK);
    memset(b, 0x00, 64);
    CHECK(cmd(CMD_PROGRAM, 0x42000, 64, 0) == ST_VERIFY_FAIL && m->detail == 0x42010);
    sim_set_stuck(0xFFFFFFFFu);

    sim_set_erase_ignored(1);
    CHECK(cmd(CMD_ERASE4K, 0x43000, 0, 0) == ST_ERASE_FAIL && m->detail == 0x43000);
    sim_set_erase_ignored(0);

    sim_set_wel_broken(1);
    CHECK(cmd(CMD_ERASE4K, 0x44000, 0, 0) == ST_WEL_FAIL);
    CHECK(cmd(CMD_PROGRAM, 0x44000, 4, 0) == ST_WEL_FAIL);
    sim_set_wel_broken(0);

    sim_set_busy_polls(0xFFFFFFFFu);
    CHECK(cmd(CMD_PROGRAM, 0x45000, 4, 0) == ST_TIMEOUT && (m->detail & 1u));

    /* 8. no flash answering */
    sim_reset(SZ, 0xFFFFFFu, 0);
    stub_init();
    CHECK(m->magic == STUB_MAGIC && m->flash_size == 0);
    CHECK(cmd(CMD_READ, 0, 16, 0) == ST_NO_FLASH);
    CHECK(cmd(CMD_ERASE4K, 0x41000, 0, 0) == ST_NO_FLASH);
    CHECK(cmd(CMD_JEDEC, 0, 0, 0) == ST_OK && m->result == 0xFFFFFFu);

    printf("%s: %d checks, %d failed\n", fails ? "FAILED" : "ok", checks, fails);
    return fails != 0;
}
