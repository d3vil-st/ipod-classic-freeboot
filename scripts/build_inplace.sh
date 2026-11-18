#!/usr/bin/env bash
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the installer: a DFU that patches the ONB in its original place
# on NOR. It reads the existing OF from NOR, applies onb_patch_body(),
# re-signs, and writes it back to the same offset. No Rockbox stage1 is
# installed by this DFU. If the device is already running a stock
# layout or an existing Rockbox dualboot layout (stage1 at NORBOOT_OFF,
# OF behind it), that stage1 is left intact and only the OF is
# patched -- so our patches coexist with a standard Rockbox install.
#
# Default output: dist/install.dfu (override with OUT=...).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROCKBOX_DIR="$REPO_ROOT/rockbox"
MK5="$ROCKBOX_DIR/utils/mks5lboot"
OUT="${OUT:-$REPO_ROOT/dist/install.dfu}"
mkdir -p "$(dirname "$OUT")"

# Build the DUALBOOT_INPLACE .arm-bin explicitly (kept out of the default
# target set). Rule in dualboot/Makefile writes it to the current dir, not
# build/, so the target name has no build/ prefix.
#
# The Makefile has no dependency on the overlay sources (onb_patch.c,
# onb_patch_data.h), so always rebuild by removing the arm-bin first.
rm -f "$MK5/dualboot/dualboot_inplace_ipod6g.arm-bin"
mkdir -p "$MK5/dualboot/build"
(cd "$MK5/dualboot" && \
    PATH="$HOME/bin:$PATH" make V=1 \
        CONFIGDIR_ipod6g="../../../build-dirs/build-ipod6g-bl" \
        CONFIGDIR_ipodnano3g="../../../build-dirs/build-ipodnano3g-bl" \
        dualboot_inplace_ipod6g.arm-bin)

(cd "$MK5" && make)

# Wrap the raw .arm-bin into a one-shot DFU RAM payload (mks5lboot).
(cd "$MK5" && ./mks5lboot --mkdfu-raw \
    "dualboot/dualboot_inplace_ipod6g.arm-bin" \
    "$OUT")

echo "Built $OUT"
ls -la "$OUT"
