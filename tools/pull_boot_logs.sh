#!/bin/bash
# Pull previous-boot evidence from a device sitting in LineageOS recovery (ADB).
# Read-only. Used when normal boot never brings up adbd.
set -u
ADB=${ADB:-/home/bangersoul/platform-tools/adb}
OUT=${1:-/tmp/poplar-verify/hang-report.txt}
: >"$OUT"

say() { echo "$@" | tee -a "$OUT"; }
q() { "$ADB" shell "$@" 2>&1 | tr -d '\r'; }

say "=== poplar hang report $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="
say "device: $("$ADB" devices | sed -n 2p)"

say ""
say "--- recovery props ---"
for p in ro.build.date.utc ro.lineage.version ro.boot.verifiedbootstate ro.boot.slot_suffix; do
    say "$p = $(q getprop $p)"
done

say ""
say "--- pstore / last kernel log ---"
q "ls -l /sys/fs/pstore/" | tee -a "$OUT"
for f in $(q "ls /sys/fs/pstore/" | grep -E 'console-ramoops|dmesg-ramoops|panic'); do
    say ""
    say "--- /sys/fs/pstore/$f (tail) ---"
    q "cat /sys/fs/pstore/$f" | tail -120 | tee -a "$OUT"
done

say ""
say "--- /proc/last_kmsg (tail) ---"
q "cat /proc/last_kmsg" 2>/dev/null | tail -80 | tee -a "$OUT"

say ""
say "--- bootprof (last boot stages) ---"
q "cat /proc/bootprof" 2>/dev/null | tail -60 | tee -a "$OUT"

say ""
say "--- teei / keymaster markers in last log ---"
q "cat /sys/fs/pstore/console-ramoops-0 2>/dev/null" \
    | grep -Ei "teei|isee|beanpod|keymaster|boot_decryto|vold|late-fs|wait_for_prop" \
    | tail -60 | tee -a "$OUT"

say ""
say "=== report written to $OUT ==="
