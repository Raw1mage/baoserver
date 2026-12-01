#!/usr/bin/env bash
# static-endpoints.sh — A1 static pass (tasks 1.1, 1.2, 1.3, 1.5) of plan cloud/dependency-recon.
# Offline only: reads backups/, never touches the device.
# Exit: 0 ok | 1 failed (decompile/scan error) | 2 not-run (RECON_PRISTINE_MISMATCH)
# Output: work/recon/static-endpoints.json (scrubbed: URL query strings dropped, SDK param VALUES
#         only in work/recon/secret/sdk-params.json).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
BK="$REPO/backups"
OUT="$REPO/work/recon"
SECRET="$OUT/secret"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-recon"
JADX="${JADX:-$HOME/.local/opt/jadx/bin/jadx}"
DEBUGFS="${DEBUGFS:-/usr/sbin/debugfs}"
SYSIMG="$BK/partitions/mmcblk0p14"
APK="$BK/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"

mkdir -p -m 700 "$SCR" "$SECRET"
chmod 700 "$SECRET"
mkdir -p "$OUT"

# --- pristine check ---------------------------------------------------------
if ! (cd "$BK" && grep -E '(xiaobaoTWSpeaker/|partitions/mmcblk0p14$)' sha256sums.txt | sha256sum -c --quiet); then
  echo "RECON_PRISTINE_MISMATCH" >&2; exit 2
fi

# --- 1.5 extract vendor helper APKs from the system image (read-only debugfs dump) ----
VEND="$SCR/vendor"; mkdir -p "$VEND"
declare -A VAPK=(
  [com.lanbao.rk3229.service]=/app/lanbaoRk3229Service/lanbaoRk3229Service.apk
  [com.lanbao.rk3229.service.lib]=/app/lanbaoRk3229Service/lib/arm/libxiaobaoRk3229.so
  [com.lanbao.update]=/priv-app/Update/Update.apk
  [com.lanbao.bcdiag]=/app/BcDiag/BcDiag.apk
)
for k in "${!VAPK[@]}"; do
  ext="${VAPK[$k]##*.}"
  "$DEBUGFS" -R "dump ${VAPK[$k]} $VEND/$k.$ext" "$SYSIMG" 2>/dev/null || { echo "debugfs dump failed: $k" >&2; exit 1; }
  [ -s "$VEND/$k.$ext" ] || { echo "empty dump: $k" >&2; exit 1; }
done

# --- 1.1 / 1.5 jadx decompile (cached) ----------------------------------------
decompile() { # name apk
  local d="$SCR/jadx/$1"
  if [ ! -f "$d/.done" ]; then
    rm -rf "$d"
    "$JADX" -q -j 16 --show-bad-code -d "$d" "$2" >"$SCR/jadx-$1.log" 2>&1 || true   # jadx exits !=0 on partial errors
    [ -d "$d/sources" ] || { echo "jadx produced no sources for $1" >&2; exit 1; }
    touch "$d/.done"
  fi
}
decompile stock "$APK"
for k in com.lanbao.rk3229.service com.lanbao.update com.lanbao.bcdiag; do decompile "$k" "$VEND/$k.apk"; done

# --- 1.2 strings of native libs -----------------------------------------------
STR="$SCR/strings"; mkdir -p "$STR"
for so in "$BK"/apks/xiaobaoTWSpeaker/lib/arm/*.so "$VEND"/com.lanbao.rk3229.service.lib.so; do
  b="$(basename "$so")"
  strings -a -n 5 "$so" >"$STR/$b.txt"
  { readelf -d "$so" 2>/dev/null | sed -n 's/.*NEEDED.*\[\(.*\)\]/\1/p' | tr '\n' ' '; } >"$STR/$b.needed"
  { readelf -Ws --dyn-syms "$so" 2>/dev/null | awk '$7=="UND"{print $8}' | sed 's/@.*//' | grep -E '^(SSL_|X509_|connect$|getaddrinfo$|gethostbyname|socket$|curl_)' | sort -u | tr '\n' ' '; } >"$STR/$b.syms" || true
done

# --- aggregate (python) -------------------------------------------------------
REPO="$REPO" SCR="$SCR" OUT="$OUT" SECRET="$SECRET" APK="$APK" VEND="$VEND" \
  python3 "$REPO/scripts/recon/static_endpoints_agg.py"
