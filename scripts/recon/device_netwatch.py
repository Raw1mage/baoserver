#!/usr/bin/env python3
"""Worker for device-netwatch.sh (plan cloud/dependency-recon, A2 tasks 2.1/2.2).

Read-only device commands only (cat /proc/net/*, ps, ls -l /proc/<pid>/fd, dumpsys package,
logcat -d, bounded logcat stream). Outputs:
  work/recon/passive/netwatch-<UTC>[-<session>].json         scrubbed aggregate
  work/recon/passive/raw-<UTC>[-<session>]/snap-NNN.txt      raw socket tables + ps
  work/recon/passive/logcat-filtered-<UTC>[-<session>].txt   filtered + scrubbed
  work/recon/secret/passive-raw/logcat-<UTC>[-<session>].txt raw logcat (untracked)
"""
import datetime, ipaddress, json, os, re, socket, subprocess, sys, threading, time
from collections import defaultdict

REPO, SCR, SESSION = os.environ["REPO"], os.environ["SCR"], os.environ["SESSION"]
DURATION, INTERVAL = int(os.environ["DURATION"]), int(os.environ["INTERVAL"])
ADB = [os.environ["ADB"], "-s", os.environ["SERIAL"]]
PASSIVE = os.path.join(REPO, "work/recon/passive")
SECRET = os.path.join(REPO, "work/recon/secret")
STAMP = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
SUFFIX = STAMP + ("" if SESSION == "idle" else f"-{SESSION}")
TCP_STATES = {"01": "ESTABLISHED", "02": "SYN_SENT", "03": "SYN_RECV", "04": "FIN_WAIT1", "05": "FIN_WAIT2",
              "06": "TIME_WAIT", "07": "CLOSE", "08": "CLOSE_WAIT", "09": "LAST_ACK", "0A": "LISTEN", "0B": "CLOSING"}
SPEAKER = "com.cmcm.xiaobao.speaker.taiwan"
VENDOR = ("com.lanbao.",)


def adb(cmd, timeout=40):
    r = subprocess.run(ADB + ["shell", cmd], capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"adb rc={r.returncode}")
    return r.stdout.decode("utf-8", "replace").replace("\r", "")  # Windows adb emits \r\r\n


def reachable():
    try:
        r = subprocess.run(ADB + ["get-state"], capture_output=True, timeout=20)
        return r.returncode == 0 and b"device" in r.stdout
    except Exception:
        return False


def hex_ip(h):
    if len(h) == 8:
        return socket.inet_ntop(socket.AF_INET, bytes.fromhex(h)[::-1])
    b = b"".join(bytes.fromhex(h[i:i + 8])[::-1] for i in range(0, 32, 8))
    a = ipaddress.IPv6Address(b)
    return str(a.ipv4_mapped) if a.ipv4_mapped else str(a)


def scope(ip):
    a = ipaddress.ip_address(ip)
    if a.is_unspecified:
        return "unspecified"
    if a.is_loopback:
        return "loopback"
    if a.is_private or a.is_link_local:
        return "lan"
    if a.is_multicast:
        return "multicast"
    return "external"


def parse_net(text, proto):
    rows = []
    for ln in text.splitlines():
        f = ln.split()
        if len(f) < 10 or ":" not in f[1] or f[0] == "sl":
            continue
        lh, lp = f[1].split(":"); rh, rp = f[2].split(":")
        st = f[3].upper()
        state = TCP_STATES.get(st, st) if proto.startswith("tcp") else ("ESTABLISHED" if st == "01" else "UNCONN")
        rows.append({"proto": proto, "lip": hex_ip(lh), "lport": int(lp, 16), "rip": hex_ip(rh), "rport": int(rp, 16),
                     "state": state, "uid": int(f[7]), "inode": int(f[9])})
    return rows


def parse_ps(text):
    procs = {}
    for ln in text.splitlines()[1:]:
        f = ln.split()
        if len(f) >= 9 and f[1].isdigit():
            procs[int(f[1])] = {"user": f[0], "name": f[-1]}
    return procs


def user_to_uid(u):
    m = re.match(r"u(\d+)_a(\d+)$", u)
    if m:
        return int(m.group(1)) * 100000 + 10000 + int(m.group(2))
    return {"root": 0, "system": 1000, "radio": 1001, "bluetooth": 1002, "wifi": 1010, "dhcp": 1014,
            "media": 1013, "shell": 2000, "nobody": 9999, "drm": 1019, "keystore": 1017}.get(u)


def uid_packages():
    pk, cur = defaultdict(list), None
    for ln in adb("dumpsys package packages", 90).splitlines():
        m = re.match(r"\s*Package \[([^\]]+)\]", ln)
        if m:
            cur = m.group(1); continue
        m = re.match(r"\s*userId=(\d+)", ln)
        if m and cur:
            pk[int(m.group(1))].append(cur); cur = None
    return {k: sorted(set(v)) for k, v in pk.items()}


def fd_inodes(pids):
    """socket inode -> pid via /proc/<pid>/fd (usually unreadable as shell; best effort)."""
    out = {}
    if not pids:
        return out
    cmd = "; ".join(f"echo PID {p}; ls -l /proc/{p}/fd 2>/dev/null" for p in pids)
    pid = None
    for ln in adb(cmd, 60).splitlines():
        if ln.startswith("PID "):
            pid = int(ln.split()[1]); continue
        m = re.search(r"socket:\[(\d+)\]", ln)
        if m and pid:
            out[int(m.group(1))] = pid
    return out


def owner(row, procs, inode_pid, uidpk):
    """Return (process, method). method: inode | uid-single-process | uid-multi | uid-package | unknown."""
    if row["inode"] and row["inode"] in inode_pid:
        p = inode_pid[row["inode"]]
        return procs.get(p, {}).get("name", f"pid{p}"), "inode"
    if row["inode"] == 0:  # orphaned by its process (LAST_ACK/FIN/TIME_WAIT): kernel reports uid 0, owner lost
        return "unknown", "unknown"
    names = sorted({v["name"] for v in procs.values() if user_to_uid(v["user"]) == row["uid"]})
    if len(names) == 1:
        return names[0], "uid-single-process"
    if names:
        return "|".join(names), "uid-multi"
    if row["uid"] in uidpk:
        return "|".join(uidpk[row["uid"]]), "uid-package"
    return "unknown", "unknown"


def load_static():
    """static-endpoints.json -> {ip: [(component, host_or_ip, ref)]} via one forward lookup per host."""
    p = os.path.join(REPO, "work/recon/static-endpoints.json")
    d = json.load(open(p))
    ipmap, cache_p = defaultdict(list), os.path.join(PASSIVE, "dns-cache.json")
    cache = json.load(open(cache_p)) if os.path.exists(cache_p) else {}
    skip = {"other", "openssl", "media-player", "tencent-av"}  # tencent-av hosts are CA/X.509 strings
    for comp, v in d["components"].items():
        for e in v["endpoints"]:
            if e["kind"] == "ip":
                ipmap[e["value"]].append((comp, e["value"], e["refs"][0] if e["refs"] else ""))
            elif e["kind"] == "host" and comp not in skip and "<" not in e["value"] and not e["value"].endswith(".so"):
                h = e["value"]
                if h not in cache:
                    try:
                        cache[h] = sorted({ai[4][0] for ai in socket.getaddrinfo(h, None, socket.AF_INET)})
                    except OSError:
                        cache[h] = []
                for ip in cache[h]:
                    ipmap[ip].append((comp, h, e["refs"][0] if e["refs"] else ""))
    json.dump(cache, open(cache_p, "w"), indent=1, sort_keys=True)
    return ipmap, cache


def ptr(ip, memo={}):
    if ip not in memo:
        try:
            memo[ip] = socket.gethostbyaddr(ip)[0]
        except OSError:
            memo[ip] = None
    return memo[ip]


# ---------------- logcat (2.2) ----------------
LC_KEYS = re.compile(r"ainirobot|kratos|orion|txdevice|tencent|xiaowei|wxvoice|mipush|xmpush|xiaomi|miot|miio|baidu|bugly|"
                     r"https?://|\burl\b|host|socket|connect|dns|okhttp|ssl|tls|cert|passport|asr|tts|ovs|upgrade|ota", re.I)
GENERIC_SCRUB = [
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"), "<mac>"),
    (re.compile(r"(?i)\b((?:token|sign|signature|secret|key|sid|session|ticket|passwd|password|auth|cookie|regid|devid|deviceid|device_id|uuid|imei|sn)[\"']?\s*[=:]\s*[\"']?)[^\s,;&\"'}]+"), r"\1<redacted>"),
    (re.compile(r"[?&][^\s=&]+=[^\s&\"']+"), "?<query-redacted>"),
    (re.compile(r"\b[A-Za-z0-9+/_-]{24,}={0,2}"), "<opaque>"),
    (re.compile(r"\b\d{14,}\b"), "<long-number>"),
]


def secret_values():
    vals = set()
    for f in ("leak-values.txt", "leak-values-static.txt"):
        p = os.path.join(SECRET, f)
        if os.path.exists(p):
            vals |= {ln.strip() for ln in open(p, encoding="utf-8", errors="replace") if len(ln.strip()) >= 6}
    return sorted(vals, key=len, reverse=True)


def scrub(line, vals):
    for v in vals:
        if v in line:
            line = line.replace(v, "<secret>")
    for rx, rep in GENERIC_SCRUB:
        line = rx.sub(rep, line)
    return line


class LogcatStream(threading.Thread):
    """Bounded read-only `logcat -v threadtime` (no -c). Raw lines -> secret dir."""
    def __init__(self, raw_path):
        super().__init__(daemon=True)
        self.raw_path, self.proc, self.lines = raw_path, None, 0

    def run(self):
        with open(self.raw_path, "ab") as f:
            self.proc = subprocess.Popen(ADB + ["shell", "logcat -v threadtime"], stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL)
            for chunk in self.proc.stdout:
                f.write(chunk.replace(b"\r", b"")); self.lines += 1

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def filter_logcat(raw_path, out_path, speaker_pids, vals):
    kept = total = 0
    rx = re.compile(r"^\d\d-\d\d \d\d:\d\d:\d\d\.\d+\s+(\d+)\s+\d+\s+\w\s+(.*)$")
    seen = set()
    with open(raw_path, encoding="utf-8", errors="replace") as fi, open(out_path, "w") as fo:
        fo.write(f"# logcat filtered+scrubbed; plan cloud/dependency-recon task 2.2; session={SESSION}; stamp={STAMP}\n")
        fo.write("# filter: pid in speaker pids AND keyword, or any pid with keyword; secrets/ids/opaque tokens redacted\n")
        for ln in fi:
            ln = ln.rstrip("\r\n"); total += 1
            m = rx.match(ln)
            if not m:
                continue
            pid, rest = int(m.group(1)), m.group(2)
            if not LC_KEYS.search(rest):
                continue
            tag = "SPK " if pid in speaker_pids else "    "
            s = tag + scrub(ln, vals)
            if s in seen:  # drop exact duplicates (dump + stream overlap)
                continue
            seen.add(s); fo.write(s + "\n"); kept += 1
    return total, kept


# ---------------- main ----------------
def main():
    if not reachable():
        print("RECON_DEVICE_UNREACHABLE", file=sys.stderr); return 2
    rawdir = os.path.join(PASSIVE, f"raw-{SUFFIX}"); os.makedirs(rawdir, exist_ok=True)
    raw_lc = os.path.join(SECRET, "passive-raw", f"logcat-{SUFFIX}.txt")
    vals = secret_values()
    ipmap, dns = load_static()
    uidpk = uid_packages()
    # pre-window history (read-only dump, no clear)
    with open(raw_lc, "w") as f:
        f.write(adb("logcat -d -v threadtime", 90))
    os.chmod(raw_lc, 0o600)
    lc = LogcatStream(raw_lc); lc.start()
    t0 = time.time(); n = 0; failed = None
    agg = {}; speaker_pids = set(); proc_seen = {}; fd_hits = 0
    started = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    try:
        while True:
            t = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            blob = adb("echo '#TCP'; cat /proc/net/tcp; echo '#TCP6'; cat /proc/net/tcp6; echo '#UDP'; cat /proc/net/udp; "
                       "echo '#UDP6'; cat /proc/net/udp6; echo '#PS'; ps")
            with open(os.path.join(rawdir, f"snap-{n:03d}.txt"), "w") as f:
                f.write(f"# {t}\n{blob}")
            parts = dict(re.findall(r"#(TCP6?|UDP6?|PS)\n(.*?)(?=\n#(?:TCP6?|UDP6?|PS)\n|\Z)", blob, re.S))
            procs = parse_ps(parts.get("PS", ""))
            for p, v in procs.items():
                proc_seen[p] = v
                if v["name"].startswith(SPEAKER):
                    speaker_pids.add(p)
            interesting = [p for p, v in procs.items() if v["name"].startswith((SPEAKER,) + VENDOR)]
            inode_pid = fd_inodes(interesting) if n == 0 else {}
            fd_hits += len(inode_pid)
            for k in ("TCP", "TCP6", "UDP", "UDP6"):
                for r in parse_net(parts.get(k, ""), k.lower()):
                    sc = scope(r["rip"])
                    listener = r["state"] in ("LISTEN", "UNCONN") and sc == "unspecified"
                    if listener:
                        key = ("listen", r["proto"], r["lip"], r["lport"])
                    else:
                        key = ("remote", r["proto"].rstrip("6"), r["rip"], r["rport"])
                    e = agg.setdefault(key, {"states": defaultdict(int), "snapshots": set(), "uids": set(),
                                             "owners": set(), "methods": set(), "lports": set(), "first": t, "last": t})
                    own, meth = owner(r, procs, inode_pid, uidpk)
                    e["states"][r["state"]] += 1; e["snapshots"].add(n); e["uids"].add(r["uid"])
                    e["owners"].add(own); e["methods"].add(meth); e["lports"].add(r["lport"]); e["last"] = t
            n += 1
            if time.time() - t0 + INTERVAL > DURATION:
                break
            time.sleep(max(0, INTERVAL - ((time.time() - t0) % INTERVAL)))
    except Exception as ex:  # ADB lost mid-run
        failed = repr(ex)
    finally:
        lc.stop(); lc.join(15)
    try:
        with open(raw_lc, "a") as f:  # tail flush (stream may lag)
            f.write(adb("logcat -d -v threadtime -t 2000", 90))
    except Exception:
        pass
    total, kept = filter_logcat(raw_lc, os.path.join(PASSIVE, f"logcat-filtered-{SUFFIX}.txt"), speaker_pids, vals)

    remotes, listeners = [], []
    for key, e in sorted(agg.items(), key=lambda kv: (kv[0][0], -len(kv[1]["snapshots"]))):
        base = {"proto": key[1], "states": dict(e["states"]), "snapshots_seen": len(e["snapshots"]),
                "uids": sorted(e["uids"]), "owner": sorted(e["owners"]), "owner_method": sorted(e["methods"]),
                "first_seen": e["first"], "last_seen": e["last"]}
        if "unknown" in e["owners"]:
            base["owner_class"] = "indeterminate"
        if key[0] == "listen":
            listeners.append({"addr": key[2], "port": key[3], **base})
        else:
            ip = key[2]; sc = scope(ip)
            m = ipmap.get(ip, [])
            remotes.append({"ip": ip, "port": key[3], "scope": sc, "local_ports": len(e["lports"]),
                            "ptr": ptr(ip) if sc == "external" else None,
                            "static_match": [{"component": c, "host": h, "ref": rf} for c, h, rf in m][:6], **base})
    ext = [r for r in remotes if r["scope"] == "external"]
    outcome = "failed" if failed else ("ok" if ext else "empty")
    out = {"plan": "cloud/dependency-recon", "tasks": ["2.1", "2.2"], "session": SESSION, "stamp": STAMP,
           "window": {"started": started, "snapshots": n, "interval_s": INTERVAL, "duration_s": DURATION},
           "outcome": outcome, "error": failed,
           "ownership_note": "shell uid cannot read /proc/<pid>/fd of app processes; owner falls back to uid->ps/dumpsys",
           "fd_inode_hits": fd_hits, "speaker_pids": sorted(speaker_pids),
           "processes": {str(p): v for p, v in sorted(proc_seen.items()) if v["name"].startswith((SPEAKER,) + VENDOR)},
           "remote_endpoints": remotes, "listeners": listeners,
           "logcat": {"raw_lines": total, "kept_lines": kept,
                      "raw_path": os.path.relpath(raw_lc, REPO), "filtered": f"work/recon/passive/logcat-filtered-{SUFFIX}.txt"}}
    jp = os.path.join(PASSIVE, f"netwatch-{SUFFIX}.json")
    json.dump(out, open(jp, "w"), indent=1, default=list)
    print(json.dumps({"outcome": outcome, "snapshots": n, "external": len(ext), "listeners": len(listeners),
                      "logcat_kept": kept, "json": os.path.relpath(jp, REPO)}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
