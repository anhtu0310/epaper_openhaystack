/**
 * Find My (OpenHaystack) offline-finding beacon.
 *
 * The tag stores only PUBLIC "advertisement keys" (28 bytes each, the x
 * coordinate of a P-224 public key). The private keys stay on the owner's
 * computer, which is what fetches and decrypts the location reports.
 *
 * Key store in the external SPI flash, at FINDMY_KEYS_ADDR (written by
 * tools/findmy/genkeys.py + tools/sflash/sflash.py):
 *
 *   +0   "FMK1"                      magic
 *   +4   u16 count   (little-endian) number of keys, 1..FINDMY_MAX_KEYS
 *   +6   u16 key_len (little-endian) must be 28
 *   +8   u32 crc32   (little-endian) IEEE/zlib CRC-32 of the count*28 key bytes
 *   +12  u32 reserved, 0xFFFFFFFF
 *   +16  keys[count][28]
 *
 * On air (OpenHaystack / Apple offline finding, ADV_NONCONN_IND):
 *   address  = key[0] | 0xC0, key[1], key[2], key[3], key[4], key[5]
 *              (random static; printed most-significant first)
 *   payload  = 1E FF 4C 00 12 19 00 key[6..27] (key[0] >> 6) 00   (31 bytes)
 */
#ifndef FINDMY_H_
#define FINDMY_H_

#include <stdint.h>
#include <stdbool.h>

#ifndef FINDMY_ENABLE
#define FINDMY_ENABLE       1
#endif
/* Flash address of the key store: a sector in the half of the flash that no
 * other code uses (0x40000 and up was erased on tag 1). */
#ifndef FINDMY_KEYS_ADDR
#define FINDMY_KEYS_ADDR    0x041000u
#endif
/* After power-up the tag stays connectable this long, then becomes a Find My
 * beacon. 0 = beacon straight away. */
#ifndef FINDMY_SETUP_SECS
#define FINDMY_SETUP_SECS   60u
#endif
/* Beacon interval. */
#ifndef FINDMY_ADV_MS
#define FINDMY_ADV_MS       2000u
#endif

#define FINDMY_KEY_LEN      28u
#define FINDMY_ADV_LEN      31u
#define FINDMY_HDR_LEN      16u
#define FINDMY_MAX_KEYS     50u

typedef enum {
    FINDMY_UNCHECKED = 0,   /* not read yet                          */
    FINDMY_OK,              /* a valid key is loaded                 */
    FINDMY_NO_KEYS,         /* store erased or magic missing         */
    FINDMY_BAD_STORE,       /* header out of range or CRC mismatch   */
    FINDMY_FLASH_ERR        /* the flash could not be read           */
} findmy_status_t;

/* Read and check the key store once; later calls return the cached result. */
findmy_status_t findmy_load(void);
findmy_status_t findmy_status(void);
uint16_t        findmy_key_count(void);
const uint8_t  *findmy_key(void);          /* valid only when FINDMY_OK */

/* Pure helpers (no flash, no BLE), shared with the host tests. */
void    findmy_make_addr(const uint8_t key[FINDMY_KEY_LEN], uint8_t addr[6]);
uint8_t findmy_make_adv(const uint8_t key[FINDMY_KEY_LEN], uint8_t out[FINDMY_ADV_LEN]);
uint32_t findmy_crc32(uint32_t crc, const uint8_t *p, uint32_t n);
findmy_status_t findmy_check_header(const uint8_t hdr[FINDMY_HDR_LEN],
                                    uint16_t *count, uint32_t *crc);

#endif /* FINDMY_H_ */
