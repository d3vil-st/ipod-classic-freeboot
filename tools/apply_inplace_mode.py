#!/usr/bin/env python3
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The DUALBOOT_INPLACE main() below is adapted from the installer main() in
# Rockbox's utils/mks5lboot/dualboot/dualboot.c, Copyright (C) 2015 by
# Cástor Muñoz (GPL-2.0-or-later).
"""Add the DUALBOOT_INPLACE build variant to the Rockbox dualboot.

Edits two files inside the submodule's mks5lboot/dualboot/:
  * `Makefile`     — new OPT_/SRC_/INC_ definitions for `inplace_ipod6g`
  * `dualboot.c`   — a DUALBOOT_INPLACE `main()` that reads the OF out
                     of NOR, runs `onb_patch_body()` on it, re-signs,
                     and writes it back to the SAME NOR offset without
                     installing a Rockbox stage1.

Idempotent: self-skips when the variant is already present.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MAKEFILE = REPO / "rockbox/utils/mks5lboot/dualboot/Makefile"
DUALBOOT = REPO / "rockbox/utils/mks5lboot/dualboot/dualboot.c"
MARKER = "DUALBOOT_INPLACE"


MAKEFILE_ANCHOR = "\nCFLAGS = "
MAKEFILE_INSERT = """\

# In-place ONB patcher (DUALBOOT_INPLACE). Reads the existing OF from
# NOR, runs onb_patch_body() on it, re-signs, and writes it back to
# the SAME NOR offset -- without installing a Rockbox stage1
# bootloader in front of it. Packaged as a one-shot DFU via
# `mks5lboot --mkdfu-raw`. Kept out of LOADERS/BOOTBINS; build:
#   make CONFIGDIR_ipod6g=<dir> build/dualboot_inplace_ipod6g.arm-bin
OPT_inplace_ipod6g = -DDUALBOOT_INPLACE $(OPT_ipod6g)
SRC_inplace_ipod6g = $(addprefix $(FW8702)/ipod6g/, piezo-6g.c)
INC_inplace_ipod6g = -I$(FW8702)/ipod6g -I$(CONFIGDIR_ipod6g)
"""

# Insert the new main() in front of the installer main() path.
DUALBOOT_ANCHOR = "#else\n/* Install RB bootloader */\n"
DUALBOOT_INSERT = """\
#elif defined(DUALBOOT_INPLACE)
/* In-place ONB patcher: read the OF out of NOR, patch it with
 * onb_patch_body(), re-sign, and write it back to the SAME NOR offset.
 * No Rockbox stage1 bootloader is installed at all. If a stage1 was
 * previously installed (dualboot layout), it is left alone and the OF
 * is patched behind it; otherwise the OF at NORBOOT_OFF is patched in
 * place. Patch set lives in onb_patch_data.h. */
static uint32_t get_uint32le(unsigned char *p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | (p[3] << 24);
}

void main(void)
{
    uint16_t *status = happy;
    struct Im3Info *hinfo;
    void *fw_addr;
    int of_nor_off;

    usec_timer_init();
    piezo_seq(alive);
    spi_clkdiv(SPI_PORT, 4); /* SPI clock = 27/5 MHz. */

    hinfo = (struct Im3Info*)OF_LOADADDR;
    fw_addr = (void*)hinfo + IM3HDR_SZ;

    if (im3_read(NORBOOT_OFF, hinfo, fw_addr) != 0) {
        status = sad;
        goto bye;
    }

    of_nor_off = NORBOOT_OFF;
    if (identify_fw(hinfo) == FW_RB) {
        of_nor_off = NORBOOT_OFF + im3_nor_sz(hinfo);
        if ((im3_read(of_nor_off, hinfo, fw_addr) != 0)
                                || (identify_fw(hinfo) == FW_RB)) {
            status = sad;
            goto bye;
        }
    }

    if (!onb_patch_body(fw_addr, get_uint32le(hinfo->data_sz))) {
        status = sad;
        goto bye;
    }

    im3_sign(HWKEYAES_UKEY, fw_addr, get_uint32le(hinfo->data_sz),
                hinfo->u.enc12.data_sign);
    im3_sign(HWKEYAES_UKEY, hinfo, IM3INFOSIGN_SZ, hinfo->info_sign);

    if (!im3_write(of_nor_off, hinfo)) {
        status = fatal;
    }

bye:
    while (USEC_TIMER < 2000000);
    piezo_seq(status);
    WDTCON = 0x100000;
    while (1);
}

"""


def _replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    if old not in text:
        raise RuntimeError(f"anchor not found in {path}")
    path.write_text(text.replace(old, new, 1))


def apply(makefile: Path = MAKEFILE, dualboot: Path = DUALBOOT, *, verbose: bool = True) -> bool:
    """Add the DUALBOOT_INPLACE variant to `makefile` and `dualboot`.

    Returns True if the files were modified, False if the variant was
    already present. Raises RuntimeError if an anchor is missing.
    """
    if MARKER in makefile.read_text():
        if verbose:
            print(f"{makefile.name}: {MARKER} already present; skipping")
        return False
    _replace_once(makefile, MAKEFILE_ANCHOR, MAKEFILE_INSERT + MAKEFILE_ANCHOR)
    _replace_once(dualboot, DUALBOOT_ANCHOR, DUALBOOT_INSERT + DUALBOOT_ANCHOR)
    if verbose:
        print(f"{MARKER} added to {makefile.name} and {dualboot.name}")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--makefile", type=Path, default=MAKEFILE)
    ap.add_argument("--dualboot", type=Path, default=DUALBOOT)
    args = ap.parse_args()
    for p in (args.makefile, args.dualboot):
        if not p.exists():
            sys.exit(f"error: {p} not found (run setup.sh to apply patches/0001 first)")
    apply(args.makefile, args.dualboot)
    return 0


if __name__ == "__main__":
    sys.exit(main())
