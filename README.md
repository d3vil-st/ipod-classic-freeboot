# iPod Classic — custom-OSOS install DFU

A single DFU installer that patches the NOR bootloader (ONB) of an iPod
Classic so it boots a custom plaintext OSOS, while retail OSOS and stock
USB Disk Mode keep working. Hardware-confirmed on iPod Classic firmware
**2.0.4** and **1.1.2**.

One build, `dist/install.dfu`, serves both firmwares.

## How it works

The installer is a one-shot DFU RAM code (a Rockbox `mks5lboot`
dual-boot code, `DUALBOOT_INPLACE`). On the device it:

1. reads the OF out of NOR and process it (`im3_read`);
2. identifies the firmware by the `data_sign` hash
   (`dualboot.c` `of_sha` — 2.0.4 / 1.1.2 / …);
3. finds the `773641a1` ROM image-loader driver, **Tiano-decompresses** its
   FFS section, verifies the stock bytes at the patch sites, applies the
   edits, recomputes the inner CRC32, and **Tiano-recompresses** it;
4. rebuilds the FFS region and writes it (in place, or absorbing the
   size delta into the volume PAD);
5. re-signs on device (`im3_sign`) and writes NOR back
   (`im3_write`); then beeps and resets.

The edit makes the loader accept a plaintext OSOS (IMG1 Format 2/4) while
leaving the stock encrypted path and button Disk Mode untouched. The patch
is expressed as a tiny word-patch table
([`tools/onb_patch/onb_patch_data.h`](tools/onb_patch/onb_patch_data.h)) plus the
on-device codec.

## Building

No inputs required.

```sh
scripts/setup.sh           # prepare the Rockbox submodule (idempotent)
scripts/build_inplace.sh   # -> dist/install.dfu
```

Use `OUT=/abs/path/to/foo.dfu` to override the output filename.

## Deploy

With the iPod in DFU mode (hold Menu+Select until the screen blanks):

```sh
./rockbox/utils/mks5lboot/mks5lboot --dfusend dist/install.dfu
```

Or any DFU-1.1 sender targeting the iPod's DFU mode (VID `0x05ac`, PID
`0x1223`). After the send the device beeps and resets:

- happy chord → the ONB was patched and written;
- three descending wah-wah tones → the patch was refused (unexpected OF
  identity or layout); **NOR was not written**.

The installer is fail-closed: it only writes NOR if the full
decompress → patch → recompress succeeds in RAM.

**Hardware caution**: the installer writes NOR flash. Always confirm before
sending to a real device. Recovery from any failed install: Menu+Select
hold ~10 s → BootROM DFU → `wInd3x restore` to pristine Apple state.

## NOR flsh file patch (`disk` LBA48 on 1.1.2)

Button Disk Mode doesn't run in the ONB: the ONB loads `disk`, a separate
image in the NOR flsh area, which has its own PATA driver. On 1.1.2 that
driver is capped at 128 GiB. Both DFUs can patch one flsh file in place
from a patch blob the host puts in them (format in
[`tools/flsh_patch/flsh_patch.h`](tools/flsh_patch/flsh_patch.h)):

- **`install.dfu`** does it as part of the install, only when it finds a
  stock 1.1.2 ONB and the host put a blob in. It runs before the ONB patch.
  Its result plays after the ONB's tone: a second happy chord for patched
  (or already patched), the three descending tones for refused (nothing
  written), three long beeps for a failed write.
- **`flsh-patch.dfu`** does only that, for iPods that already have the
  patched ONB.

The blob holds the file's directory id, offsets and bytes, and the SHA-1
of the file before and after. For `disk` those bytes are 2.0.4's own PATA
code, so the blob is built on the user's machine from the user's 2.0.4
firmware.
[`tools/flsh_patch/disk_lba48.json`](tools/flsh_patch/disk_lba48.json)
describes the patch by addresses and hashes only (the 2.0.4 pieces by
address, size and sha256, the call relinks, the thunk). [`disk_lba48.py`](tools/flsh_patch/disk_lba48.py)
builds the blob and writes it into a DFU's slot. The slot is 16 bytes at
the end of the image, `BWFPSLOT` then the blob's offset and size. A DFU
sent without a blob has an empty slot, so leftovers in IRAM are never taken
for one. [WheelHouse](https://github.com/d3vil-st/ipod-classic-wheelhouse)
builds the same blob from the same file.

```sh
python3 tools/flsh_patch/disk_lba48.py --donor <2.0.4 osos.bin> \
    --dfu dist/install.dfu -o install-lba48.dfu        # the installer, + disk on 1.1.2
python3 tools/flsh_patch/disk_lba48.py --donor <2.0.4 osos.bin> \
    --dfu dist/flsh-patch.dfu -o flsh-patch-lba48.dfu  # disk alone
```

`--donor` is the plaintext 2.0.4 `osos.bin`; each piece is checked against
its sha256 pin.

On the device it checks the header SHA-1 and decrypts the body with the
header's key index (the device key). It checks the body SHA-1, and goes on
only if the body is exactly the blob's "before" image. It runs a dry pass
that re-encrypts every chunk and proves each round trip. Then it rewrites
the file sector by sector and reads it back to verify it the way the ONB
does. It streams (one 4 KiB sector at a time, the AES chaining carried
across chunks, SHA-1 in software), so it needs about 7 KB of work memory
next to the installer. Neighbouring data in the same sectors (the end of
the previous file, the flsh directory) is written back unchanged. Nothing
below NOR 0x28000 (SysCfg, ONB) is ever touched.

```sh
scripts/build_flshpatch.sh            # -> dist/flsh-patch.dfu (runs the host test first)
PROBE=1 scripts/build_flshpatch.sh    # -> dist/flsh-probe.dfu: every check, no write, beeps the code
```

`flsh-patch.dfu` piezo: happy chord patched; two short beeps already
patched; three descending tones refused, NOR untouched; three long beeps the
write failed (the ONB still boots OSOS; send the DFU again). The probe beeps
n times for refusal code -n.

Host tests: `python3 tools/flsh_patch/test_flsh_patch.py` (the payload:
synthetic NOR, a toy cipher in CBC and ECB mode, software SHA-1 and an
emulated SHA engine, a wrong engine it must not trust) and
`test_disk_lba48.py` (the blob builder; with `FREEBOOT_TEST_OSOS_204` set,
against the device-tested blob).

## Repository layout

```
patches/
  0001-mks5lboot-dualboot-onb-patcher.patch   dualboot ONB-patch infra

tools/
  onb_patch/        the self-patching ONB patcher: onb_patch.c (the
                      on-device decompress/patch/recompress), the word-patch
                      table (onb_patch_data.h), the vendored
                      Tiano codec (tiano/, BSD/MIT) + crc32.c, and a
                      maintainer-only host test (run_test.sh).
  apply_inplace_mode.py   adds the DUALBOOT_INPLACE build variant
  apply_piezo_honesty.py  fail-closed + honest install piezo
  apply_onb_patch.py    installs onb_patch + wires the Tiano codec into
                          the dualboot build (WNDBIT=9)
  flsh_patch/       the NOR flsh file patcher: flsh_patch.c (on-device,
                      streaming), disk_lba48.json + disk_lba48.py (the
                      1.1.2 Disk Mode LBA48 blob), host tests
  apply_flsh_patch.py   adds it to install.dfu (stock 1.1.2 ONB, blob in
                          the slot) and the DUALBOOT_FLSHPATCH variant
scripts/
  setup.sh            pipeline entry point (no inputs)
  build_inplace.sh    dist/install.dfu
  build_flshpatch.sh  dist/flsh-patch.dfu (PROBE=1: dist/flsh-probe.dfu)
rockbox/              submodule, pinned to Rockbox tag v4.0-final
```

## Prerequisites

- Rockbox's pinned cross-toolchain `arm-elf-eabi-gcc` (binutils 2.38 +
  GCC 9.5.0, built via `rockbox/tools/rockboxdev.sh`).
- `python3`, `gcc`, `make`, `git`, `libusb-1.0` headers (for `mks5lboot`).

## Status

Hardware-confirmed on iPod Classic, firmware 2.0.4 (2026-11-06): the
universal installer applies (happy chord), the device boots stock, and the
patched ONB boots a custom plaintext OSOS. The `773641a1` driver and the
patch are byte-identical on 1.1.2 and 2.0.4, so the same `install.dfu`
serves both.

Disk Mode LBA48 on 1.1.2 (2026-11-21): `install.dfu` with the `disk` blob
installed both the ONB patch and the `disk` patch on two 1.1.2 iPods (two
happy chords). On a 256 GB iPod, button Disk Mode then showed the whole
disk (256,154,275,840 bytes, 500,301,320 sectors) instead of 128 GiB.

## Project scope

This project recombines ideas, research and code from
[Rockbox](https://www.rockbox.org/), [freemyipod](https://freemyipod.org/)
and [wInd3x](https://github.com/freemyipod/wInd3x) to extend what the
original iPod Classic firmware can do: letting owners run independently
developed firmware on their own devices, alongside the original one. It is
a hobbyist interoperability project. It has nothing to do with media DRM,
content access or account/activation features, and it ships no Apple code,
firmware or keys.

## License

GNU General Public License, version 3 or (at your option) any later version
(GPL-3.0-or-later); see [`LICENSE`](LICENSE). Rockbox's code that the installer
is built from is GPL-2.0-or-later, which allows this.

Third-party code used by this project:

- `tools/onb_patch/tiano/` — the Tiano compression codec from Intel's
  [EDK II](https://github.com/tianocore/edk2) (© 2004–2018 Intel
  Corporation, BSD-2-Clause / BSD-2-Clause-Patent), as adapted by
  [uefi-firmware-parser](https://github.com/theopolis/uefi-firmware-parser)
  (© Teddy Reed, Hector Martin; MIT), with small local changes. See
  [`tools/onb_patch/tiano/LICENSE`](tools/onb_patch/tiano/LICENSE).
- `rockbox/` — submodule pointer to upstream
  [Rockbox](https://github.com/Rockbox/rockbox) (GPLv2+). The installer is
  built from Rockbox's `mks5lboot` dual-boot code (© 2015 Cástor Muñoz);
  `patches/0001` and `tools/apply_*.py` modify it.

## Acknowledgements

- **Rockbox** and its contributors, especially Cástor Muñoz, author of the
  iPod Classic `mks5lboot` dual-boot installer this project is built on.
- **freemyipod** and its contributors, for years of public documentation
  of iPod boot ROMs, image formats and NOR layout.
- **wInd3x** by Serge "q3k" Bazanski and the freemyipod contributors, the
  DFU toolkit used during development and for device restore.
- **Intel EDK II** and **uefi-firmware-parser** (Teddy Reed, Hector
  Martin), for the Tiano codec.

## AI disclosure

Parts of this project (code, scripts and documentation) were written with
the help of an AI coding assistant, Anthropic's Claude (Claude Code),
under the direction and review of the human maintainer. Commits with
AI-assisted work carry a `Co-Authored-By: Claude` trailer.

## Trademark notice

iPod and iPod Classic are trademarks of Apple Inc., used here only to
describe the hardware this project targets. This project is not affiliated
with, endorsed by, or sponsored by Apple Inc.
