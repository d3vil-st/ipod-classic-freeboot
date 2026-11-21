#!/usr/bin/env python3
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
"""Host test of tools/flsh_patch/flsh_patch.c.

Builds flsh_patch.c as a shared library and drives flsh_patch_run() from
Python against a synthetic 1 MiB NOR: a flsh directory, a `diag`-like file
ending inside the patched file's first sector, and a `disk`-like file with
random contents placed exactly like the 1.1.2 `disk` (0xcb6e0, 0x34514 B).
The AES engine is replaced by a toy block cipher (IV 0 on every call), in
CBC or in ECB mode; the payload's own SHA-1 is checked against hashlib.
No firmware bytes are involved.

Usage: python3 tools/flsh_patch/test_flsh_patch.py   (needs gcc)
"""
import ctypes
import hashlib
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NOR_SIZE, DIR_OFF = 0x100000, 0xFFE00
DISK_OFF, DISK_LEN = 0xCB6E0, 0x34514
DIAG_OFF, DIAG_LEN = 0xA4E80, 0x26658
KEY = 2


def align(x, a):
    return (x + a - 1) & ~(a - 1)


def toy_block(keyidx, block, encrypt):
    pad = bytes((keyidx * 37 + 11 * i) & 0xFF for i in range(16))
    if encrypt:
        x = bytes(a ^ b for a, b in zip(block, pad))
        return x[5:] + x[:5]
    x = block[-5:] + block[:-5]
    return bytes(a ^ b for a, b in zip(x, pad))


ECB = False  # toy engine mode; the suite runs in both
HW_SHA = False  # emulate the SoC's SHA-1 engine (sha_block/sha_state)
BAD_SHA = False  # an engine that gets it wrong: the payload must fall back


def sha1_compress(h, block):
    w = list(struct.unpack(">16I", block))
    for i in range(16, 80):
        x = w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]
        w.append(((x << 1) | (x >> 31)) & 0xFFFFFFFF)
    a, b, c, d, e = h
    for i in range(80):
        if i < 20:
            f, k = (b & c) | (~b & d), 0x5A827999
        elif i < 40:
            f, k = b ^ c ^ d, 0x6ED9EBA1
        elif i < 60:
            f, k = (b & c) | (b & d) | (c & d), 0x8F1BBCDC
        else:
            f, k = b ^ c ^ d, 0xCA62C1D6
        t = (((a << 5) | (a >> 27)) + f + e + k + w[i]) & 0xFFFFFFFF
        a, b, c, d, e = t, a, ((b << 30) | (b >> 2)) & 0xFFFFFFFF, c, d
    return [(x + y) & 0xFFFFFFFF for x, y in zip(h, (a, b, c, d, e))]


def toy_cbc(encrypt, keyidx, data):
    out, prev = bytearray(), bytes(16)
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        if encrypt:
            c = toy_block(keyidx, bytes(a ^ b for a, b in zip(blk, prev)), True)
            out += c
            prev = bytes(16) if ECB else c
        else:
            p = bytes(a ^ b for a, b in zip(toy_block(keyidx, blk, False), prev))
            out += p
            prev = bytes(16) if ECB else blk
    return bytes(out)


def make_file(body, keyidx=KEY):
    alen = align(len(body), 16)
    padded = body + bytes(range(alen - len(body)))
    hdr = bytearray(0x200)
    hdr[8] = keyidx
    struct.pack_into("<I", hdr, 0x14, alen)  # as Apple's writer (AUPD 0x3430)
    hdr[0x1C:0x30] = hashlib.sha1(padded).digest()
    hdr[0x1D4:0x1E8] = hashlib.sha1(bytes(hdr)).digest()
    return bytes(hdr) + toy_cbc(True, keyidx, padded)


def make_nor(body, keyidx=KEY):
    rng = random.Random(1)
    nor = bytearray(b"\xff" * NOR_SIZE)
    nor[:0x28000] = bytes(rng.getrandbits(8) for _ in range(0x28000))  # syscfg+ONB stand-in
    diag = make_file(bytes(rng.getrandbits(8) for _ in range(DIAG_LEN)))
    nor[DIAG_OFF:DIAG_OFF + len(diag)] = diag
    disk = make_file(body, keyidx)
    nor[DISK_OFF:DISK_OFF + len(disk)] = disk
    entries = [(b"ksid", DISK_OFF, DISK_LEN), (b"gaid", DIAG_OFF, DIAG_LEN)]
    for i, (ident, off, ln) in enumerate(entries):
        nor[DIR_OFF + 0x28 * i:DIR_OFF + 0x28 * (i + 1)] = struct.pack(
            "<4s4s4s7I", b"hslf", ident, bytes(4), off, ln, 0x08000000, 0, 0, 0x13000, 0x6C0D00)
    return nor


def make_blob(ident, before, after, records):
    head = struct.pack("<4sII4sI20s20sI", b"BWFP", 1, 0, ident, len(before),
                       hashlib.sha1(before).digest(), hashlib.sha1(after).digest(), len(records))
    body = b"".join(struct.pack("<II", o, len(d)) + d + bytes(-len(d) % 4) for o, d in records)
    blob = bytearray(head + body)
    struct.pack_into("<I", blob, 8, len(blob) + 20)
    return bytes(blob) + hashlib.sha1(blob).digest()


def records_between(a, b):
    recs, i = [], 0
    while i < len(a):
        if a[i] != b[i]:
            j = i
            while j < len(a) and a[j] != b[j]:
                j += 1
            recs.append((i, b[i:j]))
            i = j
        else:
            i += 1
    return recs


class Harness:
    READ = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    WRITE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32)
    AES = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32)
    SHAB = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)
    SHAS = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_uint32))

    class IO(ctypes.Structure):
        pass

    def __init__(self, lib):
        self.lib = lib
        self.IO._fields_ = [("r", self.READ), ("w", self.WRITE), ("a", self.AES),
                            ("sb", self.SHAB), ("ss", self.SHAS)]
        self.h = None
        self.sha_blocks = 0
        self.writes = 0
        self.fail_write = False
        self.cb = (self.READ(self._read), self.WRITE(self._write),
                   self.AES(self._aes), self.SHAB(self._shab), self.SHAS(self._shas))

    def _read(self, addr, size, buf):
        ctypes.memmove(buf, bytes(self.nor[addr:addr + size]), size)

    def _write(self, addr, buf, size):
        assert addr % 0x1000 == 0 and size % 0x1000 == 0, "not whole sectors"
        assert addr >= 0x28000, "write below the flsh area"
        self.writes += 1
        data = ctypes.string_at(buf, size)
        if self.fail_write:
            data = data[:100] + bytes([data[100] ^ 1]) + data[101:]
        self.nor[addr:addr + size] = data
        return int(bytes(self.nor[addr:addr + size]) == ctypes.string_at(buf, size))

    def _aes(self, encrypt, keyidx, data, size):
        assert size % 16 == 0
        ctypes.memmove(data, toy_cbc(encrypt, keyidx, ctypes.string_at(data, size)), size)

    def _shab(self, first, block):
        if first:
            self.h = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0]
        self.h = sha1_compress(self.h, ctypes.string_at(block, 64))
        if BAD_SHA:
            self.h[0] ^= 1
        self.sha_blocks += 1

    def _shas(self, out):
        for i in range(5):
            out[i] = self.h[i]

    @property
    def io(self):
        sb, ss = (self.cb[3], self.cb[4]) if HW_SHA else (self.SHAB(), self.SHAS())
        return self.IO(self.cb[0], self.cb[1], self.cb[2], sb, ss)

    def run(self, nor, blob, buf_size=0x3E000, dry=False):
        self.nor = nor
        self.writes = 0
        self.sha_blocks = 0
        if dry:
            sb, ss = (self.cb[3], self.cb[4]) if HW_SHA else (self.SHAB(), self.SHAS())
            io = self.IO(self.cb[0], self.WRITE(), self.cb[2], sb, ss)
            b = ctypes.create_string_buffer(blob, len(blob))
            buf = ctypes.create_string_buffer(buf_size + 64)
            aligned = (ctypes.addressof(buf) + 63) & ~63
            return self.lib.flsh_patch_run(ctypes.byref(io), b, len(blob),
                                           ctypes.c_void_p(aligned), buf_size)
        b = ctypes.create_string_buffer(blob, len(blob))
        buf = ctypes.create_string_buffer(buf_size + 64)
        aligned = (ctypes.addressof(buf) + 63) & ~63
        return self.lib.flsh_patch_run(ctypes.byref(self.io), b, len(blob),
                                       ctypes.c_void_p(aligned), buf_size)


def read_body(nor, off=DISK_OFF, ln=DISK_LEN):
    hdr = bytes(nor[off:off + 0x200])
    body = toy_cbc(False, hdr[8], bytes(nor[off + 0x200:off + 0x200 + align(ln, 16)]))
    zeroed = hdr[:0x1D4] + bytes(20) + hdr[0x1E8:]
    assert hashlib.sha1(zeroed).digest() == hdr[0x1D4:0x1E8], "header hash"
    assert hashlib.sha1(body).digest() == hdr[0x1C:0x30], "body hash"
    return body[:ln]


def suite(h, checks, mode):
    rng = random.Random(7)
    stock = bytes(rng.getrandbits(8) for _ in range(DISK_LEN))
    patched = bytearray(stock)
    patched[0x23000:0x23200] = bytes(rng.getrandbits(8) for _ in range(0x200))
    patched[0x30000:0x30010] = bytes(16)
    patched = bytes(patched)
    install = make_blob(b"ksid", stock, patched, records_between(stock, patched))
    inverse = make_blob(b"ksid", patched, stock, records_between(patched, stock))

    original = make_nor(stock)
    nor = bytearray(original)

    def check(name, cond):
        checks.append(name)
        if not cond:
            sys.exit(f"FAIL ({mode}): {name}")

    check("dry run would patch and writes nothing",
          h.run(nor, install, dry=True) == 2 and nor == original)
    rc = h.run(nor, install)
    check("install patches", rc == 0 and h.writes > 0)
    check("install result decrypts and verifies", read_body(nor) == patched)
    check("outside the file is untouched",
          nor[:DISK_OFF] == original[:DISK_OFF] and nor[DIR_OFF:] == original[DIR_OFF:])
    check("ONB reading the directory still finds disk", nor[DIR_OFF:DIR_OFF + 8] == b"hslfksid")
    check("second run reports already", h.run(nor, install) == 1 and h.writes == 0)
    # the inverse blob: a write that round-trips leaves the NOR byte for byte as it was
    check("inverse blob restores the original NOR byte for byte",
          h.run(nor, inverse) == 0 and nor == original)
    check("inverse blob again reports already", h.run(nor, inverse) == 1)
    check("already is not a write", h.writes == 0)

    other = make_nor(bytes(rng.getrandbits(8) for _ in range(DISK_LEN)))
    snap = bytes(other)
    check("unknown image refused", h.run(other, install) == -7 and other == snap)

    bad = bytearray(install)
    bad[70] ^= 1
    check("corrupt blob refused", h.run(bytearray(original), bytes(bad)) == -1)
    check("truncated blob refused", h.run(bytearray(original), install[:-4]) == -1)

    wrongkey = make_nor(stock)
    wrongkey[DISK_OFF + 8] = 1  # key index lies; fix the header hash
    hdr = bytearray(wrongkey[DISK_OFF:DISK_OFF + 0x200])
    hdr[0x1D4:0x1E8] = bytes(20)
    hdr[0x1D4:0x1E8] = hashlib.sha1(bytes(hdr)).digest()
    wrongkey[DISK_OFF:DISK_OFF + 0x200] = hdr
    snap = bytes(wrongkey)
    check("wrong key refused", h.run(wrongkey, install) == -6 and wrongkey == snap)

    badhdr = bytearray(original)
    badhdr[DISK_OFF + 0x40] ^= 1
    check("corrupt header refused", h.run(badhdr, install) == -5 and h.writes == 0)

    check("missing file refused",
          h.run(bytearray(original), make_blob(b"xxxx", stock, patched, [])) == -2)
    check("length mismatch refused",
          h.run(bytearray(original), make_blob(b"ksid", stock[:-1], patched[:-1], [])) == -3)
    oob = make_blob(b"ksid", stock, patched, [(DISK_LEN - 2, b"abcd")])
    check("record past the end refused", h.run(bytearray(original), oob) == -8)
    wrong = make_blob(b"ksid", stock, patched, [(0, b"\x01")])
    check("records not giving the after image refused",
          h.run(bytearray(original), wrong) == -8 and h.writes == 0)
    check("small buffer refused", h.run(bytearray(original), install, 0x1C3F) == -4)

    h.fail_write = True
    check("failed write reported", h.run(bytearray(original), install) == -10)
    h.fail_write = False



def main():
    with tempfile.TemporaryDirectory() as tmp:
        so = os.path.join(tmp, "libflsh.so")
        subprocess.run(["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                        "-I", str(HERE), str(HERE / "flsh_patch.c"), "-o", so], check=True)
        lib = ctypes.CDLL(so)
        lib.flsh_patch_run.restype = ctypes.c_int
        h = Harness(lib)

        checks = []
        global ECB, HW_SHA, BAD_SHA
        for aes in ("cbc", "ecb"):
            for sha in ("sw", "engine", "bad-engine"):
                ECB, HW_SHA, BAD_SHA = aes == "ecb", sha != "sw", sha == "bad-engine"
                suite(h, checks, f"{aes}/{sha}")
                if sha == "engine" and h.sha_blocks < 3000:
                    sys.exit(f"FAIL ({aes}/{sha}): the engine hashed only {h.sha_blocks} blocks")
    print(f"PASS: {len(checks)} checks")


if __name__ == "__main__":
    main()
