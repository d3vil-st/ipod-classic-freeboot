#!/usr/bin/env python3
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-2.0-or-later
"""Make the dualboot installer's piezo feedback honest about patch refusals.

The stock DUALBOOT_INSTALL path writes stage1 + OF to NOR regardless of
whether `onb_patch_body()` actually applied the patch, only skipping the
re-sign step when it returned 0. The user still hears the 'happy' tone
even though no modified OF ended up in NOR.

This script edits dualboot.c (after patch 0001 and
`apply_inplace_mode.py` have run) to:
  * add a distinct `patch_skipped` tone sequence
  * fail-closed in DUALBOOT_INSTALL (abort BEFORE any NOR write when
    the patch refused)
  * use `patch_skipped` instead of `sad` in DUALBOOT_INPLACE

Idempotent: self-skips when the honest-piezo tone is already present.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TARGET = REPO / "rockbox/utils/mks5lboot/dualboot/dualboot.c"
MARKER = "patch_skipped"


# 1) Add the new tone sequence next to the other `uint16_t`-array tones.
TONES_OLD = """static uint16_t happy[] = { 1000,100,0, 500,150,0, 0 };
static uint16_t fatal[] = { 3000,500,500, 3000,500,500, 3000,500,0, 0 };"""
TONES_NEW = """static uint16_t happy[] = { 1000,100,0, 500,150,0, 0 };
/* ONB-patch refused by onb_patch_body(): three descending wah-wah tones,
 * distinct from both happy and fatal/sad. Flashed whenever onb_patch_body()
 * returns 0 (e.g., stock-content mismatch, unexpected FFS layout, resize
 * refused). The installer aborts BEFORE any NOR write when this fires,
 * so a pristine iPod stays pristine. Hearing this tone means no modified
 * OF ended up in NOR. */
static uint16_t patch_skipped[] = { 500,200,100, 1000,200,100, 2000,300,0, 0 };
static uint16_t fatal[] = { 3000,500,500, 3000,500,500, 3000,500,0, 0 };"""

# 2) DUALBOOT_INSTALL path: abort BEFORE any NOR write when the patch
#    refused, with the new tone.
INSTALL_OLD = """    if (onb_patch_body(fw_addr, get_uint32le(hinfo->data_sz))) {
        im3_sign(HWKEYAES_UKEY, fw_addr, get_uint32le(hinfo->data_sz),
                    hinfo->u.enc12.data_sign);
        im3_sign(HWKEYAES_UKEY, hinfo, IM3INFOSIGN_SZ, hinfo->info_sign);
    }"""
INSTALL_NEW = """    /* Fail-closed: on any onb_patch_body() refusal (stock-content
     * mismatch, resize refused, unexpected FFS layout), abort before
     * any NOR write. Otherwise we would silently install stage1 against
     * stock OF and the user would hear 'happy' even though no patch
     * landed in NOR. patch_skipped tone signals this. */
    if (!onb_patch_body(fw_addr, get_uint32le(hinfo->data_sz))) {
        status = patch_skipped;
        goto bye;
    }
    im3_sign(HWKEYAES_UKEY, fw_addr, get_uint32le(hinfo->data_sz),
                hinfo->u.enc12.data_sign);
    im3_sign(HWKEYAES_UKEY, hinfo, IM3INFOSIGN_SZ, hinfo->info_sign);"""

# 3) DUALBOOT_INPLACE path (from apply_inplace_mode.py): use the new
#    tone instead of `sad` so the two refusal cases are distinguishable
#    (im3_read failure vs. patch refusal).
INPLACE_OLD = """    if (!onb_patch_body(fw_addr, get_uint32le(hinfo->data_sz))) {
        status = sad;
        goto bye;
    }"""
INPLACE_NEW = """    if (!onb_patch_body(fw_addr, get_uint32le(hinfo->data_sz))) {
        status = patch_skipped;
        goto bye;
    }"""


def _replace_once(path: Path, text: str, old: str, new: str, label: str) -> str:
    if old not in text:
        raise RuntimeError(f"anchor '{label}' not found in {path}")
    return text.replace(old, new, 1)


def apply(target: Path = TARGET, *, verbose: bool = True) -> bool:
    """Rewrite `target` to fail-closed on patch refusal.

    Returns True if the file was modified, False if the honest-piezo
    tone is already present. Raises RuntimeError if an anchor is missing.
    """
    text = target.read_text()
    if MARKER in text:
        if verbose:
            print(f"{target.name}: {MARKER} already present; skipping")
        return False
    text = _replace_once(target, text, TONES_OLD, TONES_NEW, "tone-sequences")
    text = _replace_once(target, text, INSTALL_OLD, INSTALL_NEW, "DUALBOOT_INSTALL branch")
    text = _replace_once(target, text, INPLACE_OLD, INPLACE_NEW, "DUALBOOT_INPLACE branch")
    target.write_text(text)
    if verbose:
        print(f"{target.name}: honest-piezo refusal path applied")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--target", type=Path, default=TARGET)
    args = ap.parse_args()
    if not args.target.exists():
        sys.exit(f"error: {args.target} not found (run setup.sh to apply patches/0001 first)")
    apply(args.target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
