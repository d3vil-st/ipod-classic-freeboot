/*
 * Copyright (C) 2026 Ilya Kargapolov
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Patch one file of the NOR flsh area in place (for example the `disk`
 * image that button Disk Mode runs), as told by a patch blob appended to
 * the DFU payload. The blob carries no firmware: only offsets, the bytes
 * to write and SHA-1s of the file before and after. The file is decrypted
 * with the iPod's own key, checked against the "before" hash, patched,
 * checked against the "after" hash, re-hashed, re-encrypted and written
 * back. Anything unexpected refuses before the first NOR write.
 *
 * It streams: one NOR sector at a time, the AES chaining carried across
 * chunks (the engine starts every call at IV 0) and SHA-1 block by block
 * (on the SoC's engine where given, else in software), so
 * it needs only FLSH_WORK_SIZE bytes of work memory and runs beside the
 * ONB installer (install.dfu) as well as on its own (flsh-patch.dfu).
 */
#ifndef FLSH_PATCH_H
#define FLSH_PATCH_H

#include <stdint.h>

/* NOR layout (Classic 6G / 7G, 1 MiB SPI NOR) */
#define FLSH_NOR_SIZE     0x100000u
#define FLSH_DIR_OFF      (FLSH_NOR_SIZE - 0x200u)
#define FLSH_DIR_SIZE     0x200u
#define FLSH_ENTRY_SIZE   0x28u
#define FLSH_FILEHDR_SIZE 0x200u
#define FLSH_SECTOR       0x1000u
#define FLSH_CHUNK        0x400u   /* AES round-trip check unit */
/* work memory: a sector, two check chunks, header and directory copies */
#define FLSH_WORK_SIZE    (FLSH_SECTOR + 2 * FLSH_CHUNK + 2 * 0x200u + 64u)
/* Never touch SysCfg, the ONB or anything below the flsh files. */
#define FLSH_MIN_OFF      0x28000u

/* File header fields (ImageManagerSecurity, ONB a3f1a310) */
#define FLSH_HDR_KEYIDX   0x08u   /* low byte: AES key index */
#define FLSH_HDR_LEN      0x14u   /* body length hashed: align16 of the directory length */
#define FLSH_HDR_BODYSHA  0x1cu   /* SHA-1 of the plaintext body, align16 */
#define FLSH_HDR_HDRSHA   0x1d4u  /* SHA-1 of the header, this field zeroed */

/* Where the blob is: every image that links this has a 16-byte slot at its
 * very end (section .flsh_slot, dualboot.lds), "BWFPSLOT" then two u32:
 * the blob's offset from the slot and its size, both 0 in the build. The
 * host appends the blob to the .dfu (at a 16-byte-aligned file offset; the
 * DFU loads at 0x22000000) and fills in the two fields. A DFU sent without
 * a blob has an empty slot, so leftovers in IRAM from an earlier DFU are
 * never taken for one. Whole .dfu at most 0x20000 bytes.
 *
 * Patch blob, little endian:
 *   0  "BWFP"
 *   4  u32 version (1)
 *   8  u32 size of the whole blob, trailer included, multiple of 4
 *  12  u8  id[4]           directory id bytes as stored ("ksid" = disk)
 *  16  u32 body length     must match the directory and the header
 *  20  u8  from_sha1[20]   SHA-1 of body[0:len] that this blob patches
 *  40  u8  to_sha1[20]     SHA-1 of body[0:len] afterwards
 *  60  u32 record count
 *  64  records: u32 offset, u32 length, bytes, padded to 4
 * end-20: SHA-1 of everything before it
 */
#define FLSH_BLOB_MAGIC   "BWFP"
#define FLSH_BLOB_VERSION 1u
#define FLSH_BLOB_HDR     64u

enum flsh_result {
    FLSH_PATCHED        = 0,   /* written and read back */
    FLSH_ALREADY        = 1,   /* file is already the "after" image */
    FLSH_WOULD_PATCH    = 2,   /* dry run (nor_write NULL): all checks pass */
    FLSH_ERR_BLOB       = -1,  /* no blob, bad magic/version/size/hash */
    FLSH_ERR_NOFILE     = -2,  /* id not in the directory */
    FLSH_ERR_LAYOUT     = -3,  /* entry outside the allowed NOR range */
    FLSH_ERR_SPACE      = -4,  /* work buffer too small */
    FLSH_ERR_HEADER     = -5,  /* header SHA-1 or length mismatch */
    FLSH_ERR_BODY       = -6,  /* body SHA-1 mismatch after decrypt */
    FLSH_ERR_UNKNOWN    = -7,  /* body is neither "before" nor "after" */
    FLSH_ERR_RECORD     = -8,  /* record out of range or result mismatch */
    FLSH_ERR_SELFTEST   = -9,  /* AES not CBC/ECB as expected, or a chunk's
                                * encrypt/decrypt round trip failed */
    /* Below: NOR was written. */
    FLSH_ERR_WRITE      = -10, /* a sector differs from the buffer after write */
    FLSH_ERR_VERIFY     = -11, /* re-read file does not verify */
};

struct flsh_io {
    void (*nor_read)(uint32_t addr, uint32_t size, void *buf);
    /* write one whole sector; return nonzero when NOR then matches buf.
     * NULL: dry run, every check but no write (FLSH_WOULD_PATCH). */
    int (*nor_write)(uint32_t addr, void *buf, uint32_t size);
    /* hardware AES with the key `keyidx`, in place, size a multiple of 16,
     * starting at IV 0 on every call */
    void (*aes)(int encrypt, uint32_t keyidx, void *data, uint32_t size);
    /* optional SHA-1 engine (NULL: software): sha_block hashes one 64-byte
     * block, `first` starting a new message; sha_state then gives the
     * chaining value h0..h4 after the blocks fed. The padding and the last
     * partial block are done in software from that state. */
    void (*sha_block)(int first, const uint8_t *block);
    void (*sha_state)(uint32_t h[5]);
};

#define FLSH_SLOT_MAGIC   "BWFPSLOT"
#define FLSH_SLOT_MAXOFF  64u      /* the blob starts at most this far on */

struct flsh_slot {
    char magic[8];
    uint32_t blob_off;            /* from the slot's start */
    uint32_t blob_size;
};
extern struct flsh_slot flsh_slot;

/* The blob the host put in this image, or NULL (and *size 0). */
const uint8_t *flsh_slot_blob(uint32_t *size);

/* Run the blob. `work`: 64-byte aligned, at least FLSH_WORK_SIZE bytes,
 * reachable by the AES engine's DMA. */
int flsh_patch_run(const struct flsh_io *io, const uint8_t *blob,
                   uint32_t blob_max, uint8_t *work, uint32_t work_size);

#endif
