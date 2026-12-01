#!/usr/bin/env bash
# extract-system.sh — task 1.2 of plan firmware/apk-mod-pipeline (DD-2).
# Userspace extraction of /system/{app,priv-app,framework,lib,etc} from the system image
# with debugfs rdump (read-only open; no sudo, no loop mount; image never modified).
# Output: $XDG_CACHE_HOME/scratch/baobao-system/<dir>/ + manifest.tsv (path, size, sha256)
# Exit: 0 ok | 1 failed (debugfs error / empty dir) | 2 not-run (RECON_PRISTINE_MISMATCH)
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
BK="$REPO/backups"
IMG="$BK/partitions/mmcblk0p14"
DST="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-system"
DEBUGFS="${DEBUGFS:-/usr/sbin/debugfs}"
DIRS=(app priv-app framework lib etc)

if ! (cd "$BK" && grep -E 'partitions/mmcblk0p14$' sha256sums.txt | sha256sum -c --quiet); then
  echo "RECON_PRISTINE_MISMATCH" >&2; exit 2
fi
mkdir -p -m 700 "$DST"

for d in "${DIRS[@]}"; do
  # system image root == /system on the device
  "$DEBUGFS" -R "stat /$d" "$IMG" 2>/dev/null | grep -q 'Type: directory' || { echo "missing /system/$d in image" >&2; exit 1; }
  rm -rf "${DST:?}/$d"
  # rdump also tries chown (fails harmlessly as non-root); real errors are anything else
  "$DEBUGFS" -R "rdump /$d $DST" "$IMG" 2>"$DST/.rdump-$d.err" >/dev/null || { echo "debugfs rdump failed: $d" >&2; exit 1; }
  if grep -v -e '^debugfs ' -e 'changing ownership' -e 'Operation not permitted while setting' "$DST/.rdump-$d.err" | grep -q .; then
    echo "debugfs reported errors for $d (see $DST/.rdump-$d.err)" >&2; exit 1
  fi
  [ -n "$(ls -A "$DST/$d")" ] || { echo "empty extraction: $d" >&2; exit 1; }
done

# regular-file count inside the image, recursive (debugfs `ls -p`: /inode/mode/uid/gid/name/size/)
img_count() { # dir
  local n=0 line mode name sub
  while IFS= read -r line; do
    mode=$(echo "$line" | cut -d/ -f3); name=$(echo "$line" | cut -d/ -f6)
    case "$name" in .|..|'') continue ;; esac
    case "$mode" in
      04*) sub=$(img_count "$1/$name"); n=$((n + sub)) ;;
      10*) n=$((n + 1)) ;;
    esac
  done < <("$DEBUGFS" -R "ls -p $1" "$IMG" 2>/dev/null)
  echo "$n"
}

# manifest + counts; compare with the image's own file count per dir
{
  printf 'dir\tfiles_extracted\tfiles_in_image\tbytes\n'
  for d in "${DIRS[@]}"; do
    n=$(find "$DST/$d" -type f | wc -l)
    m=$(img_count "/$d")
    b=$(du -sb "$DST/$d" | cut -f1)
    printf '%s\t%s\t%s\t%s\n' "$d" "$n" "$m" "$b"
  done
} >"$DST/counts.tsv"
(cd "$DST" && find "${DIRS[@]}" -type f -print0 | sort -z | xargs -0 sha256sum) >"$DST/manifest.sha256"
cat "$DST/counts.tsv"
