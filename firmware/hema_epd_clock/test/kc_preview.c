/*
 * kc_preview.c - draw the keychain's status and drawing-mode screens on the
 * PC, with the real firmware renderer, and save them as PGM pictures.
 *
 *   make -C firmware/hema_epd_clock/test preview
 *   ./kc_preview <out-dir> [--panel low|high]
 *
 * Writes <out-dir>/status.pgm, status_elder.pgm and draw.pgm, landscape, as
 * the screen shows them. Exits non-zero if the renderer reported a problem in
 * any script (an unknown command, a bad argument), so it doubles as a test.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "epd_cmdparser.h"
#include "epd_gfx.h"
#include "kc_screens.h"
#include "kc_qr.h"

uint16_t epd_width, epd_height, epd_width_bytes, epd_buf_size;

static void set_panel(uint16_t w, uint16_t h)
{
    epd_width = w;
    epd_height = h;
    epd_width_bytes = (uint16_t)((w + 7) / 8);
    epd_buf_size = (uint16_t)(epd_width_bytes * h);
}

static int run(const char *script, uint16_t len, const char *what)
{
    uint8_t st[EPD_STATUS_LEN];

    if (len == 0) {
        fprintf(stderr, "%s: script did not fit its buffer\n", what);
        return 1;
    }
    epd_cmd_begin_batch();
    epd_cmd_feed((const uint8_t *)script, len);
    epd_cmd_run();
    epd_cmd_status(st);
    if (st[4] != 0) {
        fprintf(stderr, "%s: renderer reported %u problem(s), first code %u on line %u\n%s\n",
                what, st[4], st[1], st[2] | (st[3] << 8), script);
        return 1;
    }
    printf("%s: %u bytes of script, OK\n", what, len);
    return 0;
}

/* Landscape view: x across the long side. Native px = y, py = H-1-x. */
static int save(const char *dir, const char *file)
{
    char path[512];
    FILE *f;
    uint16_t lw = epd_height, lh = epd_width;

    snprintf(path, sizeof(path), "%s/%s", dir, file);
    f = fopen(path, "wb");
    if (!f) {
        perror(path);
        return 1;
    }
    fprintf(f, "P5\n%u %u\n255\n", lw, lh);
    for (uint16_t y = 0; y < lh; y++) {
        for (uint16_t x = 0; x < lw; x++) {
            uint16_t px = y, py = (uint16_t)(epd_height - 1 - x);
            uint8_t bit = epd_framebuffer[py * epd_width_bytes + px / 8] & (0x80 >> (px & 7));
            fputc(bit ? 255 : 0, f);
        }
    }
    fclose(f);
    return 0;
}

int main(int argc, char **argv)
{
    static char buf[1024];
    uint16_t n;
    int bad = 0;
    kc_status_info_t s = {
        .mv = 2948, .pct = 87, .temp = 24, .temp_ok = true, .findmy_ok = true,
        .adv_ms = 2000, .name = "Tag-123ABC", .pages = 0, .slots = 16,
        .slide_h = 6, .elder = false, .pw_set = true, .uptime_h = 76,
        .long_ms = 1500, .ver = "kc 2.0 Dec  6 2026",
    };

    if (argc < 2) {
        fprintf(stderr, "usage: %s <out-dir> [--panel low|high]\n", argv[0]);
        return 2;
    }
    set_panel(104, 212);
    if (argc > 3 && strcmp(argv[2], "--panel") == 0 && strcmp(argv[3], "high") == 0) {
        set_panel(122, 250);
    }

    n = kc_status_script(buf, sizeof(buf), &s, epd_height, epd_width);
    bad |= run(buf, n, "status");
    bad |= save(argv[1], "status.pgm");

    s.elder = true; s.pw_set = false; s.slide_h = 48; s.temp_ok = false;
    s.findmy_ok = false; s.long_ms = 5000; s.mv = 2512; s.pct = 9; s.uptime_h = 5;
    n = kc_status_script(buf, sizeof(buf), &s, epd_height, epd_width);
    bad |= run(buf, n, "status (elder, no key)");
    bad |= save(argv[1], "status_elder.pgm");

    n = kc_draw_script(buf, sizeof(buf), "Tag-123ABC", false, 180, epd_height, epd_width);
    bad |= run(buf, n, "draw");
    kc_draw_qr(KC_QR_X, KC_QR_Y, KC_QR_SCALE);
    bad |= save(argv[1], "draw.pgm");

    /* The QR must fit the screen with room for its text. */
    if (KC_QR_Y + KC_QR_SIZE * KC_QR_SCALE > epd_width) {
        fprintf(stderr, "QR is taller than the screen\n");
        bad = 1;
    }
    return bad;
}
