#!/usr/bin/env bash
# preflight.sh — firmware/apk-mod-pipeline tasks 4.1 + 4.2 (cloud/server-replica R0). STRICTLY READ-ONLY.
# Part 1 (offline, 4.2): unpack backups/partitions/mmcblk0p7 (boot) and mmcblk0p8 (recovery) ramdisks into
#   scratch and extract default.prop + init*.rc facts (adbd service, adb tcp port, ro.secure/debuggable, boot hooks).
# Part 2 (device, 4.1): a fixed allowlist of read-only adb shell commands. Nothing is pushed, written, set,
#   remounted or restarted. No adb root/remount/tcpip/usb, no logcat -c, no setprop/settings put, no pm writes.
# Usage: preflight.sh [--offline-only]
# Exit: 0 ok | 1 failed (offline unpack error, or ADB lost mid-run) | 2 device part not-run (unreachable/offline)
set -uo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
SERIAL="${SERIAL:-192.168.50.64:9876}"
PKG=com.cmcm.xiaobao.speaker.taiwan
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT="$REPO/work/device/preflight-$TS"; SEC="$REPO/work/recon/secret/device/preflight-$TS"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-preflight/$TS"
mkdir -p "$OUT"; mkdir -p -m 700 "$REPO/work/recon/secret/device" "$SEC"; mkdir -p -m 700 "$SCR"
OFFLINE_ONLY=0; [ "${1:-}" = "--offline-only" ] && OFFLINE_ONLY=1
echo "$OUT"

# ---------------- Part 1: offline boot/recovery ramdisk (4.2) ----------------
python3 - "$REPO/backups/partitions" "$SCR" "$OUT/offline-boot.json" <<'PY' || { echo "offline unpack failed" >&2; exit 1; }
import gzip, json, os, re, struct, sys
src, scr, outp = sys.argv[1:4]
res = {}
for part, name in (("mmcblk0p7", "boot"), ("mmcblk0p8", "recovery")):
    b = open(os.path.join(src, part), "rb").read()
    r = {"partition": part, "magic": b[:8].decode("latin1")}
    if b[:8] != b"ANDROID!":
        res[name] = r; continue
    ks, ka, rs, ra, ss, sa, ta, ps = struct.unpack_from("<8I", b, 8)
    r.update(kernel_size=ks, ramdisk_size=rs, second_size=ss, page_size=ps,
             cmdline=b[64:64 + 512].split(b"\0")[0].decode("latin1"))
    off = ps + ((ks + ps - 1) // ps) * ps
    rd = b[off:off + rs]
    try:
        cp = gzip.decompress(rd)
    except Exception as e:
        r["ramdisk_error"] = type(e).__name__; res[name] = r; continue
    d = os.path.join(scr, name); os.makedirs(d, exist_ok=True)
    i, files = 0, {}
    while i + 110 <= len(cp) and cp[i:i + 6] in (b"070701", b"070702"):
        f = [int(cp[i + 6 + 8 * k:i + 14 + 8 * k], 16) for k in range(13)]
        mode, fsz, nsz = f[1], f[6], f[11]
        n = cp[i + 110:i + 110 + nsz - 1].decode("latin1")
        j = (i + 110 + nsz + 3) & ~3
        data = cp[j:j + fsz]; i = (j + fsz + 3) & ~3
        if n == "TRAILER!!!":
            break
        files[n] = {"mode": oct(mode), "size": fsz}
        if (mode & 0o170000) == 0o100000 and (n.endswith(".rc") or n.endswith(".prop") or n.startswith("fstab") or n.endswith(".sh")):
            p = os.path.join(d, n.replace("/", "_")); open(p, "wb").write(data)
    r["files"] = sorted(files)
    rc = {}
    for fn in os.listdir(d):
        rc[fn] = open(os.path.join(d, fn), encoding="latin1").read()
    dp = rc.get("default.prop", "")
    r["default_prop"] = {k: v for k, v in re.findall(r"^([\w.]+)=(.*)$", dp, re.M)}
    adbd, hooks, tcp = [], [], []
    for fn, t in sorted(rc.items()):
        if not fn.endswith(".rc"):
            continue
        lines = t.splitlines()
        for n_, l in enumerate(lines, 1):
            s = l.strip()
            if re.search(r"\badbd\b|adb\.tcp|sys\.usb\.config|persist\.sys\.usb", s) and not s.startswith("#"):
                adbd.append("%s:%d: %s" % (fn, n_, s))
            if re.search(r"install-recovery|flash_recovery|preinstall|/system/bin/\S+\.sh|service \S+ /system/(x)?bin/sh", s):
                hooks.append("%s:%d: %s" % (fn, n_, s))
    r["adbd_lines"], r["boot_hook_lines"] = adbd, hooks
    res[name] = r
json.dump(res, open(outp, "w"), indent=1, ensure_ascii=False)
for k, v in res.items():
    print(k, v.get("magic"), "files=%d" % len(v.get("files", [])), "adbd_lines=%d" % len(v.get("adbd_lines", [])),
          "hooks=%d" % len(v.get("boot_hook_lines", [])))
PY
[ "$OFFLINE_ONLY" = 1 ] && exit 0

# ---------------- Part 2: read-only device allowlist (4.1) ----------------
# Every device command goes through ro(); the allowlist below is the complete set. Raw output -> $SEC (0600),
# tracked $OUT gets only the command log (cmd + exit code + byte count), never the output itself.
LOG="$OUT/device-commands.tsv"; printf 'n\texit\tbytes\tcmd\n' >"$LOG"
n=0
ro() {  # ro <label> <shell command> [host timeout s, default 30]
  n=$((n + 1)); local f="$SEC/$(printf '%02d' $n)-$1.txt"
  timeout "${3:-30}" "$ADB" -s "$SERIAL" shell "$2" 2>&1 | tr -d '\r' >"$f"; local rc=${PIPESTATUS[0]}
  chmod 600 "$f"; printf '%d\t%d\t%d\t%s\n' "$n" "$rc" "$(wc -c <"$f")" "$2" >>"$LOG"
}
st=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r')
printf '0\t-\t-\tadb get-state -> %s\n' "$st" >>"$LOG"
if [ "$st" != device ]; then
  echo "RECON_DEVICE_UNREACHABLE: adb state '$st'" >&2
  printf '{"device_part":"not-run","adb_state":"%s"}\n' "$st" >"$OUT/device-outcome.json"; exit 2
fi
ro props   'for p in ro.build.type ro.debuggable ro.secure ro.adb.secure ro.build.fingerprint sys.usb.config persist.sys.usb.config sys.usb.state service.adb.tcp.port persist.adb.tcp.port service.adb.root ro.boot.veritymode ro.boot.verifiedbootstate net.dns1 net.dns2 dhcp.wlan0.dns1 dhcp.wlan0.dns2 dhcp.wlan0.gateway init.svc.adbd ro.product.model ro.build.version.sdk; do echo "$p=$(getprop $p)"; done'
ro id      'id'
ro su      'ls -l /system/xbin/su /system/bin/su /sbin/su /system/xbin/daemonsu 2>&1'
# user-approved (R0-live): su with exactly `id` and `getprop`, nothing else. Host-side timeout 10 s: a prompt,
# hang or interactive grant shows up as exit 124 (= su not-available). Android 5.1 adb shell does not
# propagate the remote exit code, so the verdict is read from the output (uid=0 or not).
ro su_id      'su -c id' 10
ro su_getprop 'su -c getprop' 10
ro apkpath "pm path $PKG"
# device toolbox has no sed/wc/head: parse with shell parameter expansion, count on the host
ro apksum  "p=\$(pm path $PKG); f=\${p#package:}; ls -l \$f; sha256sum \$f 2>&1; md5sum \$f 2>&1; md5 \$f 2>&1" 120
ro pkg     "dumpsys package $PKG"
ro runas   "run-as $PKG id 2>&1"
ro initrc  'ls -l /init*.rc /default.prop 2>&1; grep -n -E "adbd|adb\.tcp|usb\.config" /init*.rc 2>&1'
ro cacerts 'ls /system/etc/security/cacerts; ls -ld /data/misc/user/0/cacerts-added 2>&1; ls /data/misc/user/0/cacerts-added 2>&1'
ro hosts   'cat /system/etc/hosts'
ro df      'df /system /data /cache 2>&1'
ro mounts  'cat /proc/mounts'
ro procs   'ps'
ro net     'ip -4 addr show wlan0 2>&1; ip route 2>&1'
ro uptime  'cat /proc/uptime; uptime 2>&1'
ro usb     'ls /sys/class/android_usb 2>&1; cat /sys/class/android_usb/android0/state 2>&1; cat /sys/class/android_usb/android0/functions 2>&1; cat /sys/class/android_usb/android0/enable 2>&1; ls /sys/class/udc 2>&1; ls -d /sys/devices/*otg* /sys/devices/*/*otg* /sys/bus/platform/drivers/*otg* 2>&1; for f in /sys/bus/platform/drivers/usb20_otg/*/force_usb_mode /sys/bus/platform/drivers/usb20_otg/*/op_state /sys/bus/platform/drivers/usb20_otg/*/vbus_status; do echo "$f=$(cat $f 2>&1)"; done'
ro listen  'cat /proc/net/tcp /proc/net/tcp6 /proc/net/udp 2>&1'
ro display 'dumpsys display 2>&1 | grep -E "mDisplayInfos|DisplayDeviceInfo|mState"; ls /dev/graphics 2>&1'
ro settings_pkg 'pm list packages 2>&1 | grep -i -E "settings|launcher"'
st2=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r')
printf '%d\t-\t-\tadb get-state (end) -> %s\n' $((n + 1)) "$st2" >>"$LOG"
[ "$st2" = device ] || { echo '{"device_part":"failed","reason":"adb lost mid-run"}' >"$OUT/device-outcome.json"; exit 1; }
echo '{"device_part":"ok"}' >"$OUT/device-outcome.json"
exit 0
