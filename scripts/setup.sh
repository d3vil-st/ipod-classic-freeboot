#!/usr/bin/env bash
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
# Pipeline entry point. Prepares the Rockbox submodule so that
# `scripts/build_inplace.sh` can produce `dist/install.dfu` — the single,
# universal, self-patching ONB installer.
#
# No inputs needed: the installer carries no vendor firmware. It identifies
# the firmware on-device (dualboot.c of_sha) and patches the 773641a1 ROM driver
# itself (decompress -> word-patch -> recompress), so one build serves both
# 1.1.2 and 2.0.4.
#
# Idempotent across reruns.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROCKBOX_DIR="$REPO_ROOT/rockbox"
PATCHES_DIR="$REPO_ROOT/patches"
TOOLS_DIR="$REPO_ROOT/tools"

# ---- 1. Initialise and reset the Rockbox submodule ------------------
if [ ! -d "$ROCKBOX_DIR/.git" ] && [ ! -f "$ROCKBOX_DIR/.git" ]; then
    (cd "$REPO_ROOT" && git submodule update --init --recursive)
fi

cd "$ROCKBOX_DIR"

# Clear any lingering `git am` state from a previous failed run.
if [ -d ../.git/modules/rockbox/rebase-apply ]; then
    git am --abort 2>/dev/null || true
fi

# Reset to the pinned submodule commit so repeated runs end up in the same
# state. Only fetch when the pinned commit is missing locally.
submodule_sha="$(cd "$REPO_ROOT" && git ls-tree HEAD rockbox | awk '{print $3}')"
if ! git cat-file -e "$submodule_sha^{commit}" 2>/dev/null; then
    git fetch --no-tags origin
fi
git checkout --quiet -- .
git clean -qfdx
git checkout --quiet "$submodule_sha"
git reset --quiet --hard "$submodule_sha"

# ---- 2. Apply the dualboot infrastructure patch ---------------------
# `-3` lets `git am` 3-way-merge context drift if upstream reshuffles
# unrelated hunks.
cd "$ROCKBOX_DIR"
for p in "$PATCHES_DIR"/0001-*.patch; do
    echo "Applying $(basename "$p")"
    git am --quiet --keep-cr -3 "$p"
done
cd "$REPO_ROOT"

# ---- 3. Scripted dualboot transforms --------------------------------
# Idempotent edits to the submodule's dualboot/{Makefile,dualboot.c} and
# the installed onb_patch.* / Tiano codec.
python3 "$TOOLS_DIR/apply_inplace_mode.py"     # DUALBOOT_INPLACE build variant
python3 "$TOOLS_DIR/apply_piezo_honesty.py"    # fail-closed piezo on refusal
python3 "$TOOLS_DIR/apply_onb_patch.py"      # self-patching patcher + Tiano codec
python3 "$TOOLS_DIR/apply_flsh_patch.py"     # NOR flsh file patcher (flsh-patch.dfu)

# ---- 4. Configure the Rockbox bootloader build dir ------------------
# Needed for `autoconf.h` by mks5lboot's dualboot build. v4.0-final's
# `tools/configure` menu number for iPod 6G is 29.
build_dir="$ROCKBOX_DIR/build-dirs/build-ipod6g-bl"
mkdir -p "$build_dir"
if [ ! -f "$build_dir/autoconf.h" ]; then
    echo "Configuring bootloader build dir for ipod6g"
    (cd "$build_dir" && \
        printf '29\nb\n' | ../../tools/configure >/dev/null)
fi

echo "setup.sh: done."
