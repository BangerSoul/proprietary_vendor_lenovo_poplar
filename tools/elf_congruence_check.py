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

    bad_relr = []
    for _root, _, _files in os.walk(vdir):
        for _fn in sorted(_files):
            _p = os.path.join(_root, _fn)
            try:
                with open(_p, "rb") as _f:
                    _d = _f.read()
            except OSError:
                continue
            if _d[:4] != b"\x7fELF" or len(_d) < 64 or _d[5] != 1:
                continue
            _is64 = (_d[4] == 2)
            _etype, = struct.unpack_from("<H", _d, 0x10)
            if _etype == 1:
                continue
            if _is64:
                _phoff, _shoff = struct.unpack_from("<QQ", _d, 0x20)
                _phentsz, _phnum, _shentsz, _shnum, _shstrndx = struct.unpack_from("<HHHHH", _d, 0x36)
            else:
                _phoff, _shoff = struct.unpack_from("<II", _d, 0x1C)
                _phentsz, _phnum, _shentsz, _shnum, _shstrndx = struct.unpack_from("<HH HHH".replace(" ", ""), _d, 0x2A)
            _loads, _dyn = [], None
            for _i in range(_phnum):
                _o = _phoff + _i * _phentsz
                if _o + _phentsz > len(_d):
                    break
                _pt, = struct.unpack_from("<I", _d, _o)
                if _is64:
                    _poff, _pvaddr, _, _pfz, _pmz = struct.unpack_from("<QQQQQ", _d, _o + 8)
                else:
                    _poff, _pvaddr, _, _pfz, _pmz = struct.unpack_from("<IIIII", _d, _o + 4)
                if _pt == 1:
                    _loads.append((_pvaddr, _pvaddr + _pmz, _poff, _pfz))
                elif _pt == 2:
                    _dyn = (_poff, _pfz)
            _secs = []
            for _i in range(_shnum):
                _o = _shoff + _i * _shentsz
                if _o + _shentsz > len(_d):
                    break
                _sn, _st = struct.unpack_from("<II", _d, _o)
                if _is64:
                    _sf, _sa, _so, _ssz = struct.unpack_from("<QQQQ", _d, _o + 8)
                else:
                    _sf, _sa, _so, _ssz = struct.unpack_from("<IIII", _d, _o + 8)
                _secs.append((_sn, _st, _sf, _sa, _so, _ssz))
            _strblob = b""
            if _shstrndx < len(_secs):
                _, _, _, _, _sso, _sssz = _secs[_shstrndx]
                _strblob = _d[_sso:_sso + _sssz]
            _relr_sec = None
            for _sn, _st, _sf, _sa, _so, _ssz in _secs:
                if not (_sf & 0x2) or _ssz == 0:
                    continue
                _nm = _strblob[_sn:_strblob.find(b"\0", _sn)].decode("utf-8", "replace") if _strblob else ""
                if _st in (19, 0x6FFFFF00) or _nm in (".relr.dyn", ".android.relr.dyn"):
                    _relr_sec = (_sa, _so, _ssz)
                    break
            _dt_relr = _dt_relrsz = None
            if _dyn is not None:
                _ds, _dz = _dyn
                _esz = 16 if _is64 else 8
                for _o in range(_ds, min(_ds + _dz, len(_d)) - _esz + 1, _esz):
                    _t, _v = struct.unpack_from("<QQ" if _is64 else "<II", _d, _o)
                    if _t == 0:
                        break
                    if _t in (36, 0x6FFFE000):
                        _dt_relr = _v
                    elif _t in (35, 0x6FFFE001):
                        _dt_relrsz = _v
            if _dt_relr is not None:
                _rel = os.path.relpath(_p, vdir)
                if _relr_sec is None or _dt_relr != _relr_sec[0]:
                    bad_relr.append(f"{_rel}: DT_RELR=0x{_dt_relr:x} != section=0x{_relr_sec[0] if _relr_sec else 0:x}")
                else:
                    _foff = next((_po + (_dt_relr - _pv) for _pv, _pe, _po, _pf in _loads if _pv <= _dt_relr < _pe and (_dt_relr - _pv) < _pf), None)
                    _sz = _dt_relrsz or _relr_sec[2]
                    if _foff is None or _foff + _sz > len(_d):
                        bad_relr.append(f"{_rel}: DT_RELR=0x{_dt_relr:x} unmapped")
                    elif b"\x5a\x5a\x5a\x5a" in _d[_foff:_foff + _sz]:
                        bad_relr.append(f"{_rel}: DT_RELR=0x{_dt_relr:x} points to 0x5a wipe bytes")

    print(f"ELF congruence audit: {vdir}")
    print(f"  Audited Bionic ELFs     : {total}")
    print(f"  Unexpected BAD_4K       : {len(bad_4k_unexpected)}")
    print(f"  Upstream 4K quirks      : {len(bad_4k_quirks)}")
    print(f"  Broken PT_GNU_PROPERTY  : {len(bad_prop)}")
    print(f"  Broken DT_RELR          : {len(bad_relr)}")
    print(f"  Mixed libcxx_stk+Lineage: {len(mixed_cxx)}")
    for item in bad_4k_unexpected[:20]:
        print("  [BAD_4K]", item)
    for item in bad_prop[:20]:
        print("  [BAD_GNU_PROP]", item)
    for item in mixed_cxx[:20]:
        print("  [MIXED_STK]", item)

    for m in bad_relr:
        print(f"  [FAIL] DT_RELR: {m}")
    failed = bool(bad_4k_unexpected or bad_prop or bad_relr or mixed_cxx)
    if args.strict and failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
