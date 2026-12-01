#!/usr/bin/env python3
"""Leak guard for cloud/server-replica non-secret outputs.

Checks:
  1. Literal fixed-string match against work/recon/secret/leak-values*.txt (43 secret values).
  2. Query-parameter leak regex for sensitive keys:
     access_token | open_id | device_id | miot_key | sign | lat | lng
     (ignores explicit redaction placeholders such as <SCRUBBED> or <S3>).
Usage: leak_guard.py [path ...]   (defaults to server/ scripts/replica/ work/replica/ work/device/ plans/cloud_server-replica/)
Exit: 0 clean | 1 leak found
"""
import os, re, sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SECRET_DIR = os.path.join(REPO, "work", "recon", "secret")
DEFAULT_TARGETS = [
    "server",
    "baoserver",
    "deploy",
    "scripts/replica",
    "scripts/device",
    "work/replica",
    "work/baoserver",
    "work/device",
    "plans/cloud_server-replica",
    "plans/baoserver",
]
QUERY_KEY_RX = re.compile(r"[?&](access_token|open_id|device_id|miot_key|sign|lat|lng)=([^&\s\"'`]+)")
PLACEHOLDER_RX = re.compile(r"^<[^<>]+>$")


def load_secrets():
    vals = set()
    for fn in ("leak-values.txt", "leak-values-static.txt"):
        p = os.path.join(SECRET_DIR, fn)
        if os.path.exists(p):
            with open(p, encoding="utf-8", errors="replace") as f:
                vals |= {ln.strip() for ln in f if len(ln.strip()) >= 6}
    return sorted(vals, key=len, reverse=True)


def iter_files(targets):
    for t in targets:
        p = t if os.path.isabs(t) else os.path.join(REPO, t)
        if os.path.isfile(p):
            yield p
        elif os.path.isdir(p):
            for dp, dnames, fnames in os.walk(p):
                dnames[:] = sorted(d for d in dnames if d != "__pycache__")
                for fn in sorted(fnames):
                    yield os.path.join(dp, fn)


def main():
    targets = sys.argv[1:] or DEFAULT_TARGETS
    secrets = load_secrets()
    hits = []
    scanned = 0
    for p in iter_files(targets):
        if p.endswith(".pyc"):
            continue
        scanned += 1
        try:
            raw = open(p, "rb").read()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        txt = raw.decode("utf-8", "replace")
        rel = os.path.relpath(p, REPO)
        for v in secrets:
            if v in txt:
                hits.append(f"{rel}: literal secret len={len(v)}")
        for lineno, ln in enumerate(txt.splitlines(), 1):
            for m in QUERY_KEY_RX.finditer(ln):
                key, val = m.group(1), m.group(2)
                if not PLACEHOLDER_RX.match(val):
                    hits.append(f"{rel}:{lineno}: query key '{key}=' len={len(val)}")
    if hits:
        for h in hits[:50]:
            print("LEAK:", h, file=sys.stderr)
        print(f"FAIL: {len(hits)} leak hit(s) across {scanned} files", file=sys.stderr)
        return 1
    print(f"OK: 0 hits ({len(secrets)} secrets + query-key regex) across {scanned} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
