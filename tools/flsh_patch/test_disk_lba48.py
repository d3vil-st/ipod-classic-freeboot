#!/usr/bin/env python3
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
"""Test of tools/flsh_patch/disk_lba48.py.

Without firmware: the definition's shape, the call relinking on a synthetic
donor, the blob layout, the DFU slot. With the plaintext 2.0.4 osos.bin
(FREEBOOT_TEST_OSOS_204): the blob is the device-tested one (by sha256).

Usage: python3 tools/flsh_patch/test_disk_lba48.py
"""
import hashlib
import os
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import disk_lba48 as D  # noqa: E402

# sha256 of the blob the device run of 2026-11-21 used
INSTALL_BLOB = "e35b48a4ddc07351d1ff78c98bfb0546e7dfc52ae4a049612d0f6d55c071bef3"


def bl_target(address, insn):
    return (address + 8 + ((((insn & 0xFFFFFF) ^ 0x800000) - 0x800000) * 4)) & 0xFFFFFFFF

checks = []


def check(name, cond):
    checks.append(name)
    if not cond:
        sys.exit(f"FAIL: {name}")


def main():
    d = D.load()
    f = d["file"]
    check("definition: the disk file", f["id"] == "ksid" and f["length"] == 0x34514
          and len(f["stock_sha1"]) == 40 and len(f["patched_sha1"]) == 40)
    check("definition: thunk after the read body",
          d["bodies"][0]["disk"] + d["bodies"][0]["size"] == d["thunk"]["disk"])
    check("definition: every call inside a body", all(
        any(0 <= c["site"] - b["source"] < b["size"] for b in d["bodies"]) for c in d["calls"]))

    # synthetic donor: pinned pieces are random bytes; rewrite the pins
    load = d["donor"]["load"]
    top = max(b["source"] + b["size"] for b in d["bodies"] + [d["thunk"]["fallback"]]) - load
    donor = bytearray(os.urandom(top + 16))
    for p in d["bodies"] + [d["thunk"]["fallback"]]:
        p["sha256"] = hashlib.sha256(donor[p["source"] - load : p["source"] - load + p["size"]]).hexdigest()
    recs = D.install_records(d, bytes(donor))
    check("three records: read+thunk, write, hook", len(recs) == 3
          and len(recs[0][1]) == d["bodies"][0]["size"] + 16 and len(recs[2][1]) == 4)
    by = dict(recs)
    for c in d["calls"]:
        b = next(b for b in d["bodies"] if 0 <= c["site"] - b["source"] < b["size"])
        at = c["site"] - b["source"]
        insn = struct.unpack_from("<I", by[b["disk"] - f["load"]], at)[0]
        check(f"call {c['site']:#x} relinked", bl_target(b["disk"] + at, insn) == c["disk"]
              and insn >> 28 == c["condition"])
    check("hook targets the thunk", bl_target(
        d["identify"]["disk"], struct.unpack("<I", recs[2][1])[0]) == d["thunk"]["disk"])
    bad = bytearray(donor)
    bad[d["bodies"][1]["source"] - load] ^= 1
    try:
        D.install_records(d, bytes(bad))
        check("wrong donor refused", False)
    except SystemExit:
        check("wrong donor refused", True)

    data = D.blob(d, recs)
    check("blob header", data[:4] == b"BWFP" and struct.unpack_from("<I", data, 8)[0] == len(data)
          and data[12:16] == b"ksid" and data[20:40] == bytes.fromhex(f["stock_sha1"]))
    check("blob trailer", data[-20:] == hashlib.sha1(data[:-20]).digest())

    dfu = bytearray(b"8702" + bytes(0x1c444 - 4))
    dfu[-0x1c:-0x14] = b"BWFPSLOT"
    out = D.fill_slot(bytes(dfu), data)
    slot = out.rfind(b"BWFPSLOT")
    off, size = struct.unpack_from("<II", out, slot + 8)
    check("slot points at the blob", out[slot + off :] == data and size == len(data)
          and (slot + off) % 16 == 0 and out[: slot + 8] == bytes(dfu[: slot + 8]))
    for name, fn in (("filled slot refused", lambda: D.fill_slot(out, data)),
                     ("no slot refused", lambda: D.fill_slot(b"8702" + bytes(60), data))):
        try:
            fn()
            check(name, False)
        except SystemExit:
            check(name, True)

    p204 = os.environ.get("FREEBOOT_TEST_OSOS_204")
    if p204:
        d = D.load()
        ins = D.blob(d, D.install_records(d, Path(p204).read_bytes()))
        check("real blob is the device-tested one", hashlib.sha256(ins).hexdigest() == INSTALL_BLOB)
    else:
        print("(set FREEBOOT_TEST_OSOS_204 for the real-image check)")
    print(f"PASS: {len(checks)} checks")


if __name__ == "__main__":
    main()
