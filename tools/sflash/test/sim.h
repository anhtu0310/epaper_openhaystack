/* sim.h - host model of the DA14585 GPIO block plus a SPI NOR flash, wired
 * the way the e-paper tag wires it. Used to test stub.c without hardware. */
#ifndef SFLASH_SIM_H
#define SFLASH_SIM_H

#include <stdint.h>
#include "../stub/mbox.h"

uint16_t sim_rd16(uint32_t addr);
void     sim_wr16(uint32_t addr, uint16_t v);
mbox_t  *sim_mbox(void);
uint8_t *sim_buf(void);

/* --- test controls (also used from Python through ctypes) --- */
typedef struct {
    uint32_t erases;           /* sector erases performed                    */
    uint32_t pages;            /* page programs performed                    */
    uint32_t page_wraps;       /* a page program wrapped inside its page     */
    uint32_t panel_violations; /* flash clocked while panel CS was not high  */
    uint32_t ignored_cmds;     /* commands ignored (powered down / busy)     */
} sim_stats_t;

void        sim_reset(uint32_t flash_bytes, uint32_t jedec, int powered_down);
uint8_t    *sim_flash(void);
uint8_t    *sim_ram(void);           /* SysRAM image, 0x07FC0000 at index 0 */
uint32_t    sim_ram_size(void);
sim_stats_t*sim_stats(void);
void        sim_set_busy_polls(uint32_t n);  /* WIP stays set for n RDSRs   */
void        sim_set_wel_broken(int on);      /* WREN never sets WEL         */
void        sim_set_stuck(uint32_t addr);    /* this byte cannot be cleared */
void        sim_set_erase_ignored(int on);   /* erase silently does nothing */

void stub_init(void);
int  stub_poll(void);

#endif
