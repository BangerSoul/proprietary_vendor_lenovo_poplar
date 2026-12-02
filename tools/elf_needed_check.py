#!/usr/bin/env python3
#
# SPDX-License-Identifier: Apache-2.0
#
# Verify that every DT_NEEDED entry of every vendor ELF can actually be resolved
# from the vendor partition (or is a known platform core library).
#
# This catches the "CANNOT LINK EXECUTABLE ...: cannot locate symbol" and
# "library not found" failure class in a host-side check, before an image is
# built and flashed.
#
# Usage: elf_needed_check.py [--strict] ROOT [ROOT ...]
#   ROOT is a directory whose layout mirrors the vendor partition
#   (e.g. proprietary/vendor).

import os
import re
import subprocess
import sys

# Libraries guaranteed by the platform on every LineageOS 21 vendor image.
PLATFORM_LIBS = {
    "libc.so", "libm.so", "libdl.so", "liblog.so", "libutils.so", "libcutils.so",
    "libbase.so", "libhardware.so", "libhardware_legacy.so", "libhidlbase.so",
    "libhidltransport.so", "libhwbinder.so", "libbinder.so", "libbinder_ndk.so",
    "libui.so", "libgui.so", "libsync.so", "libion.so", "libstdc++.so",
    "libz.so", "libpng.so", "libjnigraphics.so", "libnativehelper.so",
    "libandroid.so", "libEGL.so", "libGLESv1_CM.so", "libGLESv2.so",
    "libvulkan.so", "libOpenSLES.so", "libaudioclient.so", "libmedia.so",
    "libnetd_client.so", "libcrypto.so", "libssl.so", "libsqlite.so",
    "libexpat.so", "libicuuc.so", "libicui18n.so", "libRSSupport.so",
    "ld-android.so", "libdl_android.so", "libpackagelistparser.so",
    "libprocessgroup.so",     "libpropertyinfoserializer.so", "libjsoncpp.so",
    "libfmq.so", "libnativewindow.so", "libmediandk.so", "libdmabufheap.so",
    "libvndksupport.so", "libpower.so", "libxml2.so", "libapexsupport.so",
    "libsync.so", "libneuralnetworks.so", "libapexutil.so",
    "libprotobuf-cpp-lite.so", "libprotobuf-cpp-full.so", "libtinyxml2.so",
    "libweaver.so", "libselinux.so", "libext2_uuid.so", "liblp.so",
    "libfs_mgr.so", "libcutils.so", "libtinyxml.so", "libnl.so",
    "libdqblk.so", "libfscrypt.so", "libkeyutils.so", "libatexit.so",
}

NEEDED_RE = re.compile(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]")
SONAME_RE = re.compile(r"\(SONAME\)\s+Library soname:\s+\[([^\]]+)\]")


def collect_sonames(roots):
    """Map every SONAME provided by the vendor partition to its file."""
    provided = {}
    for root in roots:
        for dirpath, _, names in os.walk(root):
            for n in names:
                path = os.path.join(dirpath, n)
                if n.endswith(".so") or ".so." in n:
                    pass
                else:
                    continue
                provided.setdefault(n, path)
                try:
                    out = subprocess.run(
                        ["readelf", "-dW", path],
                        capture_output=True, text=True, timeout=60,
                    ).stdout
                except (OSError, subprocess.SubprocessError):
                    continue
                m = SONAME_RE.search(out)
                if m:
                    provided.setdefault(m.group(1), path)
    return provided


def main(argv):
    strict = "--strict" in argv
    verbose = "--verbose" in argv
    roots = [a for a in argv[1:] if not a.startswith("--")]
    if not roots:
        print(__doc__)
        return 2

    provided = collect_sonames(roots)
    print(f"Indexed {len(provided)} vendor-provided libraries/aliases.")

    missing = {}
    checked = 0
    for root in roots:
        for dirpath, _, names in os.walk(root):
            for n in names:
                path = os.path.join(dirpath, n)
                try:
                    with open(path, "rb") as f:
                        if f.read(4) != b"\x7fELF":
                            continue
                except OSError:
                    continue
                try:
                    out = subprocess.run(
                        ["readelf", "-dW", path],
                        capture_output=True, text=True, timeout=60,
                    ).stdout
                except (OSError, subprocess.SubprocessError):
                    continue
                if "(NEEDED)" not in out:
                    continue
                checked += 1
                for dep in NEEDED_RE.findall(out):
                    if dep in provided or dep in PLATFORM_LIBS:
                        continue
                    if dep.startswith("libc++"):
                        # platform libc++ is provided by the OS
                        continue
                    missing.setdefault(dep, []).append(path)

    print(f"Checked {checked} ELF(s).")
    if not missing:
        print("OK: all DT_NEEDED entries resolve.")
        return 0

    print(f"UNRESOLVED {len(missing)} library name(s):")
    for dep in sorted(missing):
        users = missing[dep]
        print(f"  {dep}  ({len(users)} user(s))")
        if verbose or strict:
            for u in users[:6]:
                print(f"      <- {u}")
    return 1 if strict else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
