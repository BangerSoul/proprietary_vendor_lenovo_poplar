#!/bin/bash
# Post-flash verification for poplar (Lenovo TB311FU) on LineageOS 21.0.
# Read-only: queries the running device over ADB, changes nothing.
set -u
ADB=${ADB:-/home/bangersoul/platform-tools/adb}
OUT=${1:-/tmp/poplar-verify/live-report.txt}
: >"$OUT"

say() { echo "$@" | tee -a "$OUT"; }
q() { "$ADB" shell "$@" 2>&1 | tr -d '\r'; }

say "=== poplar live verification $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="
say "device: $("$ADB" devices | sed -n 2p)"

say ""
say "--- boot state ---"
say "sys.boot_completed     = $(q getprop sys.boot_completed)"
say "dev.bootcomplete       = $(q getprop dev.bootcomplete)"
say "vendor.all.modules.ready = $(q getprop vendor.all.modules.ready)"
say "ro.vendor.build.security_patch = $(q getprop ro.vendor.build.security_patch)"
say "ro.hardware            = $(q getprop ro.hardware)"
say "ro.crypto.type         = $(q getprop ro.crypto.type)"
say "init.svc.vold          = $(q getprop init.svc.vold)"

say ""
say "--- gatekeeper / keymaster / keystore ---"
for p in init.svc.vendor.keymaster-4-1-beanpod init.svc.vendor.gatekeeper-1-0-beanpod init.svc.keystore2; do
    say "$p = $(q getprop $p)"
done
say "service list (keymaster/gatekeeper):"
q "service list" | grep -Ei "keymaster|gatekeeper" | sed 's/^/   /' | tee -a "$OUT"

say ""
say "--- TEEI / beanpod ---"
q "dmesg" | grep -Ei "teei|isee|beanpod|microtrust" | tail -25 | sed 's/^/   /' | tee -a "$OUT"
say "teei_capi_ready = $(q cat /sys/kernel/teei/teei_capi_ready 2>/dev/null)"

say ""
say "--- graphics (Mali-G52 / HWC3 / gralloc) ---"
say "ro.hardware.egl       = $(q getprop ro.hardware.egl)"
say "ro.hardware.vulkan    = $(q getprop ro.hardware.vulkan)"
say "ro.vendor.composer_version = $(q getprop ro.vendor.composer_version)"
say "init.svc.vendor.graphics.composer@3.3-service = $(q getprop init.svc.vendor.graphics.composer@3.3-service)"
q "dumpsys SurfaceFlinger" 2>/dev/null | grep -Ei "GLES:|EGL|HWC|composer" | head -8 | sed 's/^/   /' | tee -a "$OUT"

say ""
say "--- display / render check ---"
say "mScreenOn = $(q dumpsys power | grep -m1 -i 'mWakefulness=')"

say ""
say "--- connectivity ---"
say "wlan0 state: $(q ip -o link show wlan0 2>/dev/null | head -1)"
say "wifi enabled = $(q settings get global wifi_on 2>/dev/null)"
say "ro.vendor.bt.platform = $(q getprop ro.vendor.bt.platform)"
say "init.svc.vendor.bluetooth = $(q getprop init.svc.vendor.bluetooth 2>/dev/null)"
q "dumpsys bluetooth_manager" 2>/dev/null | head -5 | sed 's/^/   /' | tee -a "$OUT"

say ""
say "--- audio ---"
say "init.svc.vendor.audio-hal = $(q getprop init.svc.vendor.audio-hal)"
q "dumpsys media.audio_flinger" 2>/dev/null | head -12 | sed 's/^/   /' | tee -a "$OUT"

say ""
say "--- loaded kernel modules ---"
say "count: $(q 'cat /proc/modules | wc -l')"
q "cat /proc/modules" | awk '{print $1}' | sort | head -40 | sed 's/^/   /' | tee -a "$OUT"

say ""
say "--- linker / dynsym regressions ---"
q "logcat -d -b all" 2>/dev/null | grep -Ei "cannot locate symbol|CANNOT LINK EXECUTABLE|unexpected note type|library .* not found" | tail -15 | sed 's/^/   /' | tee -a "$OUT"
say "(empty above = none)"

say ""
say "--- SELinux denials ---"
q "dmesg" | grep -i "avc: denied" | tail -25 | sed 's/^/   /' | tee -a "$OUT"
say "(empty above = none)"

say ""
say "--- crash / tombstone summary ---"
q "logcat -d -b crash" 2>/dev/null | tail -20 | sed 's/^/   /' | tee -a "$OUT"

say ""
say "=== report written to $OUT ==="
