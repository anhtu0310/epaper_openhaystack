/**
 * Keychain features on top of ESL-213: stored picture pages, the button, and
 * the "keep awake" counter that lets the chip sleep the rest of the time.
 *
 * Page store, in the external SPI flash: KC_PAGE_SLOTS sectors of 4 KiB from
 * KC_PAGES_ADDR. One page per sector:
 *
 *   +0   "PG01"                  magic (written LAST, so a torn save is empty)
 *   +4   u16 width, u16 height   panel pixels the bitmap is for (native)
 *   +8   u16 length              bitmap bytes (= epd_buf_size)
 *   +10  u16 reserved 0xFFFF
 *   +12  u32 crc32               IEEE/zlib CRC-32 of the bitmap
 *   +16  bitmap                  the panel framebuffer, as uploaded
 *
 * Button (P0_4 to GND, internal pull-up): short press = next page, long press
 * (KC_LONG_PRESS_MS) = drawing mode on/off.
 */
#ifndef KEYCHAIN_H_
#define KEYCHAIN_H_

#include <stdint.h>
#include <stdbool.h>

#ifndef KC_PAGES_ADDR
#define KC_PAGES_ADDR       0x042000u   /* after the Find My keys at 0x041000 */
#endif
#define KC_PAGE_SLOTS       16u
#define KC_PAGE_SECTOR      0x1000u
#define KC_PAGE_HDR         16u
#define KC_NO_PAGE          0xFFu

#define KC_BTN_PORT_NUM     0           /* P0_4 */
#define KC_BTN_PIN_NUM      4
#define KC_BTN_POLL_MS      50u
#define KC_BTN_DEBOUNCE_MS  30u
#ifndef KC_LONG_PRESS_MS
#define KC_LONG_PRESS_MS    1500u
#endif
/* Drawing mode: connectable this long, then back to Find My. */
#ifndef KC_DRAW_SECS
#define KC_DRAW_SECS        180u
#endif

typedef enum {
    KC_OK = 0,
    KC_ERR_SLOT,        /* slot number out of range           */
    KC_ERR_SIZE,        /* bitmap does not fit / wrong panel  */
    KC_ERR_FLASH,       /* flash did not answer or verify     */
    KC_ERR_EMPTY,       /* no valid page in that slot         */
    KC_ERR_NOIMG,       /* save asked, but no uploaded image  */
    KC_ERR_BUSY,        /* still working on the previous one  */
    KC_PENDING = 0xFE,  /* queued, not run yet                */
    KC_NONE = 0xFF
} kc_res_t;

/* ---- pure helpers (host-tested) ---------------------------------------- */

void kc_page_header(uint8_t hdr[KC_PAGE_HDR], uint16_t w, uint16_t h,
                    uint16_t len, uint32_t crc);
/* True if hdr is a page for a w x h panel with a len-byte bitmap; *crc gets
 * the stored CRC. */
bool kc_page_header_ok(const uint8_t hdr[KC_PAGE_HDR], uint16_t w, uint16_t h,
                       uint16_t len, uint32_t *crc);
/* Next slot after `from` that is set in mask, wrapping; `from` = KC_NO_PAGE
 * starts at slot 0. KC_NO_PAGE if mask is empty. */
uint8_t kc_next_page(uint16_t mask, uint8_t from);

typedef enum { KC_BTN_NONE = 0, KC_BTN_SHORT, KC_BTN_LONG } kc_btn_event_t;
typedef struct {
    bool     active;        /* a press is being timed           */
    bool     long_sent;     /* KC_BTN_LONG already reported     */
    uint16_t held_ms;
} kc_btn_t;
/* The wake-up controller saw the pin go low (already debounced). */
void kc_btn_press(kc_btn_t *b);
/* Called every KC_BTN_POLL_MS while active. Reports LONG once, as soon as
 * the threshold passes; SHORT on a release before it. Clears `active` on
 * release. */
kc_btn_event_t kc_btn_poll(kc_btn_t *b, bool pressed, uint16_t dt_ms);

/* ---- on the tag --------------------------------------------------------- */
#ifndef KC_HOST_TEST
/* Page store. Each call claims and releases the flash bus itself. */
void     kc_pages_scan(void);
uint16_t kc_page_mask(void);
kc_res_t kc_page_load(uint8_t slot, uint8_t *fb);
kc_res_t kc_page_save(uint8_t slot, const uint8_t *fb);
kc_res_t kc_page_delete(uint8_t slot);

/* Button: configure the pin (every wake), and start/handle presses. */
void kc_button_pin_config(void);
void kc_button_init(void (*on_short)(void), void (*on_long)(void));

/* Keep-awake counter: while > 0 the chip does not enter extended sleep. */
void kc_awake_hold(void);
void kc_awake_release(void);

/* user_app_main_loop_callbacks hooks */
#include "arch_api.h"
arch_main_loop_callback_ret_t kc_on_system_powered(void);
void kc_going_to_sleep(sleep_mode_t mode);

/* Readable over SWD (symbol kc_diag). */
typedef struct {
    uint32_t sleeps;        /* extended-sleep entries                  */
    uint16_t presses_short;
    uint16_t presses_long;
    uint8_t  awake_holds;   /* current keep-awake count                */
    uint8_t  last_result;   /* last page operation, kc_res_t           */
    uint8_t  pages;         /* valid pages after the last scan         */
    uint8_t  reserved;
} kc_diag_t;
extern volatile kc_diag_t kc_diag;
#endif

#endif /* KEYCHAIN_H_ */
