#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Audit the Microtrust TEEI / Beanpod Keymaster boot chain for poplar.

Run offline against the vendor tree; no build, no device.

  ta-set    Inspect the TA store under vendor/thh/ta against the UUIDs handed
            to teei_daemon on its command line (-r/-t).  Not every UUID there
            names a payload file, so unmatched UUIDs are reported rather than
            failed.  The check that matters: the store must not be empty and
            must carry the payloads the daemon actually opens.  A missing or
            incomplete store fails TA load inside isee's teei_config_ioctl,
            which waits on a TEE completion with no timeout, so teei_daemon
            wedges in D state and vold never gets the keymaster it needs to
            unwrap /metadata's key.  That is a silent hang, not a crash.

  ordering  The init scripts decide when teei_daemon and the keymaster HAL run
            relative to /mnt/vendor/persist (vRPMB backing store) and /data.
            Bootstrap order is:
                on fs        mount_all --early (init.mt8786.rc, imported from
                             init.rc:10) mounts persist, then this daemon starts
                on post-fs   ...
                on late-fs   system init.rc does class_start early_hal, i.e. the
                             Beanpod keymaster HAL, then mount_all --late mounts
                             /data (fileencryption, keydirectory=/metadata)
                post-fs-data load_persist_props_action creates /data/vendor/thh
            So the vRPMB directory must exist by 'on fs', and /data/vendor/thh
            must only be created at post-fs-data or later.

Exit status is 0 unless --strict is given, so this can annotate a CI run while
the stock 36.417 TA payload is still being recovered, and hard-fail once it is.
"""

import argparse
import glob
import os
import re
import sys

TRIGGER_RE = re.compile(r"^(on\s+\S.*)$")
SERVICE_RE = re.compile(r"^service\s+(\S+)\s")
UUID_RE = re.compile(r"^\s*(-[rt])\s+([0-9a-f]{32})\s*\\?\s*$")


class Rc:
    def __init__(self, path):
        self.path = path
        self.blocks = []  # list of (trigger line, [command lines])
        cur = None
        with open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.rstrip("\n")
                m = TRIGGER_RE.match(line)
                if m:
                    cur = (m.group(1), [])
                    self.blocks.append(cur)
                    continue
                if SERVICE_RE.match(line):
                    cur = None
                if cur is not None and line.strip():
                    cur[1].append(line.strip())

    def triggers(self):
        return [b[0] for b in self.blocks]

    def find(self, pattern):
        """Yield (trigger, command) for every command matching pattern."""
        rx = re.compile(pattern)
        for trig, cmds in self.blocks:
            for cmd in cmds:
                if rx.search(cmd):
                    yield trig, cmd


def rel(project):
    def p(*parts):
        return os.path.join(project, *parts)

    return p


def audit_ta_set(project, out):
    rc_path = rel(project)("proprietary/vendor/etc/init/microtrust.rc")
    ta_dir = rel(project)("proprietary/vendor/thh/ta")
    referenced = []
    with open(rc_path, encoding="utf-8") as fh:
        for line in fh:
            m = UUID_RE.match(line.rstrip("\n"))
            if m:
                referenced.append((m.group(1), m.group(2)))

    paths = glob.glob(os.path.join(ta_dir, "*.ta"))
    present = {os.path.basename(p)[:-3] for p in paths}
    empty = [p for p in paths if os.path.getsize(p) == 0]
    matched = [u for _, u in referenced if u in present]
    unmatched = [(f, u) for f, u in referenced if u not in present]
    orphans = sorted(present - {u for _, u in referenced})

    ok = bool(present) and not empty
    out.append(
        "  ta-set    %d .ta payload(s), %d UUID(s) on the teei_daemon command line, "
        "%d matched  [%s]" % (len(present), len(referenced), len(matched), "ok" if ok else "FAIL")
    )
    if not present:
        out.append("      %s is empty: TEEI cannot load a single TA" % ta_dir_rel(project))
    for path in empty:
        out.append("      zero-length payload: %s" % os.path.basename(path))
    if unmatched:
        out.append("      %d command-line UUID(s) without a payload file (driver/filter-only):" % len(unmatched))
        for flag, uuid in unmatched:
            out.append("        %s %s" % (flag, uuid))
    for uuid in orphans:
        out.append("      payload not named on the command line: %s.ta" % uuid)
    if not referenced:
        out.append("      no -r/-t UUIDs found: teei_daemon command line not understood")
    return ok


def ta_dir_rel(project):
    return "vendor/thh/ta"


def audit_ordering(project, out):
    micro = Rc(rel(project)("proprietary/vendor/etc/init/microtrust.rc"))
    km = None
    for name in glob.glob(rel(project)("proprietary/vendor/etc/init/*keymaster*beanpod*.rc")):
        km = Rc(name)
    results = []

    start = list(micro.find(r"^start\s+teei_daemon\b"))
    start_trig = start[0][0] if start else None
    results.append(
        ("teei_daemon started at %r" % start_trig if start_trig else "teei_daemon is never started",
         start_trig == "on fs")
    )

    rpmb = [t for t, c in micro.find(r"^mkdir\s+/mnt/vendor/persist/rpmb\b")]
    same_block_before = False
    for trig, cmds in micro.blocks:
        if trig != start_trig:
            continue
        try:
            mk = next(i for i, c in enumerate(cmds) if c.startswith("mkdir /mnt/vendor/persist/rpmb"))
        except StopIteration:
            continue
        st = next((i for i, c in enumerate(cmds) if c.startswith("start teei_daemon")), None)
        same_block_before = st is not None and mk < st
    results.append(
        ("/mnt/vendor/persist/rpmb created at %s%s"
         % (rpmb[0] if rpmb else "nowhere",
            "" if not rpmb else (" before start" if same_block_before else " (not before start)")),
         same_block_before)
    )

    thh = [t for t, c in micro.find(r"^mkdir\s+/data/vendor/thh\b")]
    thh_ok = bool(thh) and all(t not in ("on fs", "on early-init", "on init") for t in thh)
    results.append(
        ("/data/vendor/thh created at %s (must be post-fs-data or later)" % (", ".join(sorted(set(thh))) or "nowhere"),
         thh_ok)
    )

    km_class = None
    if km is not None:
        with open(km.path, encoding="utf-8") as fh:
            m = re.search(r"^\s*class\s+(\S+)", fh.read(), re.M)
            km_class = m.group(1) if m else None
    results.append(
        ("keymaster HAL class %r (early_hal starts at on late-fs, after teei_daemon)" % km_class,
         km_class == "early_hal")
    )

    for text, ok in results:
        out.append("  ordering  %s  [%s]" % (text, "ok" if ok else "check"))
    return all(ok for _, ok in results)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", nargs="?", default=".", help="vendor/lenovo/poplar checkout (default: .)")
    ap.add_argument("--strict", action="store_true", help="exit non-zero when a check fails")
    args = ap.parse_args()

    out = ["TEEI audit: %s" % os.path.abspath(args.project)]
    ta_ok = audit_ta_set(args.project, out)
    order_ok = audit_ordering(args.project, out)

    print("\n".join(out))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for line in out[1:]:
            s = line.strip()
            if s.endswith("FAIL]") or s.endswith("check]") or s.startswith("zero-length"):
                print("::warning::" + s)

    if args.strict and not (ta_ok and order_ok):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
