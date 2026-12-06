/**
 * The two screens the tag draws itself (everything else is a picture the
 * phone made):
 *
 *   status screen   battery, Find My, name, pages, slideshow, mode, password,
 *                   temperature, uptime, firmware. Shown when no picture is
 *                   stored, and as the last stop of the button cycle.
 *   drawing screen  "DRAWING MODE", the QR code of the website, the tag's
 *                   name, and a warning if no password is set.
 *
 * Both are built as a script in the tag's drawing language (see
 * epd/epd_cmdparser.h) and run by the normal renderer. The QR code is drawn
 * on top afterwards by kc_draw_qr(), from kc_qr.h (tools/make_qr.py).
 *
 * Pure C: previewed on the PC with test/kc_preview.c (make -C test preview).
 * To change a layout, edit kc_screens.c and look at the preview.
 */
#ifndef KC_SCREENS_H_
#define KC_SCREENS_H_

#include <stdint.h>
#include <stdbool.h>

/* Where the QR goes on the landscape screen: 29 modules x 3 px = 87 px. */
#define KC_QR_X       8
#define KC_QR_Y       8
#define KC_QR_SCALE   3

typedef struct {
    uint16_t    mv;          /* battery, millivolts                   */
    uint8_t     pct;         /* battery, percent                      */
    int8_t      temp;        /* panel temperature, deg C              */
    bool        temp_ok;     /* temp is a real reading                */
    bool        findmy_ok;   /* a valid Find My key is loaded         */
    uint16_t    adv_ms;      /* Find My packet interval               */
    const char *name;        /* "Tag-XXXXXX"                          */
    uint8_t     pages;       /* stored pages                          */
    uint8_t     slots;       /* page slots in total                   */
    uint16_t    slide_h;     /* slideshow step in hours, 0 = off      */
    bool        elder;       /* elder/child contact mode              */
    bool        pw_set;      /* owner password set                    */
    uint32_t    uptime_h;    /* hours since power-up                  */
    uint16_t    long_ms;     /* hold time for drawing mode            */
    const char *ver;         /* firmware version text                 */
} kc_status_info_t;

/* Both return the script length (0 if buf was too small). lw x lh is the
 * landscape size: 212 x 104 on the A41 panel, 250 x 122 on the large one. */
uint16_t kc_status_script(char *buf, uint16_t size, const kc_status_info_t *s,
                          uint16_t lw, uint16_t lh);
uint16_t kc_draw_script(char *buf, uint16_t size, const char *name, bool pw_set,
                        uint16_t secs, uint16_t lw, uint16_t lh);

/* Draw the website QR code with its top-left corner at (x, y), each module a
 * scale x scale square. Uses the current rotation, so call it after the
 * script (which sets ROTATE(270)) has run. */
void kc_draw_qr(int16_t x, int16_t y, uint8_t scale);

#endif /* KC_SCREENS_H_ */
