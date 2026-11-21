#!/usr/bin/env bash
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the NOR flsh file patcher: a one-shot DFU that patches one file of
# the NOR flsh area (e.g. the `disk` image of button Disk Mode) in place.
# The DFU does nothing on its own: the host appends a patch blob to it
# (tools/flsh_patch/flsh_patch.h; bluewheel builds the LBA48 one).
#
# Default output: dist/flsh-patch.dfu (override with OUT=...).
# PROBE=1 builds dist/flsh-probe.dfu instead: every check, no NOR write;
# the piezo plays the happy chord when it would patch, two short beeps when
# already patched, else n low beeps for refusal code -n (flsh_patch.h).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROCKBOX_DIR="$REPO_ROOT/rockbox"
MK5="$ROCKBOX_DIR/utils/mks5lboot"
VARIANT=flshpatch
DEFAULT_OUT="$REPO_ROOT/dist/flsh-patch.dfu"
if [ "${PROBE:-0}" = 1 ]; then
    VARIANT=flshprobe
    DEFAULT_OUT="$REPO_ROOT/dist/flsh-probe.dfu"
fi
OUT="${OUT:-$DEFAULT_OUT}"
mkdir -p "$(dirname "$OUT")"

python3 "$REPO_ROOT/tools/flsh_patch/test_flsh_patch.py"
python3 "$REPO_ROOT/tools/flsh_patch/test_disk_lba48.py"

rm -f "$MK5/dualboot/dualboot_${VARIANT}_ipod6g.arm-bin"
mkdir -p "$MK5/dualboot/build"
(cd "$MK5/dualboot" && \
    PATH="$HOME/bin:$PATH" make V=1 \
        CONFIGDIR_ipod6g="../../../build-dirs/build-ipod6g-bl" \
        dualboot_${VARIANT}_ipod6g.arm-bin)

(cd "$MK5" && make)

(cd "$MK5" && ./mks5lboot --mkdfu-raw \
    "dualboot/dualboot_${VARIANT}_ipod6g.arm-bin" \
    "$OUT")

echo "Built $OUT"
ls -la "$OUT"
