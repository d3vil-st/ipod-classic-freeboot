/*
 * Word-patch table for the 773641a1 image-loader driver.
 *
 * pe32-relative offsets into the DECOMPRESSED PE32 image. Contains no
 * vendor firmware bytes: only this project's own Thumb code (`after`) plus
 * a single pointer value (0x7FB) used as a sanity gate. The installer
 * carries this table and patches the driver on-device. Firmware version is
 * identified upstream via of_sha (dualboot.c).
 *
 * Copyright (C) 2026 Ilya Kargapolov
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation; either version 2 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef ONB_PATCH_DATA_H
#define ONB_PATCH_DATA_H
#include <stdint.h>

/* Raw on-disk (mixed-endian) FFS header GUID for the 773641a1 driver. */
static const uint8_t guid_773641a1[16] = {
    0xa1, 0x41, 0x36, 0x77, 0x51, 0xcc, 0xb7, 0x41,
    0xb1, 0x21, 0x94, 0x3b, 0xd7, 0xc5, 0xfc, 0x3f
};

struct onb_word_patch {
    uint32_t pe32_off;   /* offset into the decompressed PE32 image */
    uint8_t  len;        /* bytes to overwrite (2..36) */
    uint8_t  after[36];  /* replacement bytes (our code) */
};

/* The three in-place edits (identical on 1.1.2 and 2.0.4):
 *  0xA2C  method[2] Format gate (16 B) + hw-AES redirect wrapper (20 B)
 *  0x13D4 method[2] vtable slot  0x7FB -> 0xA2D
 *  0x6B4  blx r3 -> B pe32 0xA3C (low halfword only; keep the 2 stock bytes) */
static const struct onb_word_patch onb_word_patches[] = {
    { 0xA2C, 36, { 0xcb,0x79,0x02,0x2b,0x01,0xd0,0x04,0x2b,0x01,0xd1,0x00,0x20,0x70,0x47,0xde,0xe6,
                   0xc2,0x79,0x02,0x2a,0x04,0xd0,0x04,0x2a,0x02,0xd0,0x98,0x47,0x02,0x00,0x35,0xe6,0x00,0x20,0x41,0xe6 } },
    { 0x13D4, 4, { 0x2d,0x0a,0x00,0x00 } },
    { 0x6B4,  2, { 0xc2,0xe1 } },
};
#define ONB_N_WORD_PATCHES ((int)(sizeof(onb_word_patches)/sizeof(onb_word_patches[0])))

/* Sanity gate: the method[2] vtable slot (pe32 0x13D4) must read 0x7FB on a
 * stock driver. A pointer constant, not code. */
#define ONB_GATE_PE32_OFF   0x13D4
static const uint8_t onb_gate_before[4] = { 0xfb, 0x07, 0x00, 0x00 };

/* The ROM PE32 image starts 0x74 bytes into the FFS GUIDed-section inner
 * payload (depex + PE32). */
#define ROM_PE32_IN_INNER   0x74

#endif /* ONB_PATCH_DATA_H */
