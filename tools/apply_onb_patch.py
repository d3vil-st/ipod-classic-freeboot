#!/usr/bin/env python3
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-2.0-or-later
"""Overlay the self-patching ONB patcher onto the mks5lboot dualboot build
in the Rockbox submodule.

The installer carries no vendor firmware bytes: it ships a tiny word-patch
table and patches the 773641a1 image-loader driver on-device -- decompress
-> word-patch -> recompress -> reinject -- using the vendored Tiano codec. The firmware is identified on-device by
dualboot.c's of_sha, so one installer serves both 1.1.2 and 2.0.4.

This transform (run from setup.sh, after apply_inplace_mode and
apply_piezo_honesty):
  - installs tools/onb_patch/{onb_patch.c,onb_patch_data.h} into the
    submodule's dualboot/ (patches/0001 provides the onb_patch.h hook);
  - copies the Tiano codec (tools/onb_patch/tiano/*) and crc32.c into dualboot/,
    making WNDBIT overridable;
  - patches dualboot/Makefile to compile the codec and build the in-place
    target at WNDBIT=9 (fits IRAM0 alongside the payload) with -DNDEBUG.

Idempotent.

Device-verified on iPod Classic 2.0.4 (2026-11-06): the universal
installer applies (happy chord), boots stock, and the patched ONB boots a
custom plaintext OSOS.
"""
import re
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "tools" / "onb_patch"   # self-contained: patcher + Tiano codec
DB = REPO / "rockbox" / "utils" / "mks5lboot" / "dualboot"

TIANO_FILES = ["Decompress.c", "Decompress.h", "TianoCompress.c",
               "Compress.h", "BaseTypes.h", "ProcessorBind.h"]


def install_sources():
    shutil.copy2(SRC / "onb_patch.c", DB / "onb_patch.c")
    shutil.copy2(SRC / "onb_patch_data.h", DB / "onb_patch_data.h")
    (DB / "tiano").mkdir(exist_ok=True)
    for name in TIANO_FILES:
        shutil.copy2(SRC / "tiano" / name, DB / "tiano" / name)
    shutil.copy2(SRC / "crc32.c", DB / "crc32.c")


def patch_makefile():
    mk = DB / "Makefile"
    text = mk.read_text()
    orig = text

    if "-DNDEBUG" not in text:
        text = text.replace("DEFINES = -DBOOTLOADER",
                            "DEFINES = -DBOOTLOADER -DNDEBUG", 1)

    if "tiano/Decompress.c" not in text:
        text = text.replace(
            "SOURCES  = init.S dualboot.c onb_patch.c",
            "SOURCES  = init.S dualboot.c onb_patch.c\n"
            "SOURCES += tiano/Decompress.c tiano/TianoCompress.c crc32.c", 1)

    if "-Itiano" not in text:
        text = re.sub(r"^(INCLUDES \+= -I\. )", r"\1-Itiano ", text, count=1,
                      flags=re.M)

    if "-DWNDBIT=9" not in text:
        text = re.sub(r"^(OPT_inplace_ipod6g = -DDUALBOOT_INPLACE )",
                      r"\1-DWNDBIT=9 ", text, count=1, flags=re.M)

    if text != orig:
        mk.write_text(text)


def main():
    if not DB.exists():
        raise SystemExit(f"dualboot dir not found: {DB} (run setup.sh first)")
    install_sources()
    patch_makefile()
    print("Applied onb_patch overlay (self-patching, WNDBIT=9) to", DB)


if __name__ == "__main__":
    main()
