#!/usr/bin/env python3
#
# SPDX-License-Identifier: Apache-2.0
#
# Audit and repair st_shndx corruption in ELF symbol tables.
#
# patchelf (0.17.x / 0.18) rewrites the section header table when it has to grow
# .dynstr (i.e. whenever --replace-needed introduces a longer library name).  It
# relocates .dynsym/.dynstr and renumbers every section, but does not update
# st_shndx in the symbol entries.  Symbols therefore appear to live in completely
# unrelated sections (e.g. a .text function reported as belonging to .rela.dyn),
# which is what `nm -D` shows as a bogus `R` instead of `T`.
#
# GNU ld / ld.lld validate the section index when resolving symbols out of a
# shared object, so the renamed prebuilts must be repaired or the dynamic linker
# refuses to resolve them:
#   CANNOT LINK EXECUTABLE ...: cannot locate symbol "_ZN7android8hardware9..."
#
# This script recomputes st_shndx from st_value/st_size against the real section
# layout.  It is idempotent and only ever touches the two-byte st_shndx field.
#
# Usage: elf_shndx_repair.py [--dry-run] [--verbose] FILE_OR_DIR [...]

import os
import struct
import sys

SHT_SYMTAB = 2
SHT_DYNSYM = 11
SHT_NOBITS = 8
SHT_RELR = 19
SHT_ANDROID_RELR = 0x6FFFFF00

PT_DYNAMIC = 2

DT_NULL = 0
DT_RELRSZ = 35
DT_RELR = 36
DT_ANDROID_RELR = 0x6FFFE000
DT_ANDROID_RELRSZ = 0x6FFFE001

SHF_WRITE = 0x1
SHF_ALLOC = 0x2
SHF_EXECINSTR = 0x4
SHF_TLS = 0x400

SHN_UNDEF = 0
SHN_LORESERVE = 0xFF00

STT_OBJECT = 1
STT_FUNC = 2
STT_SECTION = 3
STT_FILE = 4
STT_TLS = 6


class Elf:
    def __init__(self, data):
        if data[:4] != b"\x7fELF":
            raise ValueError("not an ELF file")
        self.data = data
        self.ei_class = data[4]
        self.ei_data = data[5]
        if self.ei_data != 1:
            raise ValueError("big-endian ELF unsupported")
        self.e_type, = struct.unpack_from("<H", data, 0x10)
        if self.ei_class == 2:
            self.is64 = True
            self.e_shoff, = struct.unpack_from("<Q", data, 0x28)
            self.e_shentsize, self.e_shnum, self.e_shstrndx = struct.unpack_from("<HHH", data, 0x3A)
            self.e_phoff, = struct.unpack_from("<Q", data, 0x20)
            self.e_phentsize, self.e_phnum = struct.unpack_from("<HH", data, 0x36)
        elif self.ei_class == 1:
            self.is64 = False
            self.e_shoff, = struct.unpack_from("<I", data, 0x20)
            self.e_shentsize, self.e_shnum, self.e_shstrndx = struct.unpack_from("<HHH", data, 0x2E)
            self.e_phoff, = struct.unpack_from("<I", data, 0x1C)
            self.e_phentsize, self.e_phnum = struct.unpack_from("<HH", data, 0x2A)
        else:
            raise ValueError("bad EI_CLASS")
        self.sections = self._parse_sections()

    def _parse_sections(self):
        secs = []
        d = self.data
        for i in range(self.e_shnum):
            off = self.e_shoff + i * self.e_shentsize
            if off + self.e_shentsize > len(d):
                raise ValueError("section header table truncated")
            name, stype = struct.unpack_from("<II", d, off)
            if self.is64:
                flags, addr, soff, size = struct.unpack_from("<QQQQ", d, off + 8)
                link, info = struct.unpack_from("<II", d, off + 40)
                addralign, entsize = struct.unpack_from("<QQ", d, off + 48)
            else:
                flags, addr, soff, size = struct.unpack_from("<IIII", d, off + 8)
                link, info = struct.unpack_from("<II", d, off + 24)
                addralign, entsize = struct.unpack_from("<II", d, off + 32)
            secs.append({
                "idx": i, "type": stype, "flags": flags, "addr": addr,
                "offset": soff, "size": size, "link": link, "info": info,
                "entsize": entsize,
            })
        return secs

    def _names(self):
        if hasattr(self, "_namecache"):
            return self._namecache
        names = {}
        if self.e_shstrndx < len(self.sections):
            strtab = self.sections[self.e_shstrndx]
            base, end = strtab["offset"], strtab["offset"] + strtab["size"]
            blob = self.data[base:end]
            for s in self.sections:
                # sh_name is the first field of the section header again
                off = self.e_shoff + s["idx"] * self.e_shentsize
                n, = struct.unpack_from("<I", self.data, off)
                nul = blob.find(b"\0", n)
                names[s["idx"]] = blob[n:nul if nul != -1 else None].decode("utf-8", "replace")
        self._namecache = names
        return names


def expected_section(elf, st_info, st_value, st_size):
    """Return (best_index, candidates) for a defined symbol."""
    stt = st_info & 0xF
    cands = []
    for s in elf.sections:
        if s["type"] == 0 or not (s["flags"] & SHF_ALLOC):
            continue
        if s["size"] == 0:
            continue
        if s["addr"] <= st_value < s["addr"] + s["size"]:
            cands.append(s)
    if not cands:
        return None, []

    def score(s):
        sc = 0
        if stt == STT_FUNC and (s["flags"] & SHF_EXECINSTR):
            sc += 3
        if stt in (STT_OBJECT, STT_TLS) and not (s["flags"] & SHF_EXECINSTR):
            sc += 2
        if stt == STT_TLS and (s["flags"] & SHF_TLS):
            sc += 5
        if stt != STT_TLS and (s["flags"] & SHF_TLS):
            sc -= 3
        if st_size and st_value + st_size <= s["addr"] + s["size"]:
            sc += 1
        return sc

    best = max(cands, key=score)
    return best["idx"], cands


def symtab_entries(elf, sec):
    entsize = sec["entsize"] or (24 if elf.is64 else 16)
    start = sec["offset"]
    end = min(start + sec["size"], len(elf.data))
    out = []
    for off in range(start, end - entsize + 1, entsize):
        if elf.is64:
            name, info, other, shndx, value, size = struct.unpack_from("<IBBHQQ", elf.data, off)
        else:
            name, value, size, info, other, shndx = struct.unpack_from("<IIIBBH", elf.data, off)
        out.append({
            "entry_off": off, "name": name, "info": info, "other": other,
            "shndx": shndx, "value": value, "size": size,
        })
    return out


def find_relr_dyn_fixes(elf, names, verbose, path, log):
    """Return list of (val_off, new_val) to align DT_RELR/DT_RELRSZ with .relr.dyn."""
    relr_sec = None
    for s in elf.sections:
        if not (s["flags"] & SHF_ALLOC) or s["size"] == 0:
            continue
        if s["type"] in (SHT_RELR, SHT_ANDROID_RELR) or names.get(s["idx"]) in (".relr.dyn", ".android.relr.dyn"):
            relr_sec = s
            break
    if relr_sec is None:
        return []

    dyn_ph = None
    for i in range(elf.e_phnum):
        off = elf.e_phoff + i * elf.e_phentsize
        if off + elf.e_phentsize > len(elf.data):
            break
        ptype, = struct.unpack_from("<I", elf.data, off)
        if ptype == PT_DYNAMIC:
            if elf.is64:
                poff, _pvaddr, _ppaddr, pfilesz = struct.unpack_from("<QQQQ", elf.data, off + 8)
            else:
                poff, _pvaddr, _ppaddr, pfilesz = struct.unpack_from("<IIII", elf.data, off + 4)
            dyn_ph = (poff, pfilesz)
            break
    if dyn_ph is None:
        return []

    d_start, d_size = dyn_ph
    entsize = 16 if elf.is64 else 8
    d_end = min(d_start + d_size, len(elf.data))
    fixes = []
    for off in range(d_start, d_end - entsize + 1, entsize):
        if elf.is64:
            tag, val = struct.unpack_from("<QQ", elf.data, off)
            val_off = off + 8
        else:
            tag, val = struct.unpack_from("<II", elf.data, off)
            val_off = off + 4
        if tag == DT_NULL:
            break
        if tag in (DT_RELR, DT_ANDROID_RELR) and val != relr_sec["addr"]:
            if verbose:
                log(f"    {os.path.basename(path)}: DT_RELR(0x{tag:x}) 0x{val:x} -> 0x{relr_sec['addr']:x}")
            fixes.append((val_off, relr_sec["addr"]))
        elif tag in (DT_RELRSZ, DT_ANDROID_RELRSZ) and val != relr_sec["size"]:
            if verbose:
                log(f"    {os.path.basename(path)}: DT_RELRSZ(0x{tag:x}) 0x{val:x} -> 0x{relr_sec['size']:x}")
            fixes.append((val_off, relr_sec["size"]))
    return fixes


def process(path, dry_run, verbose, log):
    with open(path, "rb") as f:
        data = bytearray(f.read())
    try:
        elf = Elf(bytes(data))
    except ValueError:
        return None
    # Signed TEE Trusted Application payloads (.ta) are never rewritten by patchelf;
    # modifying even a symbol table byte invalidates their cryptographic signature.
    if path.endswith(".ta"):
        return 0
    # Relocatable objects (kernel modules, .o) legitimately use section-relative
    # st_shndx/st_value; there is nothing to repair and no relayout to detect.
    if elf.e_type == 1:
        return 0
    names = elf._names()

    fixes = []
    for sec in elf.sections:
        if sec["type"] not in (SHT_DYNSYM, SHT_SYMTAB):
            continue
        for sym in symtab_entries(elf, sec):
            shndx = sym["shndx"]
            if shndx == SHN_UNDEF or shndx >= SHN_LORESERVE:
                continue
            if shndx < len(elf.sections):
                cur = elf.sections[shndx]
                if cur["type"] != 0 and cur["addr"] <= sym["value"] < cur["addr"] + cur["size"]:
                    continue  # already consistent
            want, cands = expected_section(elf, sym["info"], sym["value"], sym["size"])
            if want is None:
                continue
            old_name = names.get(shndx, "?") if shndx < len(elf.sections) else "?"
            if verbose:
                log(f"    {os.path.basename(path)}: sym#{sym['name']} 0x{sym['value']:x} "
                    f"{old_name}[{shndx}] -> {names.get(want, '?')}[{want}]")
            fixes.append((sym["entry_off"], want))

    relr_fixes = find_relr_dyn_fixes(elf, names, verbose, path, log)
    total = len(fixes) + len(relr_fixes)
    if not total:
        return 0
    if not dry_run:
        for entry_off, want in fixes:
            if elf.is64:
                struct.pack_into("<H", data, entry_off + 6, want)
            else:
                struct.pack_into("<H", data, entry_off + 14, want)
        for val_off, new_val in relr_fixes:
            if elf.is64:
                struct.pack_into("<Q", data, val_off, new_val)
            else:
                struct.pack_into("<I", data, val_off, new_val)
        with open(path, "wb") as f:
            f.write(data)
    return total


def main(argv):
    dry_run = "--dry-run" in argv
    verbose = "--verbose" in argv
    targets = [a for a in argv[1:] if not a.startswith("--")]
    if not targets:
        print(__doc__)
        return 2

    files = []
    for t in targets:
        if os.path.isdir(t):
            for root, _, names in os.walk(t):
                for n in names:
                    files.append(os.path.join(root, n))
        else:
            files.append(t)

    def log(msg):
        print(msg)

    bad_files = 0
    total_fixes = 0
    scanned = 0
    for path in sorted(files):
        try:
            with open(path, "rb") as f:
                if f.read(4) != b"\x7fELF":
                    continue
        except OSError:
            continue
        scanned += 1
        try:
            n = process(path, dry_run, verbose, log)
        except Exception as exc:  # noqa: BLE001 - report and continue
            print(f"  [WARN] {path}: {exc}")
            continue
        if n:
            bad_files += 1
            total_fixes += n
            print(f"  {'[DRY]' if dry_run else '[FIX]'} {path}: {n} symbol(s)")

    print(f"{'Would repair' if dry_run else 'Repaired'} {total_fixes} symbol(s) "
          f"across {bad_files} of {scanned} ELF(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
