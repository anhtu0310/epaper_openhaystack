/**
 * Status and drawing-mode screens. See kc_screens.h.
 */
#include "kc_screens.h"
#include "kc_qr.h"
#include "epd_gfx.h"

/* ---- a tiny string builder (no printf: it would cost kilobytes) -------- */

typedef struct {
    char    *buf;
    uint16_t size, len;
    bool     full;
} sb_t;

static void put_s(sb_t *b, const char *s)
{
    while (*s) {
        if (b->len + 1u >= b->size) {
            b->full = true;
            return;
        }
        b->buf[b->len++] = *s++;
    }
}

static void put_u(sb_t *b, uint32_t v)
{
    char t[11];
    uint8_t k = 0;
    do {
        t[k++] = (char)('0' + v % 10u);
        v /= 10u;
    } while (v && k < sizeof(t));
    while (k) {
        char one[2] = { t[--k], '\0' };
        put_s(b, one);
    }
}

static void put_i(sb_t *b, int32_t v)
{
    if (v < 0) {
        put_s(b, "-");
        v = -v;
    }
    put_u(b, (uint32_t)v);
}

/* 2950 -> "2.95" */
static void put_volts(sb_t *b, uint16_t mv)
{
    uint16_t cv = (uint16_t)((mv + 5u) / 10u);
    put_u(b, cv / 100u);
    put_s(b, ".");
    if (cv % 100u < 10u) {
        put_s(b, "0");
    }
    put_u(b, cv % 100u);
}

/* 1500 -> "1.5" */
static void put_secs(sb_t *b, uint16_t ms)
{
    put_u(b, ms / 1000u);
    if (ms % 1000u) {
        put_s(b, ".");
        put_u(b, (ms % 1000u) / 100u);
    }
}

/* "TEXT(x,y,'" */
static void text_open(sb_t *b, uint16_t x, uint16_t y)
{
    put_s(b, "TEXT(");
    put_u(b, x);
    put_s(b, ",");
    put_u(b, y);
    put_s(b, ",'");
}

static uint16_t finish(sb_t *b)
{
    if (b->full) {
        return 0;
    }
    b->buf[b->len] = '\0';
    return b->len;
}

/* ---- status screen ------------------------------------------------------ */

uint16_t kc_status_script(char *buf, uint16_t size, const kc_status_info_t *s,
                          uint16_t lw, uint16_t lh)
{
    sb_t b = { buf, size, 0, false };
    uint16_t y = 22, dy = (lh >= 120u) ? 11u : 10u;

    put_s(&b, "ROTATE(270)\nCLEAR(1)\n");

    /* Headline: the battery, white on black. INVERT goes last on that band. */
    text_open(&b, 4, 3);
    put_s(&b, "BATT ");
    put_volts(&b, s->mv);
    put_s(&b, "V ");
    put_u(&b, s->pct);
    put_s(&b, "%',scale=2)\nINVERT(0,0,");
    put_u(&b, lw);
    put_s(&b, ",19)\n");

    text_open(&b, 4, y);
    put_s(&b, "Find My: ");
    if (s->findmy_ok) {
        put_s(&b, "ON, every ");
        put_secs(&b, s->adv_ms);
        put_s(&b, " s");
    } else {
        put_s(&b, "NO KEY");
    }
    put_s(&b, "')\n");
    y = (uint16_t)(y + dy);

    text_open(&b, 4, y);
    put_s(&b, "Name: ");
    put_s(&b, s->name);
    put_s(&b, "')\n");
    y = (uint16_t)(y + dy);

    text_open(&b, 4, y);
    put_s(&b, "Pages: ");
    put_u(&b, s->pages);
    put_s(&b, "/");
    put_u(&b, s->slots);
    put_s(&b, "  Slideshow: ");
    if (s->slide_h == 0u) {
        put_s(&b, "off");
    } else if (s->slide_h % 24u == 0u) {
        put_u(&b, s->slide_h / 24u);
        put_s(&b, " d");
    } else {
        put_u(&b, s->slide_h);
        put_s(&b, " h");
    }
    put_s(&b, "')\n");
    y = (uint16_t)(y + dy);

    text_open(&b, 4, y);
    put_s(&b, s->elder ? "Mode: elder  " : "Mode: normal  ");
    put_s(&b, s->pw_set ? "Password: set" : "Password: NONE");
    put_s(&b, "')\n");
    y = (uint16_t)(y + dy);

    text_open(&b, 4, y);
    put_s(&b, "Temp: ");
    if (s->temp_ok) {
        put_i(&b, s->temp);
        put_s(&b, " C");
    } else {
        put_s(&b, "-");
    }
    put_s(&b, "  Up: ");
    if (s->uptime_h >= 24u) {
        put_u(&b, s->uptime_h / 24u);
        put_s(&b, "d ");
    }
    put_u(&b, s->uptime_h % 24u);
    put_s(&b, "h')\n");
    y = (uint16_t)(y + dy);

    text_open(&b, 4, y);
    put_s(&b, "FW: ");
    put_s(&b, s->ver);
    put_s(&b, "')\n");

    /* Footer: how to get into drawing mode. */
    put_s(&b, "LINE(0,");
    put_u(&b, (uint16_t)(lh - 19u));
    put_s(&b, ",");
    put_u(&b, lw);
    put_s(&b, ",");
    put_u(&b, (uint16_t)(lh - 19u));
    put_s(&b, ")\n");
    text_open(&b, 4, (uint16_t)(lh - 13u));
    put_s(&b, "Hold button ");
    put_secs(&b, s->long_ms);
    put_s(&b, " s to draw')\n");

    return finish(&b);
}

/* ---- drawing-mode screen ------------------------------------------------ */

uint16_t kc_draw_script(char *buf, uint16_t size, const char *name, bool pw_set,
                        uint16_t secs, uint16_t lw, uint16_t lh)
{
    sb_t b = { buf, size, 0, false };
    uint16_t x = (uint16_t)(KC_QR_X + KC_QR_SIZE * KC_QR_SCALE + 8u);
    uint16_t y0 = (lh >= 120u) ? 8u : 2u;

    (void)lw;
    put_s(&b, "ROTATE(270)\nCLEAR(1)\n");
    text_open(&b, x, y0);
    put_s(&b, "DRAWING',scale=2)\n");
    text_open(&b, x, (uint16_t)(y0 + 16u));
    put_s(&b, "MODE',scale=2)\n");

    text_open(&b, x, (uint16_t)(y0 + 36u));
    put_s(&b, "Scan the QR code,')\n");
    text_open(&b, x, (uint16_t)(y0 + 46u));
    put_s(&b, "then connect to:')\n");
    text_open(&b, x, (uint16_t)(y0 + 58u));
    put_s(&b, name);
    put_s(&b, "')\n");
    text_open(&b, x, (uint16_t)(y0 + 70u));
    put_s(&b, "Open for ");
    put_u(&b, secs / 60u);
    put_s(&b, " min')\n");
    text_open(&b, x, (uint16_t)(y0 + 80u));
    put_s(&b, "Press: cancel')\n");
    if (!pw_set) {
        text_open(&b, x, (uint16_t)(y0 + 91u));
        put_s(&b, "NO PASSWORD!')\n");
        put_s(&b, "INVERT(");
        put_u(&b, (uint16_t)(x - 2u));
        put_s(&b, ",");
        put_u(&b, (uint16_t)(y0 + 89u));
        put_s(&b, ",76,11)\n");
    }
    return finish(&b);
}

void kc_draw_qr(int16_t x, int16_t y, uint8_t scale)
{
    for (uint8_t r = 0; r < KC_QR_SIZE; r++) {
        for (uint8_t c = 0; c < KC_QR_SIZE; c++) {
            if (!(kc_qr_bits[r * KC_QR_ROW_BYTES + c / 8u] & (0x80u >> (c & 7u)))) {
                continue;
            }
            for (uint8_t dy = 0; dy < scale; dy++) {
                for (uint8_t dx = 0; dx < scale; dx++) {
                    epd_gfx_set_pixel((int16_t)(x + c * scale + dx),
                                      (int16_t)(y + r * scale + dy), 0);
                }
            }
        }
    }
}
