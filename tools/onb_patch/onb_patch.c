/*
 * onb_patch.c: patch the 773641a1 image-loader driver of the iPod Classic
 * Original NOR Boot (ONB) on-device. Decompress its FFS section, apply the
 * word-patch table (onb_patch_data.h), recompute the inner CRC32,
 * recompress, rebuild the region and reinject it (in place at net-zero
 * size delta; otherwise absorbing the delta into the volume PAD). The
 * firmware is identified upstream (dualboot.c of_sha). Fail-closed: any
 * surprise leaves `body` untouched.
 *
 * Buffers are static (no malloc) so this links into the freestanding DFU
 * payload. Sized for the 773641a1 driver (decompressed ~5.7 KB). With the
 * Tiano compressor at WNDBIT=9 the whole working set fits IRAM0 alongside
 * the payload; the OF body stays in IRAM1 as before.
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
#include <string.h>
#include <stdint.h>
#include <stddef.h>

#include "onb_patch.h"

#ifdef IPOD_6G
#include "onb_patch_data.h"
#include "Decompress.h"
#include "Compress.h"

uint32_t crc32_ieee(const uint8_t *data, size_t len);

#define FFS_HDR_SZ    24
#define FFS_SIZE_OFF  20
#define FV_SEARCH_MAX 0x400
#define FV_SIG_OFF    0x28
#define FV_HDRLEN_OFF 0x30
#define WRAPPER_LEN   28   /* GUIDed CRC32 section wrapper before the PE32 inner */

/* Working buffers (BSS). The 773641a1 section decompresses to ~5744 B. */
static uint8_t g_dec[8192];
static uint8_t g_scratch[16384];   /* Tiano decompress scratch (needs ~13.4 KB) */
static uint8_t g_cmp[12288];
static uint8_t g_region[8192];

static uint32_t rd24(const uint8_t *p){ return p[0]|(p[1]<<8)|(p[2]<<16); }
static uint16_t rd16(const uint8_t *p){ return p[0]|(p[1]<<8); }
static uint32_t rd32(const uint8_t *p){ return p[0]|(p[1]<<8)|(p[2]<<16)|((uint32_t)p[3]<<24); }
static void wr24(uint8_t *p,uint32_t v){ p[0]=v; p[1]=v>>8; p[2]=v>>16; }
static void wr32(uint8_t *p,uint32_t v){ p[0]=v; p[1]=v>>8; p[2]=v>>16; p[3]=v>>24; }
static uint32_t align8(uint32_t n){ return (n+7)&~(uint32_t)7; }

static int32_t find_fv_start(const uint8_t *body, uint32_t body_len)
{
    uint32_t max = body_len < FV_SEARCH_MAX ? body_len : FV_SEARCH_MAX;
    if (max < FV_HDRLEN_OFF + 2) return -1;
    for (uint32_t s = FV_SIG_OFF; s + 4 <= max; s++)
        if (body[s]=='_'&&body[s+1]=='F'&&body[s+2]=='V'&&body[s+3]=='H') {
            uint32_t hs = s - FV_SIG_OFF;
            if (hs + FV_HDRLEN_OFF + 2 <= body_len) return (int32_t)hs;
        }
    return -1;
}

/* Decompress the 773641a1 FFS file `ffs`, apply the word patches, recompress,
 * write the rebuilt FFS region to g_region; returns its length, or 0. */
static uint32_t compute_new_region(const uint8_t *ffs)
{
    const uint8_t *sec = ffs + 24;
    uint32_t sec_size = rd24(sec);
    uint8_t  sec_type = sec[3];
    uint32_t unc_len  = rd32(sec + 4);
    uint8_t  comp_type = sec[8];
    if (sec_type != 1 || comp_type != 1) return 0;
    const uint8_t *payload = sec + 9;
    uint32_t payload_len = sec_size - 9;

    size_t dstSize, scratchSize;
    if (TianoGetInfo((void *)payload, payload_len, &dstSize, &scratchSize) != 0) return 0;
    if (dstSize != unc_len || dstSize > sizeof g_dec || scratchSize > sizeof g_scratch) return 0;
    if (TianoDecompress((void *)payload, payload_len, g_dec, dstSize, g_scratch, scratchSize) != 0) return 0;

    static const uint8_t crc_guid[16] = {
        0xb0,0xcd,0x1b,0xfc,0x31,0x7d,0xaa,0x49,0x93,0x6a,0xa4,0x60,0x0d,0x9d,0xd0,0x83 };
    if (g_dec[3] != 2 || memcmp(g_dec + 4, crc_guid, 16) != 0) return 0;
    uint8_t *inner = g_dec + WRAPPER_LEN;
    uint32_t inner_len = (uint32_t)dstSize - WRAPPER_LEN;

    /* Gate: stock method[2] vtable slot must read 0x7FB. */
    uint32_t g = ONB_GATE_PE32_OFF + ROM_PE32_IN_INNER;
    if (g + 4 > inner_len || memcmp(inner + g, onb_gate_before, 4) != 0) return 0;

    for (int i = 0; i < ONB_N_WORD_PATCHES; i++) {
        uint32_t off = onb_word_patches[i].pe32_off + ROM_PE32_IN_INNER;
        uint8_t  len = onb_word_patches[i].len;
        if (off + len > inner_len) return 0;
        memcpy(inner + off, onb_word_patches[i].after, len);
    }

    wr32(g_dec + 24, crc32_ieee(inner, inner_len));

    size_t compSize = sizeof g_cmp;
    if (TianoCompress(g_dec, dstSize, g_cmp, &compSize) != 0) return 0;

    /* Cheap sanity: the recompressed stream must report the same uncompressed
     * length (guards against a gross compressor failure). */
    size_t rtDst, rtScr;
    if (TianoGetInfo(g_cmp, compSize, &rtDst, &rtScr) != 0 || rtDst != dstSize) return 0;

    uint32_t new_sec_size = 9 + (uint32_t)compSize;
    uint32_t new_ffs_size = 24 + new_sec_size;
    if (new_ffs_size > sizeof g_region) return 0;
    memcpy(g_region, ffs, 24);
    wr24(g_region + 20, new_ffs_size);
    wr24(g_region + 24, new_sec_size);
    g_region[24 + 3] = 1;
    wr32(g_region + 28, unc_len);
    g_region[32] = 1;
    memcpy(g_region + 33, g_cmp, compSize);

    uint32_t fsum = 0;
    for (uint32_t i = 24; i < new_ffs_size; i++) fsum += g_region[i];
    g_region[17] = (uint8_t)(0 - fsum);
    uint8_t h[24]; memcpy(h, g_region, 24); h[16]=0; h[17]=0; h[23]=0;
    uint32_t hsum = 0; for (int i=0;i<24;i++) hsum += h[i];
    g_region[16] = (uint8_t)(0 - hsum);
    return new_ffs_size;
}

int onb_patch_body(void *body_, uint32_t body_len)
{
    uint8_t *body = (uint8_t *)body_;

    int32_t fv_start = find_fv_start(body, body_len);
    if (fv_start < 0) return 0;
    uint16_t header_length = rd16(body + (uint32_t)fv_start + FV_HDRLEN_OFF);
    if (header_length < 0x38 || (uint32_t)fv_start + header_length >= body_len) return 0;

    int32_t rom_off = -1;
    uint32_t pos = (uint32_t)fv_start + header_length;
    for (int guard = 0; guard < 256 && pos + FFS_HDR_SZ <= body_len; guard++) {
        const uint8_t *guid = body + pos;
        int is_ff = 1;
        for (int k = 0; k < 16; k++) if (guid[k] != 0xFF) { is_ff = 0; break; }
        if (is_ff) break;
        uint32_t size = rd24(body + pos + FFS_SIZE_OFF);
        if (size < FFS_HDR_SZ || pos + size > body_len) return 0;
        if (memcmp(guid, guid_773641a1, 16) == 0) { rom_off = (int32_t)pos; break; }
        uint32_t adv = align8(size);
        if (adv == 0 || pos + adv < pos) return 0;
        pos += adv;
    }
    if (rom_off < 0) return 0;

    uint32_t off = (uint32_t)rom_off;
    uint32_t old_aligned = align8(rd24(body + off + FFS_SIZE_OFF));
    if (off + old_aligned > body_len) return 0;

    uint32_t new_size = compute_new_region(body + off);
    if (new_size == 0) return 0;
    uint32_t new_aligned = align8(new_size);

    if (new_aligned == old_aligned) {                 /* in-place swap */
        memcpy(body + off, g_region, new_size);
        for (uint32_t i = new_size; i < new_aligned; i++) body[off + i] = 0xFF;
        return 1;
    }

    /* Resize: absorb the delta into the FFS PAD, keeping the volume total
     * constant so the FV header needs no fixup. */
    static const uint8_t pad_guid[16] = {
        0xd4,0x54,0x8f,0x07,0x22,0xcc,0x48,0x40,0x9e,0x94,0x87,0x9c,0x21,0x4d,0x56,0x2f };
    int32_t pad_off = -1;
    uint32_t wpos = (uint32_t)fv_start + header_length;
    for (int g2 = 0; g2 < 256 && wpos + FFS_HDR_SZ <= body_len; g2++) {
        if (memcmp(body + wpos, pad_guid, 16) == 0) { pad_off = (int32_t)wpos; break; }
        uint32_t sz = rd24(body + wpos + FFS_SIZE_OFF);
        if (sz < FFS_HDR_SZ) return 0;
        uint32_t a = align8(sz); if (a == 0) return 0; wpos += a;
    }
    if (pad_off < 0 || (uint32_t)pad_off <= off) return 0;
    int32_t delta = (int32_t)new_aligned - (int32_t)old_aligned;
    uint32_t pad_size = rd24(body + pad_off + FFS_SIZE_OFF);
    if (delta > 0 && pad_size < (uint32_t)(FFS_HDR_SZ + delta)) return 0;
    uint32_t pad_end = (uint32_t)pad_off + pad_size;
    uint32_t src = off + old_aligned, dst = off + new_aligned;
    if (delta > 0) {
        uint32_t copy_len = pad_end - src - (uint32_t)delta;
        for (int32_t k = (int32_t)copy_len - 1; k >= 0; k--) body[dst + k] = body[src + k];
    } else {
        uint32_t shrink = (uint32_t)(-delta), copy_len = pad_end - src;
        for (uint32_t k = 0; k < copy_len; k++) body[dst + k] = body[src + k];
        for (uint32_t k = 0; k < shrink; k++) body[dst + copy_len + k] = 0xFF;
    }
    memcpy(body + off, g_region, new_size);
    for (uint32_t i = new_size; i < new_aligned; i++) body[off + i] = 0xFF;
    uint32_t npad_off = (uint32_t)((int32_t)pad_off + delta);
    uint32_t npad_size = (uint32_t)((int32_t)pad_size - delta);
    wr24(body + npad_off + 20, npad_size);
    uint32_t fsum = 0; for (uint32_t k = 24; k < npad_size; k++) fsum += body[npad_off + k];
    body[npad_off + 17] = (uint8_t)(0 - fsum); body[npad_off + 16] = 0;
    uint32_t hsum = 0; for (int k = 0; k < 24; k++) { if (k==16||k==17||k==23) continue; hsum += body[npad_off + k]; }
    body[npad_off + 16] = (uint8_t)(0 - hsum);
    return 1;
}
#endif /* IPOD_6G */
