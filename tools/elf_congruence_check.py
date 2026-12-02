#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify ELF page congruence, PT_GNU_PROPERTY validity, and Stock *_stk ABI isolation.

Run against either `proprietary/vendor` before commit or an extracted CI `$OUT/vendor`
(e.g. from `fsck.erofs --extract`) before publishing or flashing images.
"""

import argparse
import os
import struct
import subprocess
import sys

DEFAULT_PREBUILT_4K_QUIRKS = frozenset({
    "lib64/mt6768/libneuron_adapter_mgvi.so",
})


def _read_u16(buf, off):
    return struct.unpack_from("<H", buf, off)[0]


def _read_u32(buf, off):
    return struct.unpack_from("<I", buf, off)[0]


def _read_u64(buf, off):
    return struct.unpack_from("<Q", buf, off)[0]


def audit_elf(path, rel, data):
    """Return (bad_4k_list, bad_gnu_prop_list) for one Bionic ELF."""
    is64 = data[4] == 2
    e_phoff = _read_u64(data, 32) if is64 else _read_u32(data, 28)
    e_phentsize = _read_u16(data, 54 if is64 else 42)
    e_phnum = _read_u16(data, 56 if is64 else 44)
    loads = []
    gnu_props = []
    bad_4k = []
    bad_prop = []

    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        if off + e_phentsize > len(data):
            break
        if is64:
            p_type, _, p_off, p_va, _, p_fsz, _, _ = struct.unpack_from("<IIQQQQQQ", data, off)
        else:
            p_type, p_off, p_va, _, p_fsz, _, _, _ = struct.unpack_from("<IIIIIIII", data, off)
        if p_type == 1:
            loads.append((p_off, p_va, p_fsz))
            if (p_off % 0x1000) != (p_va % 0x1000):
                bad_4k.append((rel, hex(p_off), hex(p_va)))
        elif p_type == 0x6474e553:
            gnu_props.append((p_off, p_va, p_fsz))

    for _, gva, _ in gnu_props:
        found = False
        for loff, lva, lfsz in loads:
            page_va = lva & ~0xFFF
            if page_va <= gva < lva + lfsz:
                found = True
                file_off = (loff & ~0xFFF) + (gva - page_va)
                if file_off + 12 > len(data):
                    bad_prop.append((rel, "truncated"))
                else:
                    namesz, _, ntype = struct.unpack_from("<III", data, file_off)
                    name = data[file_off + 12:file_off + 12 + min(namesz, 8)]
                    if ntype != 5 or name[:4] != b"GNU\x00":
                        bad_prop.append((rel, f"namesz={namesz} ntype={ntype} name={name!r}"))
                break
        if not found:
            bad_prop.append((rel, "unmapped PT_GNU_PROPERTY"))

    return bad_4k, bad_prop


def get_needed(path):
    try:
        out = subprocess.check_output(["patchelf", "--print-needed", path], text=True, stderr=subprocess.DEVNULL)
        return out.splitlines()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []


def collect_stk_bases(vendor_dir):
    bases = {32: {"libc++.so"}, 64: {"libc++.so"}}
    for bits, ld in ((32, "lib"), (64, "lib64")):
        d = os.path.join(vendor_dir, ld)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if fn.endswith("_stk.so"):
                bases[bits].add(fn[:-7] + ".so")
    return bases


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("vendor_dir", help="Path to vendor root (e.g. proprietary/vendor or extracted vendor/)")
    ap.add_argument("--strict", action="store_true", help="Exit non-zero on any regression")
    args = ap.parse_args()

    vdir = os.path.abspath(args.vendor_dir)
    stk_bases = collect_stk_bases(vdir)
    total = 0
    bad_4k_unexpected = []
    bad_4k_quirks = []
    bad_prop = []
    mixed_cxx = []

    for root, _, files in os.walk(vdir):
        for fn in sorted(files):
            if fn.endswith(".ta"):
                continue
            p = os.path.join(root, fn)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            try:
                with open(p, "rb") as fp:
                    hdr = fp.read(64)
                    if len(hdr) < 52 or hdr[:4] != b"\x7fELF" or hdr[4] not in (1, 2):
                        continue
                    fp.seek(0)
                    data = fp.read()
            except OSError:
                continue

            total += 1
            rel = os.path.relpath(p, vdir)
            b4k, bprop = audit_elf(p, rel, data)
            for item in b4k:
                if item[0] in DEFAULT_PREBUILT_4K_QUIRKS:
                    bad_4k_quirks.append(item)
                else:
                    bad_4k_unexpected.append(item)
            bad_prop.extend(bprop)

            bits = 64 if data[4] == 2 else 32
            need = set(get_needed(p))
            if "libcxx_stk.so" in need:
                bad_refs = sorted(n for n in need if n in stk_bases[bits])
                if bad_refs:
                    mixed_cxx.append((rel, bad_refs))

    print(f"ELF congruence audit: {vdir}")
    print(f"  Audited Bionic ELFs     : {total}")
    print(f"  Unexpected BAD_4K       : {len(bad_4k_unexpected)}")
    print(f"  Upstream 4K quirks      : {len(bad_4k_quirks)}")
    print(f"  Broken PT_GNU_PROPERTY  : {len(bad_prop)}")
    print(f"  Mixed libcxx_stk+Lineage: {len(mixed_cxx)}")
    for item in bad_4k_unexpected[:20]:
        print("  [BAD_4K]", item)
    for item in bad_prop[:20]:
        print("  [BAD_GNU_PROP]", item)
    for item in mixed_cxx[:20]:
        print("  [MIXED_STK]", item)

    failed = bool(bad_4k_unexpected or bad_prop or mixed_cxx)
    if args.strict and failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
