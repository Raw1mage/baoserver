#!/usr/bin/env bash
# userdata-extract.sh — task 1.4 of plan cloud/dependency-recon.
# Offline extraction of app shared_prefs/databases from the userdata image with debugfs
# (userspace, read-only open: no sudo, no loop mount, image never modified).
# Raw files land ONLY in work/recon/secret/userdata/ (0700). Stdout and the keys index
# carry key NAMES only, never values.
# Exit: 0 ok | 1 failed (debugfs error) | 2 not-run (RECON_PRISTINE_MISMATCH / RECON_USERDATA_ENCRYPTED)
#       3 empty (app data directory absent)
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
BK="$REPO/backups"
IMG="$BK/partitions/mmcblk0p11"
SECRET="$REPO/work/recon/secret"
DST="$SECRET/userdata"
DEBUGFS="${DEBUGFS:-/usr/sbin/debugfs}"
PKGS=(com.cmcm.xiaobao.speaker.taiwan com.lanbao.rk3229.service com.lanbao.update com.lanbao.bcdiag)
SUBDIRS=(shared_prefs databases files)

umask 077
mkdir -p -m 700 "$SECRET" "$DST"
chmod 700 "$SECRET" "$DST"

if ! (cd "$BK" && grep -E 'partitions/mmcblk0p11$' sha256sums.txt | sha256sum -c --quiet); then
  echo "RECON_PRISTINE_MISMATCH" >&2; exit 2
fi
# DD-5: plain ext4 superblock + readable /data root, else treat as encrypted
if ! file -b "$IMG" | grep -q 'ext4 filesystem'; then
  echo "RECON_USERDATA_ENCRYPTED (no ext4 superblock)" >&2; exit 2
fi
if ! "$DEBUGFS" -R 'ls /data' "$IMG" 2>/dev/null | grep -q 'com\.'; then
  echo "RECON_USERDATA_ENCRYPTED (/data not readable as plain ext4)" >&2; exit 2
fi
# note: image "needs journal recovery"; debugfs reads the checkpointed state without replaying
# the journal (replay would write the image). Files changed only in the journal may be stale.

found=0
for p in "${PKGS[@]}"; do
  for s in "${SUBDIRS[@]}"; do
    if "$DEBUGFS" -R "stat /data/$p/$s" "$IMG" >/dev/null 2>&1 && \
       "$DEBUGFS" -R "stat /data/$p/$s" "$IMG" 2>&1 | grep -q 'Type: directory'; then
      mkdir -p "$DST/$p"
      "$DEBUGFS" -R "rdump /data/$p/$s $DST/$p" "$IMG" >/dev/null 2>"$DST/$p/.rdump-$s.err" || { echo "debugfs rdump failed: $p/$s" >&2; exit 1; }
      found=1
    fi
  done
done
[ "$found" = 1 ] || { echo "app data directories absent" >&2; exit 3; }
chmod -R go-rwx "$DST"

# keys-only index (names of prefs keys, db tables) -> secret dir; stdout gets counts only
python3 - "$DST" <<'PY'
import os, sys, json, sqlite3, xml.etree.ElementTree as ET
root = sys.argv[1]; idx = {}; vals = set()
for dp, _, fs in os.walk(root):
    for f in fs:
        p = os.path.join(dp, f); rel = os.path.relpath(p, root)
        if f.endswith(".xml") and "/shared_prefs/" in "/" + rel:
            try:
                r = ET.parse(p).getroot()
                idx[rel] = {"type": "prefs", "keys": sorted({e.get("name") for e in r if e.get("name")})}
                for e in r:
                    for v in (e.get("value"), e.text):
                        if v and len(v.strip()) >= 8 and v.strip().lower() not in ("true", "false"):
                            vals.add(v.strip())
            except ET.ParseError:
                idx[rel] = {"type": "prefs", "error": "parse"}
        elif "/databases/" in "/" + rel and not f.endswith("-journal"):
            try:
                c = sqlite3.connect(f"file:{p}?mode=ro&immutable=1", uri=True)
                t = {}
                for (n,) in c.execute("select name from sqlite_master where type='table'"):
                    t[n] = {"columns": [r[1] for r in c.execute(f'pragma table_info("{n}")')],
                            "rows": c.execute(f'select count(*) from "{n}"').fetchone()[0]}
                idx[rel] = {"type": "sqlite", "tables": t}
            except Exception as ex:
                idx[rel] = {"type": "db", "error": type(ex).__name__}
        else:
            idx[rel] = {"type": "file", "size": os.path.getsize(p)}
out = os.path.join(os.path.dirname(root), "userdata-keys.json")
json.dump(idx, open(out, "w"), indent=1); os.chmod(out, 0o600)
# leak-guard value list (RECON_SECRET_LEAK_GUARD): grep -F -f against tracked outputs
lv = os.path.join(os.path.dirname(root), "leak-values.txt")
public = {"com.cmcm.xiaobao.speaker.taiwan", "com.lanbao.rk3229.service", "com.lanbao.update", "com.lanbao.bcdiag"}
open(lv, "w").write("\n".join(sorted(v for v in vals if "\n" not in v and v not in public)) + "\n"); os.chmod(lv, 0o600)
print(json.dumps({"files": len(idx), "prefs": sum(v["type"] == "prefs" for v in idx.values()),
                  "sqlite": sum(v["type"] == "sqlite" for v in idx.values())}))
PY
