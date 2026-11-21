#!/usr/bin/env python3
# Copyright (C) 2026 Ilya Kargapolov
# SPDX-License-Identifier: GPL-3.0-or-later
"""Put LBA48 into the 1.1.2 NOR `disk` image (button Disk Mode) through
freeboot's DFUs.

    python3 tools/flsh_patch/disk_lba48.py --donor 2.0.4/osos.bin \\
        --dfu dist/install.dfu -o install-lba48.dfu
    python3 tools/flsh_patch/disk_lba48.py --donor 2.0.4/osos.bin \\
        --dfu dist/flsh-patch.dfu -o flsh-patch-lba48.dfu

1.1.2's ONB runs a separate image, `disk`, for button Disk Mode, with its
own PATA driver capped at 128 GiB. disk_lba48.json (next to this file)
describes 2.0.4's fix ported to it: the 2.0.4 read/write bodies and the
IDENTIFY fallback by address, size and sha256, their calls relinked into
`disk`, the thunk and its hook, and the SHA-1 of the stock and the patched
image. This builds the patch blob (flsh_patch.h) from the user's own
plaintext 2.0.4 osos.bin (--donor) and writes it into the slot of a
freeboot DFU:

- install.dfu applies it while installing the ONB patch, on a stock 1.1.2
  ONB only (a second happy chord after the ONB's);
- flsh-patch.dfu applies it alone (iPods that already have the patched
  ONB).

The repository holds no firmware bytes: only disk_lba48.json's addresses
and hashes, and three instruction words of our own (the IDENTIFY load the
thunk repeats, bx lr, and the BLs it computes). WheelHouse builds the same
blob from the same file (third_party/freeboot).
"""

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFINITION = HERE / "disk_lba48.json"
SLOT_MAGIC = b"BWFPSLOT"
SLOT_MAXOFF = 64
DFU_MAX = 0x20000


def load(path=DEFINITION):
    d = json.loads(Path(path).read_text())
    if d.get("schema") != "freeboot-flsh-patch-v1":
        raise SystemExit(f"{path}: not a freeboot-flsh-patch-v1 definition")
    return d


def arm_bl(address, target, condition=0xE):
    delta = target - address - 8
    if address % 4 or target % 4 or not -(1 << 25) <= delta < (1 << 25):
        raise SystemExit(f"BL {address:#x} -> {target:#x} out of range or unaligned")
    return (condition << 28) | 0x0B000000 | ((delta >> 2) & 0xFFFFFF)


def word(v):
    return struct.pack("<I", v)


def donor_piece(d, osos, piece):
    at = piece["source"] - d["donor"]["load"]
    data = osos[at : at + piece["size"]]
    if len(data) != piece["size"] or hashlib.sha256(data).hexdigest() != piece["sha256"]:
        raise SystemExit(f"2.0.4 piece {piece['source']:#x} (+{piece['size']:#x}) is not the "
                         f"pinned one: is --donor the plaintext 2.0.4 osos.bin?")
    return data


def install_records(d, donor):
    """[(offset in disk, bytes)]: the bodies with their calls relinked, the
    thunk after the read body, the BL on the IDENTIFY load."""
    load = d["file"]["load"]
    thunk = d["thunk"]
    records = []
    for body in d["bodies"]:
        code = bytearray(donor_piece(d, donor, body))
        for call in d["calls"]:
            at = call["site"] - body["source"]
            if 0 <= at < body["size"]:
                code[at : at + 4] = word(arm_bl(body["disk"] + at, call["disk"], call["condition"]))
        if body["disk"] + body["size"] == thunk["disk"]:  # the read body
            code += (word(thunk["identify_insn"]) + donor_piece(d, donor, thunk["fallback"])
                     + word(thunk["bx_lr"]))
        records.append((body["disk"] - load, bytes(code)))
    records.append((d["identify"]["disk"] - load, word(arm_bl(d["identify"]["disk"], thunk["disk"]))))
    return records


def blob(d, records):
    f = d["file"]
    head = struct.pack("<4sII4sI20s20sI", b"BWFP", 1, 0, f["id"].encode(), f["length"],
                       bytes.fromhex(f["stock_sha1"]), bytes.fromhex(f["patched_sha1"]),
                       len(records))
    body = b"".join(struct.pack("<II", at, len(data)) + data + bytes(-len(data) % 4)
                    for at, data in records)
    out = bytearray(head + body)
    struct.pack_into("<I", out, 8, len(out) + 20)
    return bytes(out) + hashlib.sha1(out).digest()


def fill_slot(dfu, data):
    """The DFU with `data` appended at the next 16-byte boundary and its
    slot (the last 16 bytes of the image: BWFPSLOT, offset, size) set."""
    slot = dfu.rfind(SLOT_MAGIC)
    if dfu[:4] != b"8702" or slot < 0 or len(dfu) - slot > 32:
        raise SystemExit("not a freeboot DFU with a flsh patch slot (BWFPSLOT)")
    if dfu[slot + 8 : slot + 16] != bytes(8):
        raise SystemExit("the DFU's flsh patch slot is already filled")
    at = len(dfu) + (-len(dfu) % 16)
    if at - slot > SLOT_MAXOFF or at + len(data) > DFU_MAX:
        raise SystemExit("the blob does not fit this DFU")
    return (dfu[: slot + 8] + struct.pack("<II", at - slot, len(data)) + dfu[slot + 16 :]
            + bytes(at - len(dfu)) + data)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n", 2)[2])
    ap.add_argument("--dfu", required=True, type=Path,
                    help="freeboot's dist/install.dfu or dist/flsh-patch.dfu")
    ap.add_argument("-o", "--out", required=True, type=Path)
    ap.add_argument("--donor", required=True, type=Path, help="plaintext 2.0.4 osos.bin")
    args = ap.parse_args()

    d = load()
    data = blob(d, install_records(d, args.donor.read_bytes()))
    out = fill_slot(args.dfu.read_bytes(), data)
    args.out.write_bytes(out)
    print(f"{args.out}: {len(out)} bytes ({len(data)} B blob), "
          f"sha256 {hashlib.sha256(out).hexdigest()}")


if __name__ == "__main__":
    sys.exit(main())
