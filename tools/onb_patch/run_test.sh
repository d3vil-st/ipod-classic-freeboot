#!/usr/bin/env bash
# Host test of the on-device ONB patcher (decompress -> word-patch ->
# recompress -> reinject). Builds onb_patch.c with the vendored Tiano codec
# and runs onb_patch_body() on a stock ONB, comparing the resulting 773641a1
# region with a reference region that is known to boot on hardware.
#
# Maintainer-only: both inputs are derived from a device's own firmware and
# are therefore not part of this repository.
#   FREEBOOT_TEST_ONB       decrypted stock ONB (IMG1 or bare body)
#   FREEBOOT_TEST_EXPECTED  reference patched 773641a1 region (raw bytes)
# Skips cleanly if either is missing.
#
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
: "${FREEBOOT_TEST_ONB:=}"
: "${FREEBOOT_TEST_EXPECTED:=}"
if [[ -z "$FREEBOOT_TEST_ONB" || ! -f "$FREEBOOT_TEST_ONB" \
   || -z "$FREEBOOT_TEST_EXPECTED" || ! -f "$FREEBOOT_TEST_EXPECTED" ]]; then
  echo "SKIP: set FREEBOOT_TEST_ONB and FREEBOOT_TEST_EXPECTED (not in repo)"
  exit 0
fi
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
"${CC:-gcc}" -O2 -I "$HERE" -I "$HERE/tiano" -DIPOD_6G \
    "$HERE/onb_patch.c" "$HERE/crc32.c" \
    "$HERE/tiano/Decompress.c" "$HERE/tiano/TianoCompress.c" \
    "$HERE/test_onb_patch.c" -o "$TMP/test_onb_patch"
"$TMP/test_onb_patch" "$FREEBOOT_TEST_ONB" "$TMP/region.bin"
if cmp -s "$FREEBOOT_TEST_EXPECTED" "$TMP/region.bin"; then
  echo "PASS: patched 773641a1 region matches the reference byte-for-byte"
else
  echo "FAIL: patched region differs from the reference"
  cmp -l "$FREEBOOT_TEST_EXPECTED" "$TMP/region.bin" | head; exit 1
fi
