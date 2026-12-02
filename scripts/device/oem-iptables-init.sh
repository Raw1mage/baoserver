#!/system/bin/sh
# oem-iptables-init.sh — Executed by Android netd at startup after chain init.
# Blocks IPv6 Router Advertisements (ICMPv6 134) and Router Solicitations
# (ICMPv6 133) on wlan0 with dual-layer self-healing (90s same-boot watchdog
# + cross-boot dead-man's switch). Preserves lo ::1 and IPv4 connectivity.

STATE_DIR=/data/local/baobao-failover
DISABLED="$STATE_DIR/ipv6-drop.disabled"
ARMED="$STATE_DIR/ipv6-drop.armed"
LOG="$STATE_DIR/oem-iptables.log"

IP6TABLES=/system/bin/ip6tables
IP=/system/bin/ip
PING=/system/bin/ping
SVC=/system/bin/svc
SYNC=/system/bin/sync
GETPROP=/system/bin/getprop
RM=/system/bin/rm
SLEEP=/system/bin/sleep
DATE=/system/bin/date

now_ts() {
  "$DATE" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo "unknown"
}

# Fail-open pre-check: /data state dir must exist and be writable.
if [ ! -d "$STATE_DIR" ] || [ ! -w "$STATE_DIR" ]; then
  exit 0
fi

# Disabled lock: explicit bypass (manual or prior failsafe trigger).
if [ -f "$DISABLED" ]; then
  echo "$(now_ts) disabled_lock_present skip" >> "$LOG"
  exit 0
fi

# Layer 2: Cross-boot dead-man's switch.
# If ARMED still exists from an earlier boot that never cleared watchdog,
# auto-disable cleanly so 1 power-cycle always restores stock networking.
if [ -f "$ARMED" ]; then
  echo "$(now_ts) prev_boot_armed_auto_disabled" > "$DISABLED"
  "$RM" -f "$ARMED"
  "$SYNC"
  echo "$(now_ts) prev_boot_armed_auto_disabled" >> "$LOG"
  exit 0
fi

# Arm before applying rules.
echo "$(now_ts) armed" > "$ARMED"
"$SYNC"

# Apply RA/RS drop rules idempotently on wlan0 (lo ::1 stays intact).
"$IP6TABLES" -C INPUT -i wlan0 -p icmpv6 --icmpv6-type 134 -j DROP 2>/dev/null || \
  "$IP6TABLES" -I INPUT 1 -i wlan0 -p icmpv6 --icmpv6-type 134 -j DROP
"$IP6TABLES" -C OUTPUT -o wlan0 -p icmpv6 --icmpv6-type 133 -j DROP 2>/dev/null || \
  "$IP6TABLES" -I OUTPUT 1 -o wlan0 -p icmpv6 --icmpv6-type 133 -j DROP

echo "$(now_ts) applied_armed" >> "$LOG"

# Layer 1: Same-boot 90s detached watchdog (double-forked with closed stdio
# so netd android_fork_execvp pipe returns immediately).
(
  (
    i=0
    while [ "$i" -lt 18 ]; do
      "$SLEEP" 5
      i=$((i + 1))

      HAS_V4=""
      case "$("$IP" -4 addr show dev wlan0 2>/dev/null)" in
        *"inet "*) HAS_V4=1 ;;
      esac

      GW=$(
        ("$IP" route show table wlan0 2>/dev/null; "$IP" route 2>/dev/null) | \
        while read -r a b c rest; do
          if [ "$a" = "default" ] && [ "$b" = "via" ] && [ -n "$c" ]; then
            echo "$c"
            break
          fi
        done
      )
      if [ -z "$GW" ]; then
        GW=$("$GETPROP" dhcp.wlan0.gateway 2>/dev/null)
      fi

      if [ -n "$HAS_V4" ] && [ -n "$GW" ]; then
        if "$PING" -c 1 -W 2 "$GW" >/dev/null 2>&1; then
          "$RM" -f "$ARMED"
          "$SYNC"
          echo "$(now_ts) watchdog_ok gw=$GW try=$i" >> "$LOG"
          exit 0
        fi
      fi
    done

    # All 90s failed: remove rules, lock disabled, disarm, and bounce Wi-Fi.
    "$IP6TABLES" -D INPUT -i wlan0 -p icmpv6 --icmpv6-type 134 -j DROP 2>/dev/null
    "$IP6TABLES" -D OUTPUT -o wlan0 -p icmpv6 --icmpv6-type 133 -j DROP 2>/dev/null
    echo "$(now_ts) watchdog_rollback_triggered gw=${GW:-none} has_v4=${HAS_V4:-0}" > "$DISABLED"
    "$RM" -f "$ARMED"
    "$SYNC"
    echo "$(now_ts) watchdog_rollback_triggered gw=${GW:-none} has_v4=${HAS_V4:-0}" >> "$LOG"
    "$SVC" wifi disable >/dev/null 2>&1
    "$SLEEP" 3
    "$SVC" wifi enable >/dev/null 2>&1
  ) </dev/null >/dev/null 2>&1 &
) </dev/null >/dev/null 2>&1

exit 0
