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
 * (KC_LONG_PRESS_MS, KC_ELDER_LONG_MS in elder mode) = drawing mode on/off.
 *
 * Settings, one 4 KiB sector at KC_SETTINGS_ADDR (after the 16 page slots):
 *
 *   +0   "KS01"                  magic
 *   +4   u16 slide_hours         slideshow step, hours; 0 = off
 *   +6   u8  elder               1 = elder/child contact mode on
 *   +7   u8  pw_set              1 = an owner password is set
 *   +8   u16 elder_mask          which slots are contact pages (bit n = slot n)
 *   +10  u8  home_normal         home page in normal mode; 0xFF = the lowest slot
 *   +11  u8  home_elder          home page in elder mode;  0xFF = the lowest slot
 *                                (firmware 2.0 wrote 0xFFFF here: "no home")
 *   +12  key[16]                 password key K (see kc_auth.h)
 *   +28  u32 crc32               IEEE CRC-32 of bytes 0..27
 *
 * An erased or damaged sector reads as "all defaults": slideshow off, normal
 * mode, no password.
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
#define KC_STATUS_PAGE      0xFEu       /* "page" number of the status screen */

#ifndef KC_SETTINGS_ADDR
#define KC_SETTINGS_ADDR    0x052000u   /* after the 16 page slots */
#endif
#define KC_SETTINGS_LEN     32u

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
/* Elder mode: a longer hold, so the wearer does not open drawing mode by
 * accident; and how long after a press the tag goes back to contact page 1. */
#ifndef KC_ELDER_LONG_MS
#define KC_ELDER_LONG_MS    5000u
#endif
#ifndef KC_ELDER_HOME_SECS
#define KC_ELDER_HOME_SECS  120u
#endif
/* Wrong passwords allowed per connection before the tag hangs up. */
#define KC_AUTH_TRIES       3u
/* Longest slideshow step accepted (the website offers up to 168 = 7 days). */
#define KC_SLIDE_MAX_H      720u

typedef enum {
    KC_OK = 0,
    KC_ERR_SLOT,        /* slot number out of range           */
    KC_ERR_SIZE,        /* bitmap does not fit / wrong panel  */
    KC_ERR_FLASH,       /* flash did not answer or verify     */
    KC_ERR_EMPTY,       /* no valid page in that slot         */
    KC_ERR_NOIMG,       /* save asked, but no uploaded image  */
    KC_ERR_BUSY,        /* still working on the previous one  */
    KC_ERR_AUTH,        /* password needed, or wrong password */
    KC_ERR_ARG,         /* bad command argument               */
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
/* The button cycle: the slots in mask in order starting at the home page,
 * then the status screen (KC_STATUS_PAGE) if with_status, then round again.
 * Order from home h: h, h+1, ... 15, 0, 1, ... h-1. A home that is not in
 * mask (or KC_NO_PAGE) means slot 0, i.e. plain ascending order. `from` may
 * be a slot, KC_STATUS_PAGE or KC_NO_PAGE (= start: the home page). Returns
 * KC_NO_PAGE only when there is nothing at all to show. */
uint8_t kc_cycle_next(uint16_t mask, uint8_t from, bool with_status, uint8_t home);

typedef struct {
    uint16_t slide_hours;   /* 0 = slideshow off */
    uint8_t  elder;         /* 1 = elder/child contact mode */
    uint8_t  pw_set;        /* 1 = owner password set */
    uint16_t elder_mask;    /* contact-page slots */
    uint8_t  home[2];       /* home page: [0] normal, [1] elder mode; KC_NO_PAGE = lowest */
    uint8_t  key[16];       /* password key K */
} kc_settings_t;
void kc_settings_defaults(kc_settings_t *s);
void kc_settings_encode(const kc_settings_t *s, uint8_t out[KC_SETTINGS_LEN]);
/* False (and *s = defaults) if the bytes are not a valid settings record. */
bool kc_settings_decode(const uint8_t in[KC_SETTINGS_LEN], kc_settings_t *s);

/* Commands a phone writes to the command characteristic, one per write:
 *   PAGE_SAVE(n) PAGE_SHOW(n) PAGE_DEL(n) PAGE_NEXT() SHOW_STATUS()
 *   AUTH(32 hex) SETPW(32 hex) SLIDE(hours) ELDER(on,mask)
 *   HOME(mode,slot)   mode 0 = normal, 1 = elder; slot 0-15, or 255 = none */
typedef enum {
    KC_CMD_NONE = 0,    /* not a keychain command: goes to the script parser */
    KC_CMD_BAD,         /* a keychain command with bad arguments */
    KC_CMD_SAVE, KC_CMD_SHOW, KC_CMD_DEL, KC_CMD_NEXT, KC_CMD_STATUS,
    KC_CMD_AUTH, KC_CMD_SETPW, KC_CMD_SLIDE, KC_CMD_ELDER, KC_CMD_HOME
} kc_cmd_id_t;
typedef struct {
    kc_cmd_id_t id;
    uint32_t    arg[2];
    uint8_t     hex[16];
} kc_cmd_t;
kc_cmd_id_t kc_parse_cmd(const uint8_t *v, uint16_t n, kc_cmd_t *c);

typedef enum { KC_BTN_NONE = 0, KC_BTN_SHORT, KC_BTN_LONG } kc_btn_event_t;
typedef struct {
    bool     active;        /* a press is being timed           */
    bool     long_sent;     /* KC_BTN_LONG already reported     */
    uint16_t held_ms;
    uint16_t long_ms;       /* hold this long = KC_BTN_LONG     */
} kc_btn_t;
/* The wake-up controller saw the pin go low (already debounced). */
void kc_btn_press(kc_btn_t *b, uint16_t long_ms);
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
/* Settings sector. load: defaults if missing; save: erase + write + verify. */
void     kc_settings_load(kc_settings_t *s);
kc_res_t kc_settings_save(const kc_settings_t *s);

/* Button: configure the pin (every wake), and start/handle presses. */
void kc_button_pin_config(void);
void kc_button_init(void (*on_short)(void), void (*on_long)(void));
/* Hold time for the next press (KC_LONG_PRESS_MS or KC_ELDER_LONG_MS). */
void kc_button_set_long_ms(uint16_t ms);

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
