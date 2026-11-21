#!/usr/bin/env python3
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
"""Add the DUALBOOT_FLSHPATCH build variant: a one-shot DFU that patches
one NOR flsh file in place (the `disk` image of button Disk Mode, for
bluewheel's LBA48 port), driven by a patch blob appended to the .dfu.

Edits inside the submodule's mks5lboot/dualboot/:
  * installs tools/flsh_patch/flsh_patch.{c,h};
  * `Makefile`     -- flsh_patch.c in SOURCES, OPT_/SRC_/INC_ for
                      `flshpatch_ipod6g`;
  * `dualboot.lds` -- the .flsh_slot section at the end of the image (no
                      effect on images that don't link flsh_patch.c);
  * `dualboot.c`   -- the flsh_io helpers and flsh_step(), a
                      DUALBOOT_FLSHPATCH main(), and in DUALBOOT_INPLACE
                      (install.dfu) the same step for a stock 1.1.2 ONB.

Idempotent: each edit self-skips when already present.
"""
from __future__ import annotations

import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "tools" / "flsh_patch"
DB = REPO / "rockbox" / "utils" / "mks5lboot" / "dualboot"
MARKER = "DUALBOOT_FLSHPATCH"

MAKEFILE_ANCHOR = "\nCFLAGS = "
MAKEFILE_INSERT = """\

# NOR flsh file patcher (DUALBOOT_FLSHPATCH). Patches one file of the NOR
# flsh area (e.g. `disk`) from a blob that the host appends to the .dfu;
# see tools/flsh_patch/flsh_patch.h. Kept out of LOADERS/BOOTBINS; build:
#   make CONFIGDIR_ipod6g=<dir> dualboot_flshpatch_ipod6g.arm-bin
OPT_flshpatch_ipod6g = -DDUALBOOT_FLSHPATCH $(OPT_ipod6g)
SRC_flshpatch_ipod6g = $(addprefix $(FW8702)/ipod6g/, piezo-6g.c)
INC_flshpatch_ipod6g = -I$(FW8702)/ipod6g -I$(CONFIGDIR_ipod6g)
# The same with FLSH_PROBE: never writes NOR, beeps the result code.
OPT_flshprobe_ipod6g = -DDUALBOOT_FLSHPATCH -DFLSH_PROBE $(OPT_ipod6g)
SRC_flshprobe_ipod6g = $(SRC_flshpatch_ipod6g)
INC_flshprobe_ipod6g = $(INC_flshpatch_ipod6g)
"""

LDS_ANCHOR = "        . = ALIGN(16);\n        *(.im3info.data*)\n"
LDS_INSERT = """\
        /* flsh patch slot (flsh_patch.h): the last 16 bytes of the
           image; the host fills it in when it appends a blob */
        . = ALIGN(16);
        *(.flsh_slot*)
"""

DUALBOOT_ANCHOR = "#else\n/* Install RB bootloader */\n"
DUALBOOT_INSERT = """\
#elif defined(DUALBOOT_FLSHPATCH)
/* NOR flsh file patcher: apply the blob the host put in this DFU (see
 * flsh_patch.h) to one file of the NOR flsh area. Refuses, with NOR
 * untouched, unless the file decrypts and verifies and is exactly the
 * image the blob was made for. */
#ifdef FLSH_PROBE
/* probe: a refusal -n beeps n times, low and countable */
static uint16_t code_beeps[3 * 16 + 1];

static uint16_t *count_beeps(int n)
{
    int i;
    for (i = 0; i < n && i < 16; i++) {
        code_beeps[3 * i] = 2000;
        code_beeps[3 * i + 1] = 150;
        code_beeps[3 * i + 2] = 350;
    }
    code_beeps[3 * i] = 0;
    return code_beeps;
}
#endif

void main(void)
{
    uint16_t *status = patch_skipped;
    int rc;

    usec_timer_init();
    piezo_seq(alive);
    spi_clkdiv(SPI_PORT, 4); /* SPI clock = 27/5 MHz. */

    rc = flsh_step(FLSH_IRAM_END);
    if (rc == FLSH_PATCHED || rc == FLSH_WOULD_PATCH)
        status = happy;
    else if (rc == FLSH_ALREADY)
        status = flsh_already;
    else if (rc <= FLSH_ERR_WRITE)
        status = fatal;
#ifdef FLSH_PROBE
    else if (rc == FLSH_NO_BLOB)
        status = count_beeps(1);
    else
        status = count_beeps(-rc);
#endif

    while (USEC_TIMER < 2000000);
    piezo_seq(status);
    WDTCON = 0x100000;
    while (1);
}

"""

# Shared by the standalone patcher and the in-place ONB installer.
HELPERS_ANCHOR = "#ifdef DUALBOOT_UNINSTALL\n/* Uninstall RB bootloader */\n"
HELPERS_INSERT = """\
#if defined(DUALBOOT_FLSHPATCH) || defined(DUALBOOT_INPLACE)
/* NOR flsh file patching (tools/flsh_patch in freeboot): the hardware
 * side of struct flsh_io, and the step both DFUs run. */
#include "flsh_patch.h"

#define FLSH_IRAM_END   (IRAM_ORIG + IRAM_SIZE)
#define FLSH_NO_BLOB    100
/* the file was already the patched image: two short beeps */
static uint16_t flsh_already[] = { 1000,100,100, 1000,100,0, 0 };

static void io_nor_read(uint32_t addr, uint32_t size, void *buf)
{
    bootflash_init(SPI_PORT);
    bootflash_read(SPI_PORT, addr, size, buf);
    bootflash_close(SPI_PORT);
}

static int io_nor_write(uint32_t addr, void *buf, uint32_t size)
{
    int ok;
    bootflash_init(SPI_PORT);
    bootflash_write(SPI_PORT, addr, buf, size);
    ok = !(bootflash_compare(SPI_PORT, addr, buf, size) & 1);
    bootflash_close(SPI_PORT);
    return ok;
}

static void io_aes(int encrypt, uint32_t keyidx, void *data, uint32_t size)
{
    hwkeyaes(encrypt ? HWKEYAES_ENCRYPT : HWKEYAES_DECRYPT, keyidx, data, size);
}

/* The SHA-1 engine one block at a time: the sequence of Rockbox's sha1()
 * (crypto-s5l8702.c), which hashes a whole buffer in one call. Words go in
 * as little-endian loads of the bytes, as sha1() does; the result registers
 * read the same way give the digest bytes, so h[i] is their byte swap. */
static void io_sha_block(int first, const uint8_t *b)
{
    int i;
    if (first) {
        clockgate_enable(CLOCKGATE_SHA, true);
        SHA1RESET = 1;
        while (SHA1CONFIG & 1);
        SHA1RESET = 0;
        SHA1CONFIG = 0;
    }
    for (i = 0; i < 16; i++)
        SHA1DATAIN[i] = b[4 * i] | (b[4 * i + 1] << 8) | (b[4 * i + 2] << 16)
                        | ((uint32_t)b[4 * i + 3] << 24);
    SHA1CONFIG |= 2;
    while (SHA1CONFIG & 1);
    SHA1CONFIG |= 8;
}

static void io_sha_state(uint32_t h[5])
{
    int i;
    for (i = 0; i < 5; i++) {
        uint32_t r = SHA1RESULT[i];
        h[i] = (r >> 24) | ((r >> 8) & 0xff00) | ((r << 8) & 0xff0000) | (r << 24);
    }
    clockgate_enable(CLOCKGATE_SHA, false);
}

/* Run the blob in this image's slot, with work memory between the blob and
 * `limit`. FLSH_NO_BLOB when the host put none in. */
static int flsh_step(uint32_t limit)
{
#ifdef FLSH_PROBE
    static const struct flsh_io io = {
        io_nor_read, 0, io_aes, io_sha_block, io_sha_state
    };
#else
    static const struct flsh_io io = {
        io_nor_read, io_nor_write, io_aes, io_sha_block, io_sha_state
    };
#endif
    const uint8_t *blob;
    uint32_t size, work;

    blob = flsh_slot_blob(&size);
    if (!blob)
        return FLSH_NO_BLOB;
    work = ((uint32_t)blob + size + 63) & ~63u;
    if (work + FLSH_WORK_SIZE > limit)
        return FLSH_ERR_SPACE;
    return flsh_patch_run(&io, blob, size, (uint8_t *)work, limit - work);
}
#endif

"""

# install.dfu (DUALBOOT_INPLACE): patch the flsh file too, only when the ONB
# is a stock 1.1.2 one (of_sha[0]) and the host put a blob in. Before the
# ONB patch, so a refused ONB patch doesn't skip it; its result plays after
# the ONB's: a second happy chord patched (or already), the three descending
# tones refused (nothing written), fatal on a failed write.
INPLACE_STEP_ANCHOR = """\
    if (!onb_patch_body(fw_addr, get_uint32le(hinfo->data_sz))) {
        status = patch_skipped;
        goto bye;
    }
"""
INPLACE_STEP_INSERT = """\
    if (identify_fw(hinfo) == 0 /* v1.1.2 */) {
        /* the OF is in IRAM1: work memory stays below it */
        int rc = flsh_step(IRAM1_ORIG);
        if (rc == FLSH_PATCHED || rc == FLSH_ALREADY)
            flsh_status = happy;
        else if (rc <= FLSH_ERR_WRITE)
            flsh_status = fatal;
        else if (rc != FLSH_NO_BLOB)
            flsh_status = patch_skipped;
    }

"""
INPLACE_TONE_ANCHOR = """\
    if (!im3_write(of_nor_off, hinfo)) {
        status = fatal;
    }

bye:
    while (USEC_TIMER < 2000000);
    piezo_seq(status);
"""
INPLACE_TONE_INSERT = """\
    if (flsh_status) {
        udelay(500000);
        piezo_seq(flsh_status);
    }
"""
INPLACE_DECL_ANCHOR = """\
void main(void)
{
    uint16_t *status = happy;
    struct Im3Info *hinfo;
    void *fw_addr;
    int of_nor_off;
"""
INPLACE_DECL_INSERT = """\
    uint16_t *flsh_status = 0;
"""


def _edit(path: Path, marker: str, anchor: str, insert: str, before: bool) -> bool:
    text = path.read_text()
    if marker in text:
        return False
    if anchor not in text:
        raise RuntimeError(f"anchor not found in {path}")
    new = insert + anchor if before else anchor + insert
    path.write_text(text.replace(anchor, new, 1))
    return True


def main() -> None:
    if not DB.exists():
        raise SystemExit(f"dualboot dir not found: {DB} (run setup.sh first)")
    shutil.copy2(SRC / "flsh_patch.c", DB / "flsh_patch.c")
    shutil.copy2(SRC / "flsh_patch.h", DB / "flsh_patch.h")
    mk = DB / "Makefile"
    text = mk.read_text()
    if "flsh_patch.c" not in text:
        if "dualboot.c onb_patch.c" not in text:
            raise RuntimeError(f"SOURCES anchor not found in {mk}")
        mk.write_text(text.replace("dualboot.c onb_patch.c",
                                   "dualboot.c onb_patch.c flsh_patch.c", 1))
    _edit(mk, MARKER, MAKEFILE_ANCHOR, MAKEFILE_INSERT, before=True)
    _edit(DB / "dualboot.lds", ".flsh_slot", LDS_ANCHOR, LDS_INSERT, before=True)
    db = DB / "dualboot.c"
    _edit(db, MARKER, DUALBOOT_ANCHOR, DUALBOOT_INSERT, before=True)
    _edit(db, "static int flsh_step(", HELPERS_ANCHOR, HELPERS_INSERT, before=True)
    text = db.read_text()
    if "flsh_status" not in text:
        # only inside the in-place installer's main(): the install main has
        # the same onb_patch_body() block
        a = text.index("#elif defined(DUALBOOT_INPLACE)")
        b = text.index("#elif defined(DUALBOOT_FLSHPATCH)", a)
        seg = text[a:b]
        for anchor, insert, before in ((INPLACE_STEP_ANCHOR, INPLACE_STEP_INSERT, True),
                                       (INPLACE_TONE_ANCHOR, INPLACE_TONE_INSERT, False),
                                       (INPLACE_DECL_ANCHOR, INPLACE_DECL_INSERT, False)):
            if seg.count(anchor) != 1:
                raise RuntimeError(f"in-place anchor not found once in {db}:\n{anchor}")
            seg = seg.replace(anchor, insert + anchor if before else anchor + insert, 1)
        db.write_text(text[:a] + seg + text[b:])
    print(f"{MARKER} variant applied to {DB}")


if __name__ == "__main__":
    main()
