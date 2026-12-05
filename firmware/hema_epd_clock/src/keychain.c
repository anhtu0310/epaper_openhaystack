/**
 * Keychain features: page store, button, keep-awake counter. See keychain.h.
 */
#include <string.h>
#include "keychain.h"
#include "findmy.h"         /* findmy_crc32 */

/* ======================================================================== */
/* Pure helpers                                                             */
/* ======================================================================== */

static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static uint16_t get16(const uint8_t *p)   { return (uint16_t)(p[0] | (p[1] << 8)); }

void kc_page_header(uint8_t hdr[KC_PAGE_HDR], uint16_t w, uint16_t h,
                    uint16_t len, uint32_t crc)
{
    memcpy(hdr, "PG01", 4);
    put16(&hdr[4], w);
    put16(&hdr[6], h);
    put16(&hdr[8], len);
    put16(&hdr[10], 0xFFFFu);
    put16(&hdr[12], (uint16_t)crc);
    put16(&hdr[14], (uint16_t)(crc >> 16));
}

bool kc_page_header_ok(const uint8_t hdr[KC_PAGE_HDR], uint16_t w, uint16_t h,
                       uint16_t len, uint32_t *crc)
{
    if (memcmp(hdr, "PG01", 4) != 0 || get16(&hdr[4]) != w || get16(&hdr[6]) != h
            || get16(&hdr[8]) != len || len == 0u || len > KC_PAGE_SECTOR - KC_PAGE_HDR) {
        return false;
    }
    *crc = (uint32_t)get16(&hdr[12]) | ((uint32_t)get16(&hdr[14]) << 16);
    return true;
}

uint8_t kc_next_page(uint16_t mask, uint8_t from)
{
    uint8_t start = (from >= KC_PAGE_SLOTS) ? 0u : (uint8_t)(from + 1u);

    for (uint8_t i = 0; i < KC_PAGE_SLOTS; i++) {
        uint8_t s = (uint8_t)((start + i) % KC_PAGE_SLOTS);
        if (mask & (1u << s)) {
            return s;
        }
    }
    return KC_NO_PAGE;
}

void kc_btn_press(kc_btn_t *b)
{
    b->active = true;
    b->long_sent = false;
    b->held_ms = KC_BTN_DEBOUNCE_MS;   /* the wake-up controller already saw this much */
}

kc_btn_event_t kc_btn_poll(kc_btn_t *b, bool pressed, uint16_t dt_ms)
{
    if (!b->active) {
        return KC_BTN_NONE;
    }
    if (pressed) {
        if (b->held_ms < 0xFFFFu - dt_ms) {
            b->held_ms = (uint16_t)(b->held_ms + dt_ms);
        }
        if (!b->long_sent && b->held_ms >= KC_LONG_PRESS_MS) {
            b->long_sent = true;
            return KC_BTN_LONG;
        }
        return KC_BTN_NONE;
    }
    b->active = false;
    return b->long_sent ? KC_BTN_NONE : KC_BTN_SHORT;
}

/* ======================================================================== */
/* On the tag                                                               */
/* ======================================================================== */
#ifndef KC_HOST_TEST

#include "gpio.h"
#include "wkupct_quadec.h"
#include "app_easy_timer.h"
#include "arch_api.h"
#include "spi_flash.h"
#include "epd_store.h"
#include "epd_ssd1680.h"    /* epd_width, epd_height, epd_buf_size */
#include "epd_gfx.h"        /* epd_framebuffer */

volatile kc_diag_t kc_diag = { 0, 0, 0, 0, KC_NONE, 0, 0 };

static uint16_t s_mask;

/* ---- page store ---------------------------------------------------------- */

static uint32_t slot_addr(uint8_t slot)
{
    return KC_PAGES_ADDR + (uint32_t)slot * KC_PAGE_SECTOR;
}

static bool flash_read(uint32_t addr, uint8_t *buf, uint32_t len)
{
    uint32_t got = 0;
    return spi_flash_read_data(buf, addr, len, &got) == SPI_FLASH_ERR_OK && got == len;
}

/* CRC of `len` bytes of flash, read through a small buffer. Bus held. */
static bool flash_crc(uint32_t addr, uint32_t len, uint32_t *crc)
{
    uint8_t buf[64];
    uint32_t c = 0;

    while (len) {
        uint32_t n = len < sizeof(buf) ? len : sizeof(buf);
        if (!flash_read(addr, buf, n)) {
            return false;
        }
        c = findmy_crc32(c, buf, n);
        addr += n;
        len -= n;
    }
    *crc = c;
    return true;
}

/* Is `slot` a valid page for this panel? Bus held. */
static bool slot_valid(uint8_t slot)
{
    uint8_t hdr[KC_PAGE_HDR];
    uint32_t want, got;

    return flash_read(slot_addr(slot), hdr, sizeof(hdr))
        && kc_page_header_ok(hdr, epd_width, epd_height, epd_buf_size, &want)
        && flash_crc(slot_addr(slot) + KC_PAGE_HDR, epd_buf_size, &got)
        && got == want;
}

void kc_pages_scan(void)
{
    uint16_t mask = 0;
    uint8_t n = 0;

    if (epd_store_flash_claim()) {
        for (uint8_t s = 0; s < KC_PAGE_SLOTS; s++) {
            if (slot_valid(s)) {
                mask |= (uint16_t)(1u << s);
                n++;
            }
        }
    }
    epd_store_flash_release();
    s_mask = mask;
    kc_diag.pages = n;
}

uint16_t kc_page_mask(void) { return s_mask; }

kc_res_t kc_page_load(uint8_t slot, uint8_t *fb)
{
    uint8_t hdr[KC_PAGE_HDR];
    uint32_t want;
    kc_res_t r;

    if (slot >= KC_PAGE_SLOTS) {
        return KC_ERR_SLOT;
    }
    if (!epd_store_flash_claim()) {
        epd_store_flash_release();
        return KC_ERR_FLASH;
    }
    if (!flash_read(slot_addr(slot), hdr, sizeof(hdr))) {
        r = KC_ERR_FLASH;
    } else if (!kc_page_header_ok(hdr, epd_width, epd_height, epd_buf_size, &want)) {
        r = KC_ERR_EMPTY;
    } else if (!flash_read(slot_addr(slot) + KC_PAGE_HDR, fb, epd_buf_size)) {
        r = KC_ERR_FLASH;
    } else {
        r = (findmy_crc32(0, fb, epd_buf_size) == want) ? KC_OK : KC_ERR_EMPTY;
    }
    epd_store_flash_release();
    return r;
}

kc_res_t kc_page_save(uint8_t slot, const uint8_t *fb)
{
    uint8_t hdr[KC_PAGE_HDR];
    uint32_t crc = findmy_crc32(0, fb, epd_buf_size);
    uint32_t got = 0, check = 0;
    kc_res_t r = KC_OK;

    if (slot >= KC_PAGE_SLOTS) {
        return KC_ERR_SLOT;
    }
    if (epd_buf_size == 0u || epd_buf_size > KC_PAGE_SECTOR - KC_PAGE_HDR) {
        return KC_ERR_SIZE;
    }
    kc_page_header(hdr, epd_width, epd_height, epd_buf_size, crc);

    if (!epd_store_flash_claim()) {
        r = KC_ERR_FLASH;
    } else if (spi_flash_block_erase(slot_addr(slot), SPI_FLASH_OP_SE) != SPI_FLASH_ERR_OK) {
        r = KC_ERR_FLASH;
    /* Bitmap first, header last: a save cut short leaves no magic. */
    } else if (spi_flash_write_data((uint8_t *)fb, slot_addr(slot) + KC_PAGE_HDR,
                                    epd_buf_size, &got) != SPI_FLASH_ERR_OK
               || got != epd_buf_size
               || !flash_crc(slot_addr(slot) + KC_PAGE_HDR, epd_buf_size, &check)
               || check != crc) {
        r = KC_ERR_FLASH;
    } else if (spi_flash_write_data(hdr, slot_addr(slot), sizeof(hdr), &got) != SPI_FLASH_ERR_OK
               || got != sizeof(hdr) || !slot_valid(slot)) {
        r = KC_ERR_FLASH;
    }
    epd_store_flash_release();

    if (r == KC_OK) {
        s_mask |= (uint16_t)(1u << slot);
    } else {
        s_mask &= (uint16_t)~(1u << slot);
    }
    return r;
}

kc_res_t kc_page_delete(uint8_t slot)
{
    kc_res_t r = KC_OK;

    if (slot >= KC_PAGE_SLOTS) {
        return KC_ERR_SLOT;
    }
    if (!epd_store_flash_claim()
            || spi_flash_block_erase(slot_addr(slot), SPI_FLASH_OP_SE) != SPI_FLASH_ERR_OK) {
        r = KC_ERR_FLASH;
    }
    epd_store_flash_release();
    s_mask &= (uint16_t)~(1u << slot);
    return r;
}

/* ---- keep awake ------------------------------------------------------------ */

static uint8_t s_holds;

void kc_awake_hold(void)
{
    if (s_holds++ == 0u) {
        arch_set_sleep_mode(ARCH_SLEEP_OFF);
    }
    kc_diag.awake_holds = s_holds;
}

void kc_awake_release(void)
{
    if (s_holds == 0u) {
        return;
    }
    if (--s_holds == 0u) {
        arch_set_sleep_mode(app_default_sleep_mode);
    }
    kc_diag.awake_holds = s_holds;
}

/* ---- button -------------------------------------------------------------- */

static kc_btn_t s_btn;
static volatile bool s_btn_edge;
static timer_hnd s_btn_timer = EASY_TIMER_INVALID_TIMER;
static void (*s_on_short)(void);
static void (*s_on_long)(void);

void kc_button_pin_config(void)
{
    GPIO_ConfigurePin((GPIO_PORT)KC_BTN_PORT_NUM, (GPIO_PIN)KC_BTN_PIN_NUM,
                      INPUT_PULLUP, PID_GPIO, true);
}

static bool btn_pressed(void)
{
    return !GPIO_GetPinStatus((GPIO_PORT)KC_BTN_PORT_NUM, (GPIO_PIN)KC_BTN_PIN_NUM);
}

static void btn_arm(void)
{
    wkupct_enable_irq(WKUPCT_PIN_SELECT(KC_BTN_PORT_NUM, KC_BTN_PIN_NUM),
                      WKUPCT_PIN_POLARITY(KC_BTN_PORT_NUM, KC_BTN_PIN_NUM, WKUPCT_PIN_POLARITY_LOW),
                      1, KC_BTN_DEBOUNCE_MS);
}

/* Interrupt context: only note it. The main loop does the rest. */
static void btn_isr(void)
{
    s_btn_edge = true;
}

static void btn_poll_cb(void)
{
    s_btn_timer = EASY_TIMER_INVALID_TIMER;

    switch (kc_btn_poll(&s_btn, btn_pressed(), KC_BTN_POLL_MS)) {
    case KC_BTN_SHORT:
        kc_diag.presses_short++;
        if (s_on_short) s_on_short();
        break;
    case KC_BTN_LONG:
        kc_diag.presses_long++;
        if (s_on_long) s_on_long();
        break;
    default:
        break;
    }
    if (s_btn.active) {
        s_btn_timer = app_easy_timer(KC_BTN_POLL_MS / 10u, btn_poll_cb);
    } else {
        btn_arm();          /* released: wait for the next press */
    }
}

void kc_button_init(void (*on_short)(void), void (*on_long)(void))
{
    s_on_short = on_short;
    s_on_long = on_long;
    wkupct_register_callback(btn_isr);
    btn_arm();
}

arch_main_loop_callback_ret_t kc_on_system_powered(void)
{
    if (s_btn_edge) {
        s_btn_edge = false;
        if (!s_btn.active && s_btn_timer == EASY_TIMER_INVALID_TIMER) {
            kc_btn_press(&s_btn);
            s_btn_timer = app_easy_timer(KC_BTN_POLL_MS / 10u, btn_poll_cb);
        }
    }
    return GOTO_SLEEP;
}

void kc_going_to_sleep(sleep_mode_t mode)
{
    (void)mode;
    kc_diag.sleeps++;
}

#endif /* !KC_HOST_TEST */
