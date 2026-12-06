/**
 * Owner password for the keychain: a challenge/answer check, so the password
 * itself never goes over the air.
 *
 *   key K      16 bytes. The phone makes it from the password with
 *              PBKDF2-HMAC-SHA256(password, "epaper-keychain/v1", 100000
 *              rounds), first 16 bytes. The tag only ever stores K.
 *   nonce N    16 random bytes the tag puts in its status report. A new one
 *              after every AUTH/SETPW attempt and on every connection.
 *   AUTH(hex)  hex = HMAC-SHA256(K, "AUTH" || N), first 16 bytes.
 *   SETPW(hex) hex = Knew XOR HMAC-SHA256(K, "WRAP" || N), first 16 bytes.
 *              Knew all zero = remove the password.
 *
 * With no password set, K is taken as 16 zero bytes, so the very first SETPW
 * is only scrambled with a value an eavesdropper could compute: set the
 * password somewhere nobody is sniffing Bluetooth. See notes/TECHNICAL-NOTES.md
 * section 18.
 *
 * Pure C, no SDK: tested on the PC by tools/findmy/test_kc_auth.py.
 */
#ifndef KC_AUTH_H_
#define KC_AUTH_H_

#include <stdint.h>
#include <stdbool.h>

#define KC_KEY_LEN      16u
#define KC_NONCE_LEN    16u

void kc_sha256(const uint8_t *msg, uint32_t len, uint8_t out[32]);

/* HMAC-SHA256 with a key of at most 64 bytes, over (a || b). */
void kc_hmac_sha256(const uint8_t *key, uint8_t key_len,
                    const uint8_t *a, uint32_t a_len,
                    const uint8_t *b, uint32_t b_len, uint8_t out[32]);

/* First 16 bytes of HMAC-SHA256(key, label || nonce); label is 4 ASCII bytes. */
void kc_auth_mac(const uint8_t key[KC_KEY_LEN], const char label[4],
                 const uint8_t nonce[KC_NONCE_LEN], uint8_t out[KC_KEY_LEN]);

/* Compare in constant time. */
bool kc_auth_equal(const uint8_t *a, const uint8_t *b, uint8_t n);

#endif /* KC_AUTH_H_ */
