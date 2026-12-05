/**
 * Find My (OpenHaystack) beacon: key store reader and packet builder.
 * Format and on-air layout: see findmy.h.
 */
#include <string.h>
#include "findmy.h"

#ifdef FINDMY_HOST_TEST
/* Host tests supply the flash. */
bool findmy_flash_read(uint32_t addr, uint8_t *buf, uint32_t len);
static bool flash_claim(void) { return true; }
static void flash_release(void) { }
#else
#include "epd_store.h"
#include "spi_flash.h"

static bool flash_claim(void) { return epd_store_flash_claim(); }
static void flash_release(void) { epd_store_flash_release(); }

static bool findmy_flash_read(uint32_t addr, uint8_t *buf, uint32_t len)
{
    uint32_t got = 0;
    return spi_flash_read_data(buf, addr, len, &got) == SPI_FLASH_ERR_OK
           && got == len;
}
#endif

static findmy_status_t s_status = FINDMY_UNCHECKED;
static uint16_t        s_count;
static uint8_t         s_key[FINDMY_KEY_LEN];

uint32_t findmy_crc32(uint32_t crc, const uint8_t *p, uint32_t n)
{
    /* Bitwise IEEE CRC-32 (reflected, poly 0xEDB88320), the zlib one.
     * Start with crc = 0; chain calls by passing the previous result. */
    crc = ~crc;
    while (n--) {
        crc ^= *p++;
        for (uint8_t b = 0; b < 8u; b++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
        }
    }
    return ~crc;
}

findmy_status_t findmy_check_header(const uint8_t hdr[FINDMY_HDR_LEN],
                                    uint16_t *count, uint32_t *crc)
{
    uint16_t n   = (uint16_t)(hdr[4] | (hdr[5] << 8));
    uint16_t len = (uint16_t)(hdr[6] | (hdr[7] << 8));

    if (memcmp(hdr, "FMK1", 4) != 0) {
        return FINDMY_NO_KEYS;
    }
    if (n == 0u || n > FINDMY_MAX_KEYS || len != FINDMY_KEY_LEN) {
        return FINDMY_BAD_STORE;
    }
    *count = n;
    *crc = (uint32_t)hdr[8] | ((uint32_t)hdr[9] << 8)
         | ((uint32_t)hdr[10] << 16) | ((uint32_t)hdr[11] << 24);
    return FINDMY_OK;
}

findmy_status_t findmy_load(void)
{
    uint8_t hdr[FINDMY_HDR_LEN];
    uint8_t key[FINDMY_KEY_LEN];
    uint16_t count = 0;
    uint32_t want = 0, crc = 0;
    findmy_status_t st;

    if (s_status != FINDMY_UNCHECKED) {
        return s_status;
    }
    if (!flash_claim()) {
        return s_status = FINDMY_FLASH_ERR;
    }

    if (!findmy_flash_read(FINDMY_KEYS_ADDR, hdr, sizeof(hdr))) {
        st = FINDMY_FLASH_ERR;
    } else {
        st = findmy_check_header(hdr, &count, &want);
    }

    /* Every key is read once for the CRC; key 0 is the one beaconed. */
    for (uint16_t i = 0; st == FINDMY_OK && i < count; i++) {
        if (!findmy_flash_read(FINDMY_KEYS_ADDR + FINDMY_HDR_LEN + (uint32_t)i * FINDMY_KEY_LEN,
                               key, FINDMY_KEY_LEN)) {
            st = FINDMY_FLASH_ERR;
            break;
        }
        crc = findmy_crc32(crc, key, FINDMY_KEY_LEN);
        if (i == 0u) {
            memcpy(s_key, key, FINDMY_KEY_LEN);
        }
    }
    flash_release();

    if (st == FINDMY_OK && crc != want) {
        st = FINDMY_BAD_STORE;
    }
    if (st != FINDMY_OK) {
        memset(s_key, 0, sizeof(s_key));
        count = 0;
    }
    s_count = count;
    return s_status = st;
}

findmy_status_t findmy_status(void)  { return s_status; }
uint16_t        findmy_key_count(void) { return s_count; }
const uint8_t  *findmy_key(void)     { return s_key; }

void findmy_make_addr(const uint8_t key[FINDMY_KEY_LEN], uint8_t addr[6])
{
    /* bd_addr is little-endian: addr[5] is the byte a scanner prints first. */
    addr[5] = key[0] | 0xC0u;
    addr[4] = key[1];
    addr[3] = key[2];
    addr[2] = key[3];
    addr[1] = key[4];
    addr[0] = key[5];
}

uint8_t findmy_make_adv(const uint8_t key[FINDMY_KEY_LEN], uint8_t out[FINDMY_ADV_LEN])
{
    out[0] = 0x1E;          /* AD length: 30 bytes follow          */
    out[1] = 0xFF;          /* manufacturer specific data          */
    out[2] = 0x4C;          /* company id 0x004C (Apple), LE       */
    out[3] = 0x00;
    out[4] = 0x12;          /* offline finding type                */
    out[5] = 0x19;          /* offline finding data length (25)    */
    out[6] = 0x00;          /* status byte                         */
    memcpy(&out[7], &key[6], 22);
    out[29] = key[0] >> 6;  /* top two key bits the address lost   */
    out[30] = 0x00;         /* hint                                */
    return FINDMY_ADV_LEN;
}
