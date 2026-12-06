/**
 * SHA-256 and HMAC-SHA256 for the owner password. See kc_auth.h.
 * Written small rather than fast: it runs a handful of times per connection.
 */
#include <string.h>
#include "kc_auth.h"

static const uint32_t K256[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

typedef struct {
    uint32_t h[8];
    uint8_t  buf[64];
    uint32_t total;     /* bytes so far; messages here are tiny */
    uint8_t  used;
} sha_t;

#define ROR(x, n) (((x) >> (n)) | ((x) << (32u - (n))))

static void sha_block(sha_t *s)
{
    uint32_t w[16], v[8];

    for (uint8_t i = 0; i < 8; i++) {
        v[i] = s->h[i];
    }
    for (uint8_t i = 0; i < 64; i++) {
        uint32_t t1, t2;
        if (i < 16) {
            w[i] = ((uint32_t)s->buf[4 * i] << 24) | ((uint32_t)s->buf[4 * i + 1] << 16)
                 | ((uint32_t)s->buf[4 * i + 2] << 8) | s->buf[4 * i + 3];
        } else {
            uint32_t a = w[(i + 1) & 15], b = w[(i + 14) & 15];
            w[i & 15] += (ROR(a, 7) ^ ROR(a, 18) ^ (a >> 3)) + w[(i + 9) & 15]
                       + (ROR(b, 17) ^ ROR(b, 19) ^ (b >> 10));
        }
        t1 = v[7] + (ROR(v[4], 6) ^ ROR(v[4], 11) ^ ROR(v[4], 25))
           + ((v[4] & v[5]) ^ (~v[4] & v[6])) + K256[i] + w[i & 15];
        t2 = (ROR(v[0], 2) ^ ROR(v[0], 13) ^ ROR(v[0], 22))
           + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
        for (uint8_t j = 7; j > 0; j--) {
            v[j] = v[j - 1];
        }
        v[4] += t1;
        v[0] = t1 + t2;
    }
    for (uint8_t i = 0; i < 8; i++) {
        s->h[i] += v[i];
    }
}

static void sha_init(sha_t *s)
{
    static const uint32_t iv[8] = {
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
        0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    };
    memcpy(s->h, iv, sizeof(iv));
    s->total = 0;
    s->used = 0;
}

static void sha_add(sha_t *s, const uint8_t *p, uint32_t n)
{
    while (n--) {
        s->buf[s->used++] = *p++;
        s->total++;
        if (s->used == 64u) {
            sha_block(s);
            s->used = 0;
        }
    }
}

static void sha_done(sha_t *s, uint8_t out[32])
{
    uint32_t bits = s->total * 8u;
    uint8_t one = 0x80, zero = 0, len[8] = { 0, 0, 0, 0,
        (uint8_t)(bits >> 24), (uint8_t)(bits >> 16), (uint8_t)(bits >> 8), (uint8_t)bits };

    sha_add(s, &one, 1);
    while (s->used != 56u) {
        sha_add(s, &zero, 1);
    }
    sha_add(s, len, 8);
    for (uint8_t i = 0; i < 8; i++) {
        out[4 * i]     = (uint8_t)(s->h[i] >> 24);
        out[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(s->h[i] >> 8);
        out[4 * i + 3] = (uint8_t)s->h[i];
    }
}

void kc_sha256(const uint8_t *msg, uint32_t len, uint8_t out[32])
{
    sha_t s;
    sha_init(&s);
    sha_add(&s, msg, len);
    sha_done(&s, out);
}

void kc_hmac_sha256(const uint8_t *key, uint8_t key_len,
                    const uint8_t *a, uint32_t a_len,
                    const uint8_t *b, uint32_t b_len, uint8_t out[32])
{
    uint8_t pad[64], inner[32];
    sha_t s;

    for (uint8_t pass = 0; pass < 2; pass++) {
        memset(pad, 0, sizeof(pad));
        memcpy(pad, key, key_len > 64u ? 64u : key_len);
        for (uint8_t i = 0; i < 64; i++) {
            pad[i] ^= pass ? 0x5c : 0x36;
        }
        sha_init(&s);
        sha_add(&s, pad, 64);
        if (pass == 0) {
            sha_add(&s, a, a_len);
            sha_add(&s, b, b_len);
            sha_done(&s, inner);
        } else {
            sha_add(&s, inner, 32);
            sha_done(&s, out);
        }
    }
}

void kc_auth_mac(const uint8_t key[KC_KEY_LEN], const char label[4],
                 const uint8_t nonce[KC_NONCE_LEN], uint8_t out[KC_KEY_LEN])
{
    uint8_t mac[32];
    kc_hmac_sha256(key, KC_KEY_LEN, (const uint8_t *)label, 4, nonce, KC_NONCE_LEN, mac);
    memcpy(out, mac, KC_KEY_LEN);
}

bool kc_auth_equal(const uint8_t *a, const uint8_t *b, uint8_t n)
{
    uint8_t d = 0;
    for (uint8_t i = 0; i < n; i++) {
        d |= (uint8_t)(a[i] ^ b[i]);
    }
    return d == 0u;
}
