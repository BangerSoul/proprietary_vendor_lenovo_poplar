#!/bin/bash
#
# SPDX-FileCopyrightText: 2016 The CyanogenMod Project
# SPDX-FileCopyrightText: 2017-2024 The LineageOS Project
# SPDX-License-Identifier: Apache-2.0
#

set -e

DEVICE=poplar
VENDOR=lenovo

MY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ANDROID_ROOT="$(cd "${MY_DIR}/../../.." 2>/dev/null && pwd || echo "")"

CLEAN_VENDOR=true
KANG=
SECTION=
SRC=

normalize_path() {
    local P="$1"
    if [ -z "$P" ] || [ "$P" = "adb" ]; then
        echo "$P"
        return
    fi
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -u "$P"
    elif [[ "$P" =~ ^[A-Za-z]:[\\/] ]]; then
        local DRIVE="${P:0:1}"
        DRIVE="$(echo "$DRIVE" | tr '[:upper:]' '[:lower:]')"
        local REST="${P:2}"
        REST="${REST//\\//}"
        if [ -d "/mnt/${DRIVE}" ]; then
            echo "/mnt/${DRIVE}${REST}"
        else
            echo "/${DRIVE}${REST}"
        fi
    else
        echo "$P"
    fi
}

while [ "${#}" -gt 0 ]; do
    case "${1}" in
        -n | --no-cleanup)
            CLEAN_VENDOR=false
            ;;
        -k | --kang)
            KANG="--kang"
            ;;
        --section)
            SECTION="${2}"
            shift
            CLEAN_VENDOR=false
            ;;
        -s | --source)
            SRC="${2}"
            shift
            ;;
        *)
            SRC="${1}"
            ;;
    esac
    shift
done

if [ -z "${SRC}" ]; then
    SRC="adb"
else
    SRC="$(normalize_path "${SRC}")"
fi

PROPRIETARY_DIR="${MY_DIR}/proprietary"
PROPLIST="${MY_DIR}/proprietary-files.txt"

if [ ! -f "${PROPLIST}" ]; then
    echo "Error: Proprietary files list not found at ${PROPLIST}!"
    exit 1
fi

if [ "${CLEAN_VENDOR}" = true ]; then
    echo "Cleaning existing proprietary directory: ${PROPRIETARY_DIR}"
    rm -rf "${PROPRIETARY_DIR}"
fi
mkdir -p "${PROPRIETARY_DIR}"

TOTAL=0
SUCCESS=0
MISSING=0
IN_SECTION=true

if [ -n "${SECTION}" ]; then
    IN_SECTION=false
    echo "Extracting only section: ${SECTION}"
fi

echo "Extracting proprietary files from source: ${SRC}"

while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"

    if [[ "$line" =~ ^# ]]; then
        if [ -n "${SECTION}" ]; then
            SEC_HEADER="${line###}"
            SEC_HEADER="${SEC_HEADER#"${SEC_HEADER%%[![:space:]]*}"}"
            SEC_HEADER_LOWER="$(echo "$SEC_HEADER" | tr '[:upper:]' '[:lower:]')"
            TARGET_SEC_LOWER="$(echo "$SECTION" | tr '[:upper:]' '[:lower:]')"
            if [[ "$SEC_HEADER_LOWER" == *"$TARGET_SEC_LOWER"* ]]; then
                IN_SECTION=true
            else
                IN_SECTION=false
            fi
        fi
        continue
    fi

    [ -z "$line" ] && continue
    [ "$IN_SECTION" = false ] && continue

    PINNED_HASH=""
    if [[ "$line" =~ \| ]]; then
        PINNED_HASH="$(echo "$line" | cut -d'|' -f2 | tr '[:upper:]' '[:lower:]')"
        line="${line%%|*}"
    fi

    line="${line#-}"
    line="${line%%;*}"

    if [[ "$line" =~ : ]]; then
        SRC_FILE="${line%%:*}"
        DST_FILE="${line##*:}"
    else
        SRC_FILE="$line"
        DST_FILE="$line"
    fi

    TOTAL=$((TOTAL + 1))
    TARGET_PATH="${PROPRIETARY_DIR}/${DST_FILE}"
    mkdir -p "$(dirname "${TARGET_PATH}")"

    COPIED=false
    if [ "${SRC}" = "adb" ]; then
        for CANDIDATE in "/${SRC_FILE}" "/system/${SRC_FILE}" "/vendor/${SRC_FILE#vendor/}"; do
            if adb pull "${CANDIDATE}" "${TARGET_PATH}" >/dev/null 2>&1; then
                COPIED=true
                break
            fi
        done
    else
        REL_VENDOR="${SRC_FILE#vendor/}"
        REL_VDLKM="${SRC_FILE#vendor_dlkm/}"
        REL_SDLKM="${SRC_FILE#system_dlkm/}"
        for CANDIDATE in \
            "${SRC}/${SRC_FILE}" \
            "${SRC}/${SRC_FILE#/}" \
            "${SRC}/vendor/${REL_VENDOR}" \
            "${SRC}/vendor_dlkm/${REL_VDLKM}" \
            "${SRC}/system_dlkm/${REL_SDLKM}" \
            "${SRC}/system/${SRC_FILE}" \
            "${SRC}/system/vendor/${REL_VENDOR}" \
            "${SRC}/image/${SRC_FILE}" \
            "${SRC}/image/vendor/${REL_VENDOR}" \
            "${SRC}/${REL_VENDOR}" \
            "${SRC}/${REL_VDLKM}" \
            "${SRC}/${REL_SDLKM}"; do
            if [ -f "${CANDIDATE}" ]; then
                cp -f "${CANDIDATE}" "${TARGET_PATH}"
                COPIED=true
                break
            fi
        done
    fi

    if [ "${COPIED}" = true ]; then
        SUCCESS=$((SUCCESS + 1))
        if [ -n "${PINNED_HASH}" ] && [ -z "${KANG}" ]; then
            ACTUAL_HASH="$(sha1sum "${TARGET_PATH}" 2>/dev/null | awk '{print $1}')"
            if [ -n "${ACTUAL_HASH}" ] && [ "${ACTUAL_HASH}" != "${PINNED_HASH}" ]; then
                echo "Warning: Hash mismatch on ${DST_FILE} (expected ${PINNED_HASH}, got ${ACTUAL_HASH})"
            fi
        fi
    else
        MISSING=$((MISSING + 1))
        echo "  [MISSING] ${SRC_FILE}"
    fi
done <"${PROPLIST}"

echo "Extraction complete: ${SUCCESS}/${TOTAL} extracted, ${MISSING} missing."
if [ "${MISSING}" -gt 0 ]; then
    echo "Error: Missing ${MISSING} required proprietary files!"
    exit 1
fi

PATCHELF_BIN=""
for cand in \
    "${ANDROID_ROOT}/prebuilts/extract-tools/linux-x86/bin/patchelf-0_18" \
    "${ANDROID_ROOT}/prebuilts/extract-tools/linux-x86/bin/patchelf-0_17_2" \
    "$(command -v patchelf 2>/dev/null || true)"; do
    if [ -n "${cand}" ] && [ -x "${cand}" ]; then
        PATCHELF_BIN="${cand}"
        break
    fi
done
if [ -z "${PATCHELF_BIN}" ]; then
    echo "Error: patchelf binary not found!"
    exit 1
fi

echo "Applying Stock C++/ABI isolation (patchelf) + init/dlkm fixups with ${PATCHELF_BIN}..."
python3 - "${MY_DIR}" "${PATCHELF_BIN}" <<'PY'
import os, re, subprocess, sys
from pathlib import Path

my_dir = Path(sys.argv[1])
patchelf = sys.argv[2]
prop_dir = my_dir / "proprietary"
proplist = my_dir / "proprietary-files.txt"

# 1. Build bitness-specific SONAME/NEEDED rename maps directly from proprietary-files.txt
rename32 = {}
rename64 = {}
for raw in proplist.read_text().splitlines():
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    line = line.split("|", 1)[0].lstrip("-").split(";", 1)[0]
    if ":" not in line:
        continue
    src, dst = line.split(":", 1)
    sbase = Path(src).name
    dbase = Path(dst).name
    if sbase == dbase or not dst.endswith(".so"):
        continue
    if dst.startswith("vendor/lib/"):
        rename32[sbase] = dbase
    elif dst.startswith("vendor/lib64/"):
        rename64[sbase] = dbase

print(f"patchelf maps: 32-bit={len(rename32)} renames, 64-bit={len(rename64)} renames")

# 2. Deduplicate system_dlkm/lib/modules/modules.load while preserving order
sd_load = prop_dir / "system_dlkm/lib/modules/modules.load"
if sd_load.is_file():
    seen = set()
    unique = []
    for l in sd_load.read_text().splitlines():
        ls = l.strip()
        if ls and ls not in seen:
            seen.add(ls)
            unique.append(ls)
    sd_load.write_text("\n".join(unique) + "\n")

# 3. Ensure vendor.all.modules.ready is NOT forced to 1 in init.mt8786.rc (init.mtkgki.rc handles insmod_sh -> ready)
mt_rc = prop_dir / "vendor/etc/init/hw/init.mt8786.rc"
if mt_rc.is_file():
    lines = mt_rc.read_text().splitlines()
    new_lines = []
    for l in lines:
        if l.strip() == "setprop vendor.all.modules.ready 1":
            new_lines.append("    # Disabled for GKI DLKM bringup: init.mtkgki.rc insmod_sh owns vendor.all.modules.ready")
            new_lines.append("    # setprop vendor.all.modules.ready 1")
        else:
            new_lines.append(l)
    mt_rc.write_text("\n".join(new_lines) + "\n")

# 4. Strip Stock prop_init / ro.boot.fingerprint override block from init.project.rc
proj_rc = prop_dir / "vendor/etc/init/hw/init.project.rc"
if proj_rc.is_file():
    txt = proj_rc.read_text()
    idx = txt.find("# start service for factory")
    if idx != -1:
        txt = txt[:idx].rstrip() + "\n"
        proj_rc.write_text(txt)

# 5. Executable bits on vendor/bin scripts
for sub in ["vendor/bin", "vendor/bin/hw"]:
    bdir = prop_dir / sub
    if bdir.is_dir():
        for p in bdir.iterdir():
            if p.is_file():
                p.chmod(p.stat().st_mode | 0o755)

# 6. Patch SONAME and DT_NEEDED on every extracted ELF in proprietary/vendor/
vendor_prop = prop_dir / "vendor"
elfs = []
for root, _, files in os.walk(vendor_prop):
    for f in files:
        p = Path(root) / f
        with open(p, "rb") as fp:
            hdr = fp.read(20)
        if hdr[:4] == b"\x7fELF":
            elfs.append((p, hdr[4]))

soname_set = 0
needed_patched = 0
for p, ei_class in sorted(elfs):
    rmap = rename32 if ei_class == 1 else rename64
    r = subprocess.run(["readelf", "-d", str(p)], capture_output=True, text=True, check=True)
    needed = re.findall(r'\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]', r.stdout)
    cur_soname_m = re.search(r'\(SONAME\)\s+Library soname:\s+\[([^\]]+)\]', r.stdout)
    cur_soname = cur_soname_m.group(1) if cur_soname_m else None

    args = []
    if p.name in set(rmap.values()) and cur_soname != p.name:
        args.extend(["--set-soname", p.name])
        soname_set += 1
    for dep in needed:
        if dep in rmap:
            args.extend(["--replace-needed", dep, rmap[dep]])
    if args:
        subprocess.run([patchelf] + args + [str(p)], check=True)
        needed_patched += 1

print(f"Patched {len(elfs)} ELFs: {soname_set} SONAMEs set, {needed_patched} ELFs updated via patchelf.")
PY

# patchelf relocates .dynsym/.dynstr and renumbers sections whenever it has to grow
# .dynstr (every --replace-needed with a longer library name), but leaves st_shndx
# pointing at the old section numbers.  ld.lld validates that field, so unpatched
# blobs fail at runtime with "cannot locate symbol _ZN7android...".  Recompute it.
echo "Updating Stock init service path for Soong-safe multihal binary..."
MULTIHAL_RC="${MY_DIR}/proprietary/vendor/etc/init/android.hardware.sensors-service-multihal-mtk.rc"
if [ -f "${MULTIHAL_RC}" ]; then
    sed -i 's|/vendor/bin/hw/android\.hardware\.sensors-service\.multihal$|/vendor/bin/hw/android.hardware.sensors-service.multihal.mtk|' "${MULTIHAL_RC}"
fi

echo "Repairing st_shndx on extracted ELFs (patchelf section relayout)..."
# Run per Android ELF tree so TrustZone TEE .ta binaries under thh/ta/ remain byte-identical to Stock.
for elf_dir in \
    "${MY_DIR}/proprietary/vendor/bin" \
    "${MY_DIR}/proprietary/vendor/lib" \
    "${MY_DIR}/proprietary/vendor/lib64"; do
    [ -d "${elf_dir}" ] && python3 "${MY_DIR}/tools/elf_shndx_repair.py" "${elf_dir}"
done

# Report the TEEI TA payload and init start ordering. A missing TA leaves the
# kernel boot_decryto_lock held and deadlocks Beanpod keymaster at first use,
# which shows up on device as a boot that simply stops.
echo "Auditing TEEI TA payload and init ordering..."
python3 "${MY_DIR}/tools/teei_ta_check.py" "${MY_DIR}" || true

"${MY_DIR}/setup-makefiles.sh"
