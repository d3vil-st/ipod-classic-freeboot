/*
 * Copyright (C) 2026 Ilya Kargapolov
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * On-device NOR flsh file patcher; see flsh_patch.h. Hardware access goes
 * through struct flsh_io so the same code runs in the host test.
 *
 * Passes over the file, one NOR sector at a time:
 *   A  verify: header hash and length, decrypt, body hash; the image is the
 *      blob's "before" (go on) or "after" (FLSH_ALREADY);
 *   B  the patched image's hashes: "after" must match; new header;
 *   C  per sector: decrypt (old chain), patch, encrypt (new chain), check
 *      each chunk's round trip, write the sector (header sector included);
 *   D  re-read and verify the file the way the ONB does.
 */
#include <string.h>
#include "flsh_patch.h"

#define ALIGN_UP_U32(x, a) (((x) + ((a) - 1)) & ~((uint32_t)(a) - 1))

static uint32_t le32(const uint8_t *p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
}

/* ---- SHA-1 (FIPS 180-1), incremental ---------------------------------- */

struct sha1 {
    uint32_t h[5];
    uint32_t n;          /* bytes so far (files here are < 4 GiB) */
    uint8_t buf[64];
};

static uint32_t rol(uint32_t x, int s) { return (x << s) | (x >> (32 - s)); }

static void sha1_block(struct sha1 *c, const uint8_t *p)
{
    uint32_t w[16], a, b, d, e, f, k, t, cc;
    int i;
    for (i = 0; i < 16; i++)
        w[i] = ((uint32_t)p[4 * i] << 24) | (p[4 * i + 1] << 16) | (p[4 * i + 2] << 8) | p[4 * i + 3];
    a = c->h[0]; b = c->h[1]; cc = c->h[2]; d = c->h[3]; e = c->h[4];
    for (i = 0; i < 80; i++) {
        if (i >= 16)
            w[i & 15] = rol(w[(i + 13) & 15] ^ w[(i + 8) & 15] ^ w[(i + 2) & 15] ^ w[i & 15], 1);
        if (i < 20)      { f = (b & cc) | (~b & d);           k = 0x5A827999; }
        else if (i < 40) { f = b ^ cc ^ d;                    k = 0x6ED9EBA1; }
        else if (i < 60) { f = (b & cc) | (b & d) | (cc & d); k = 0x8F1BBCDC; }
        else             { f = b ^ cc ^ d;                    k = 0xCA62C1D6; }
        t = rol(a, 5) + f + e + k + w[i & 15];
        e = d; d = cc; cc = rol(b, 30); b = a; a = t;
    }
    c->h[0] += a; c->h[1] += b; c->h[2] += cc; c->h[3] += d; c->h[4] += e;
}

static void sha1_init(struct sha1 *c)
{
    c->h[0] = 0x67452301; c->h[1] = 0xEFCDAB89; c->h[2] = 0x98BADCFE;
    c->h[3] = 0x10325476; c->h[4] = 0xC3D2E1F0;
    c->n = 0;
}

static void sha1_update(struct sha1 *c, const uint8_t *p, uint32_t len)
{
    uint32_t fill = c->n & 63;
    c->n += len;
    if (fill) {
        uint32_t take = 64 - fill < len ? 64 - fill : len;
        memcpy(c->buf + fill, p, take);
        p += take; len -= take;
        if (fill + take < 64)
            return;
        sha1_block(c, c->buf);
    }
    for (; len >= 64; p += 64, len -= 64)
        sha1_block(c, p);
    memcpy(c->buf, p, len);
}

static void sha1_final(struct sha1 *c, uint8_t out[20])
{
    uint32_t bits_hi = c->n >> 29, bits_lo = c->n << 3, fill = c->n & 63;
    int i;
    c->buf[fill++] = 0x80;
    if (fill > 56) {
        memset(c->buf + fill, 0, 64 - fill);
        sha1_block(c, c->buf);
        fill = 0;
    }
    memset(c->buf + fill, 0, 56 - fill);
    for (i = 0; i < 4; i++) {
        c->buf[56 + i] = bits_hi >> (24 - 8 * i);
        c->buf[60 + i] = bits_lo >> (24 - 8 * i);
    }
    sha1_block(c, c->buf);
    for (i = 0; i < 20; i++)
        out[i] = c->h[i / 4] >> (24 - 8 * (i % 4));
}

/* Large state is static throughout: the DFU's stack is 0x30c bytes. */
static void sha1_of(const uint8_t *p, uint32_t len, uint8_t out[20])
{
    static struct sha1 c;
    sha1_init(&c);
    sha1_update(&c, p, len);
    sha1_final(&c, out);
}

/* SHA-1 over a header with the header-hash field zeroed. */
static void header_sha1(uint8_t *hdr, uint8_t out[20])
{
    uint8_t saved[20];
    memcpy(saved, hdr + FLSH_HDR_HDRSHA, 20);
    memset(hdr + FLSH_HDR_HDRSHA, 0, 20);
    sha1_of(hdr, FLSH_FILEHDR_SIZE, out);
    memcpy(hdr + FLSH_HDR_HDRSHA, saved, 20);
}

/* ---- AES in chunks ----------------------------------------------------- */

struct chain {
    int cbc;             /* 1: CBC, carry `prev` across calls; 0: ECB */
    uint32_t key;
    uint8_t prev[16];    /* last ciphertext block before this chunk */
};

/* The engine starts every call at IV 0. Probe whether it chains: encrypt
 * two zero blocks; ECB gives two equal blocks, CBC gives E(0), E(E(0)). */
static int aes_mode(const struct flsh_io *io, uint32_t key, uint8_t *t /* 48 B */)
{
    memset(t, 0, 32);
    io->aes(1, key, t, 32);
    if (!memcmp(t, t + 16, 16))
        return 0;
    memcpy(t + 32, t, 16);
    io->aes(1, key, t + 32, 16);
    if (!memcmp(t + 32, t + 16, 16))
        return 1;
    return -1;
}

static void chain_start(struct chain *c, int cbc, uint32_t key)
{
    c->cbc = cbc;
    c->key = key;
    memset(c->prev, 0, 16);
}

static void decrypt(const struct flsh_io *io, struct chain *c, uint8_t *p, uint32_t n)
{
    uint8_t last[16];
    int i;
    memcpy(last, p + n - 16, 16);
    io->aes(0, c->key, p, n);
    if (c->cbc)
        for (i = 0; i < 16; i++)
            p[i] ^= c->prev[i];
    memcpy(c->prev, last, 16);
}

static void encrypt(const struct flsh_io *io, struct chain *c, uint8_t *p, uint32_t n)
{
    int i;
    if (c->cbc)
        for (i = 0; i < 16; i++)
            p[i] ^= c->prev[i];
    io->aes(1, c->key, p, n);
    memcpy(c->prev, p + n - 16, 16);
}

/* ---- blob, directory ------------------------------------------------ */

/* Not const: the host fills it in after the build. */
struct flsh_slot flsh_slot __attribute__((section(".flsh_slot"), aligned(16))) = {
    { 'B', 'W', 'F', 'P', 'S', 'L', 'O', 'T' }, 0, 0
};

const uint8_t *flsh_slot_blob(uint32_t *size)
{
    volatile struct flsh_slot *s = &flsh_slot;
    *size = 0;
    if (memcmp((const void *)s->magic, FLSH_SLOT_MAGIC, 8) || !s->blob_size
            || s->blob_off < sizeof(*s) || s->blob_off > FLSH_SLOT_MAXOFF
            || (s->blob_off & 15))
        return 0;
    *size = s->blob_size;
    return (const uint8_t *)s + s->blob_off;
}

static int check_blob(const uint8_t *blob, uint32_t blob_max)
{
    uint32_t size, n, pos, i;
    uint8_t sum[20];

    if (!blob || blob_max < FLSH_BLOB_HDR + 20)
        return FLSH_ERR_BLOB;
    if (memcmp(blob, FLSH_BLOB_MAGIC, 4) || le32(blob + 4) != FLSH_BLOB_VERSION)
        return FLSH_ERR_BLOB;
    size = le32(blob + 8);
    if (size < FLSH_BLOB_HDR + 20 || size > blob_max || (size & 3))
        return FLSH_ERR_BLOB;
    sha1_of(blob, size - 20, sum);
    if (memcmp(sum, blob + size - 20, 20))
        return FLSH_ERR_BLOB;
    n = le32(blob + 60);
    pos = FLSH_BLOB_HDR;
    for (i = 0; i < n; i++) {
        uint32_t rlen;
        if (pos + 8 > size - 20)
            return FLSH_ERR_BLOB;
        rlen = le32(blob + pos + 4);
        if (rlen > size)
            return FLSH_ERR_BLOB;
        pos += 8 + ALIGN_UP_U32(rlen, 4);
    }
    if (pos != size - 20)
        return FLSH_ERR_BLOB;
    return 0;
}

static int find_entry(const struct flsh_io *io, const uint8_t *id,
                      uint8_t *dir, uint32_t *off, uint32_t *len)
{
    uint32_t i;
    io->nor_read(FLSH_DIR_OFF, FLSH_DIR_SIZE, dir);
    for (i = 0; i + FLSH_ENTRY_SIZE <= FLSH_DIR_SIZE; i += FLSH_ENTRY_SIZE) {
        const uint8_t *e = dir + i;
        if (memcmp(e, "hslf", 4))
            break;
        if (!memcmp(e + 4, id, 4)) {
            *off = le32(e + 12);
            *len = le32(e + 16);
            return 0;
        }
    }
    return FLSH_ERR_NOFILE;
}

/* Copy the parts of the records that fall in body[at, at + n) into p. */
static void apply_records(const uint8_t *blob, uint32_t at, uint8_t *p, uint32_t n)
{
    uint32_t count = le32(blob + 60), pos = FLSH_BLOB_HDR, i;
    for (i = 0; i < count; i++) {
        uint32_t roff = le32(blob + pos), rlen = le32(blob + pos + 4);
        uint32_t lo = roff > at ? roff : at;
        uint32_t hi = roff + rlen < at + n ? roff + rlen : at + n;
        if (lo < hi)
            memcpy(p + (lo - at), blob + pos + 8 + (lo - roff), hi - lo);
        pos += 8 + ALIGN_UP_U32(rlen, 4);
    }
}

/* ---- the file ---------------------------------------------------------- */

struct file {
    uint32_t off, len, alen;        /* header at off, body at off + 0x200 */
    uint32_t start, end;            /* the sectors that hold it */
};

/* Header hash and length (`alen`: align16 of the directory length; the
 * header holds the length Apple's writer hashed, AUPD 0x3430: that one). */
static int check_header(uint8_t *hdr, uint32_t alen)
{
    uint8_t sum[20];
    header_sha1(hdr, sum);
    if (memcmp(sum, hdr + FLSH_HDR_HDRSHA, 20))
        return FLSH_ERR_HEADER;
    if (ALIGN_UP_U32(le32(hdr + FLSH_HDR_LEN), 16) != alen)
        return FLSH_ERR_HEADER;
    return 0;
}

/* One pass, both body hashes. `full` covers alen bytes, `img` the first
 * len; SHA-1 eats 64-byte blocks in order, so the two share every block
 * up to prefix = len & ~63. Those go through the engine (or software)
 * once; both tails (at most 78 bytes) are finished in software from the
 * state after the prefix. */
struct hstream {
    const struct flsh_io *io;
    uint32_t prefix, n, fill, tn;
    int started;
    struct sha1 sw;
    uint8_t blk[64];
    uint8_t tail[80];
};

static struct hstream hs; /* static: keeps the DFU stack small */

static void hs_block(struct hstream *s, const uint8_t *p)
{
    if (s->io->sha_block)
        s->io->sha_block(!s->started, p);
    else
        sha1_block(&s->sw, p);
    s->started = 1;
}

static void hs_begin(struct hstream *s, const struct flsh_io *io, uint32_t len)
{
    s->io = io;
    s->prefix = len & ~63u;
    s->n = s->fill = s->tn = 0;
    s->started = 0;
    sha1_init(&s->sw);
}

static void hs_feed(struct hstream *s, const uint8_t *p, uint32_t len)
{
    while (len && s->n < s->prefix) {
        if (!s->fill && len >= 64) {
            hs_block(s, p);
            p += 64; len -= 64; s->n += 64;
            continue;
        }
        s->blk[s->fill++] = *p++;
        len--; s->n++;
        if (s->fill == 64) {
            hs_block(s, s->blk);
            s->fill = 0;
        }
    }
    if (len) {
        if (len > sizeof(s->tail) - s->tn)
            len = sizeof(s->tail) - s->tn;  /* cannot happen: alen - prefix <= 78 */
        memcpy(s->tail + s->tn, p, len);
        s->tn += len;
        s->n += len;
    }
}

static void hs_finish(struct hstream *s, uint32_t len, uint32_t alen,
                      uint8_t full[20], uint8_t img[20])
{
    static struct sha1 c;
    uint32_t h[5];
    int i;
    if (s->io->sha_block && s->started)
        s->io->sha_state(h);
    else
        for (i = 0; i < 5; i++)
            h[i] = s->sw.h[i];
    for (i = 0; i < 2; i++) {
        uint32_t end = i ? len : alen;
        memcpy(c.h, h, sizeof(h));
        c.n = s->prefix;
        sha1_update(&c, s->tail, end - s->prefix);
        sha1_final(&c, i ? img : full);
    }
}

/* Stream the body from NOR, decrypted (with `blob`, the records applied
 * first), and hash it: full = SHA-1 over alen, img = over the first len. */
static void hash_body(const struct flsh_io *io, const struct file *f, int cbc,
                      uint32_t key, const uint8_t *blob, uint8_t *sec,
                      uint8_t full[20], uint8_t img[20])
{
    struct chain ch;
    uint32_t body = f->off + FLSH_FILEHDR_SIZE, s;

    hs_begin(&hs, io, f->len);
    chain_start(&ch, cbc, key);
    for (s = body & ~(FLSH_SECTOR - 1); s < body + f->alen; s += FLSH_SECTOR) {
        uint32_t lo = s > body ? s : body;
        uint32_t hi = s + FLSH_SECTOR < body + f->alen ? s + FLSH_SECTOR : body + f->alen;
        uint32_t at = lo - body, n = hi - lo;
        io->nor_read(lo, n, sec);
        decrypt(io, &ch, sec, n);
        if (blob)
            apply_records(blob, at, sec, n);
        hs_feed(&hs, sec, n);
    }
    hs_finish(&hs, f->len, f->alen, full, img);
}

int flsh_patch_run(const struct flsh_io *io, const uint8_t *blob,
                   uint32_t blob_max, uint8_t *work, uint32_t work_size)
{
    uint8_t *sec = work;                            /* FLSH_SECTOR */
    uint8_t *plain = sec + FLSH_SECTOR;             /* FLSH_CHUNK */
    uint8_t *check = plain + FLSH_CHUNK;            /* FLSH_CHUNK */
    uint8_t *hdr = check + FLSH_CHUNK;              /* header, then new header */
    uint8_t *dir = hdr + FLSH_FILEHDR_SIZE;         /* directory; AES probe */
    static uint8_t full[20], img[20];
    static struct file f;
    static struct chain old_ch, new_ch, probe;
    static struct flsh_io sw_io;
    uint32_t key, body, s;
    int rc, cbc;

    if (work_size < FLSH_WORK_SIZE)
        return FLSH_ERR_SPACE;
    rc = check_blob(blob, blob_max);
    if (rc)
        return rc;
    rc = find_entry(io, blob + 12, dir, &f.off, &f.len);
    if (rc)
        return rc;
    if (f.len != le32(blob + 16) || f.len == 0)
        return FLSH_ERR_LAYOUT;
    f.alen = ALIGN_UP_U32(f.len, 16);
    if (f.off < FLSH_MIN_OFF || (f.off & 15) || f.alen < f.len
            || f.off + FLSH_FILEHDR_SIZE + f.alen > FLSH_DIR_OFF)
        return FLSH_ERR_LAYOUT;
    f.start = f.off & ~(FLSH_SECTOR - 1);
    f.end = ALIGN_UP_U32(f.off + FLSH_FILEHDR_SIZE + f.alen, FLSH_SECTOR);
    body = f.off + FLSH_FILEHDR_SIZE;

    /* A: the file as it is */
    io->nor_read(f.off, FLSH_FILEHDR_SIZE, hdr);
    rc = check_header(hdr, f.alen);
    if (rc)
        return rc;
    /* Trust the SHA-1 engine only if it agrees with software on the
     * header; else hash everything in software. */
    if (io->sha_block) {
        static uint8_t a[20], b[20];
        hs_begin(&hs, io, FLSH_FILEHDR_SIZE);
        hs_feed(&hs, hdr, FLSH_FILEHDR_SIZE);
        hs_finish(&hs, FLSH_FILEHDR_SIZE, FLSH_FILEHDR_SIZE, a, b);
        sha1_of(hdr, FLSH_FILEHDR_SIZE, b);
        if (memcmp(a, b, 20)) {
            sw_io = *io;
            sw_io.sha_block = 0;
            sw_io.sha_state = 0;
            io = &sw_io;
        }
    }
    key = hdr[FLSH_HDR_KEYIDX];
    cbc = aes_mode(io, key, dir);
    if (cbc < 0)
        return FLSH_ERR_SELFTEST;
    hash_body(io, &f, cbc, key, 0, sec, full, img);
    if (memcmp(full, hdr + FLSH_HDR_BODYSHA, 20))
        return FLSH_ERR_BODY;
    if (!memcmp(img, blob + 40, 20))
        return FLSH_ALREADY;
    if (memcmp(img, blob + 20, 20))
        return FLSH_ERR_UNKNOWN;

    /* B: the patched file's hashes; the new header */
    {
        uint32_t count = le32(blob + 60), pos = FLSH_BLOB_HDR, i;
        for (i = 0; i < count; i++) {
            uint32_t roff = le32(blob + pos), rlen = le32(blob + pos + 4);
            if (roff > f.len || rlen > f.len - roff)
                return FLSH_ERR_RECORD;
            pos += 8 + ALIGN_UP_U32(rlen, 4);
        }
    }
    hash_body(io, &f, cbc, key, blob, sec, full, img);
    if (memcmp(img, blob + 40, 20))
        return FLSH_ERR_RECORD;
    memcpy(hdr + FLSH_HDR_BODYSHA, full, 20);
    header_sha1(hdr, full);
    memcpy(hdr + FLSH_HDR_HDRSHA, full, 20);

    /* C: rewrite sector by sector (a dry run first, then for real, so a
     * failed round trip never leaves a half-written file). Bytes of a
     * sector outside the file (the end of the previous file, the
     * directory) stay as read. */
    {
        int pass;
        for (pass = 0; pass < 2; pass++) {
            if (pass == 1 && !io->nor_write)
                return FLSH_WOULD_PATCH;
            chain_start(&old_ch, cbc, key);
            chain_start(&new_ch, cbc, key);
            for (s = f.start; s < f.end; s += FLSH_SECTOR) {
                uint32_t lo, hi, x;
                io->nor_read(s, FLSH_SECTOR, sec);
                if (f.off >= s && f.off < s + FLSH_SECTOR)
                    memcpy(sec + (f.off - s), hdr, FLSH_FILEHDR_SIZE);
                lo = s > body ? s : body;
                hi = s + FLSH_SECTOR < body + f.alen ? s + FLSH_SECTOR : body + f.alen;
                for (x = lo; x < hi; x += FLSH_CHUNK) {
                    uint32_t n = hi - x < FLSH_CHUNK ? hi - x : FLSH_CHUNK;
                    uint8_t *p = sec + (x - s);
                    decrypt(io, &old_ch, p, n);
                    apply_records(blob, x - body, p, n);
                    memcpy(plain, p, n);
                    probe = new_ch;
                    encrypt(io, &new_ch, p, n);
                    memcpy(check, p, n);
                    decrypt(io, &probe, check, n);
                    if (memcmp(check, plain, n))
                        return pass ? FLSH_ERR_WRITE : FLSH_ERR_SELFTEST;
                }
                if (pass == 1 && !io->nor_write(s, sec, FLSH_SECTOR))
                    return FLSH_ERR_WRITE;
            }
        }
    }

    /* D: read it back and verify it the way the ONB will */
    io->nor_read(f.off, FLSH_FILEHDR_SIZE, hdr);
    if (check_header(hdr, f.alen))
        return FLSH_ERR_VERIFY;
    hash_body(io, &f, cbc, key, 0, sec, full, img);
    if (memcmp(full, hdr + FLSH_HDR_BODYSHA, 20) || memcmp(img, blob + 40, 20))
        return FLSH_ERR_VERIFY;
    return FLSH_PATCHED;
}
