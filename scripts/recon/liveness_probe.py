#!/usr/bin/env python3
"""Worker for liveness-probe.sh (plan cloud/dependency-recon task 4.2, DD-6).

One probe per (host|ip, port). Hosts: one getaddrinfo, then TCP to the first A record.
IPs: TCP directly. Port 443: one TLS handshake with SNI (host) and no verification
(we only read the presented certificate). Ports come only from the inputs; endpoints
without a known port get the scheme default from url_samples or are skipped as not-run.
"""
import csv, datetime, glob, json, os, re, socket, ssl, sys, time

REPO = os.environ["REPO"]
TO = float(os.environ["PROBE_TIMEOUT"]); GAP = float(os.environ["PROBE_GAP"])
OUT = os.path.join(REPO, "work/recon/liveness.json")
SKIP_COMP = {"tencent-av", "openssl", "media-player"}  # CA/X.509 + build strings, not endpoints
NOISE = re.compile(r"(^|\.)(test\.com|asn\.com|net\.net|maps\.google\.com|www\.baidu\.com|xiaomi\.com|qq\.com)$|<|\.so$")


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def collect():
    eps = {}  # (target, port) -> {kind, sources:set, components:set}

    def add(target, port, kind, src, comp=None):
        k = (target, int(port))
        e = eps.setdefault(k, {"kind": kind, "sources": set(), "components": set()})
        e["sources"].add(src)
        if comp:
            e["components"].add(comp)

    st = json.load(open(os.path.join(REPO, "work/recon/static-endpoints.json")))
    for comp, v in st["components"].items():
        if comp in SKIP_COMP:
            continue
        for e in v["endpoints"]:
            val = e["value"]
            if NOISE.search(val):
                continue
            ports = set(e.get("ports") or [])
            for u in e.get("url_samples") or []:
                m = re.match(r"(\w+)://[^/:]+(?::(\d+))?", u)
                if m:
                    ports.add(int(m.group(2)) if m.group(2) else {"https": 443, "wss": 443, "http": 80, "ws": 80}.get(m.group(1).lower(), 0))
            ports.discard(0)
            if e["kind"] == "ip" and e.get("scope") != "public":
                continue
            if not ports:
                add(val, 0, e["kind"], "static", comp)  # no port known -> DNS only / not-run tcp
            for p in ports:
                add(val, p, e["kind"], "static", comp)
    for f in sorted(glob.glob(os.path.join(REPO, "work/recon/passive/netwatch-*.json"))):
        for r in json.load(open(f))["remote_endpoints"]:
            if r["scope"] == "external":
                add(r["ip"], r["port"], "ip", "passive:" + r["proto"])
    rp = os.path.join(REPO, "work/recon/router/dst_summary.csv")
    if os.path.exists(rp):
        for row in csv.DictReader(open(rp)):
            add(row["dst"], row["dport"], "ip", "router:" + row["proto"])
    return eps


def tls_probe(ip, port, sni):
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    t = time.time()
    try:
        with socket.create_connection((ip, port), timeout=TO) as s:
            with ctx.wrap_socket(s, server_hostname=sni) as ss:
                der = ss.getpeercert(binary_form=True)
                ver = ss.version()
        info = {"ok": True, "version": ver, "ms": int((time.time() - t) * 1000)}
        try:
            from cryptography import x509
            c = x509.load_der_x509_certificate(der)
            info["subject"] = c.subject.rfc4514_string(); info["issuer"] = c.issuer.rfc4514_string()
            try:
                info["san"] = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)[:20]
            except Exception:
                info["san"] = []
            info["not_after"] = c.not_valid_after_utc.isoformat() if hasattr(c, "not_valid_after_utc") else str(c.not_valid_after)
            # verify chain+hostname separately (no extra connection): only report whether name matches SAN
            if sni:
                info["sni_in_san"] = any(sni == s or (s.startswith("*.") and sni.endswith(s[1:]) and sni.count(".") == s.count(".")) for s in info["san"])
        except ImportError:
            info["cert_sha256"] = __import__("hashlib").sha256(der).hexdigest()
        return info
    except Exception as ex:
        return {"ok": False, "error": type(ex).__name__ + ": " + str(ex)[:160]}


def tcp_probe(ip, port):
    t = time.time()
    try:
        with socket.create_connection((ip, port), timeout=TO):
            return {"ok": True, "ms": int((time.time() - t) * 1000)}
    except Exception as ex:
        return {"ok": False, "error": type(ex).__name__ + ": " + str(ex)[:120], "ms": int((time.time() - t) * 1000)}


def resolve(host):
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(host, None, socket.AF_INET)}), None
    except OSError as ex:
        return [], type(ex).__name__ + ": " + str(ex)[:80]


def main():
    eps = collect()
    results = []
    for (target, port), meta in sorted(eps.items(), key=lambda kv: (kv[1]["kind"], kv[0])):
        r = {"target": target, "kind": meta["kind"], "port": port, "sources": sorted(meta["sources"]),
             "components": sorted(meta["components"]), "probed_at": now()}
        if meta["kind"] == "host":
            ips, err = resolve(target)
            r["resolve"] = {"ok": bool(ips), "ips": ips[:8], "error": err}
            ip = ips[0] if ips else None
            sni = target
        else:
            r["resolve"] = {"ok": None, "note": "literal ip"}
            ip, sni = target, None
        if all(s.endswith(":udp") for s in meta["sources"]):
            r["tcp"] = {"ok": None, "note": "udp-only endpoint; a TCP connect is not a valid probe and UDP has no handshake"}
            r["liveness"] = "not-run"
        elif port == 0:
            r["tcp"] = {"ok": None, "note": "no port in evidence; tcp not-run"}
            r["liveness"] = ("dns-only" if r["resolve"]["ok"] else "dead") if meta["kind"] == "host" else "not-run"
        elif not ip:
            r["tcp"] = {"ok": None, "note": "no address"}
            r["liveness"] = "dead"
        else:
            r["tcp"] = tcp_probe(ip, port)
            if port == 443 and r["tcp"]["ok"]:
                r["tls"] = tls_probe(ip, port, sni)
            r["liveness"] = "alive" if r["tcp"]["ok"] else "dead"
        results.append(r)
        time.sleep(GAP)
    summ = {}
    for r in results:
        summ[r["liveness"]] = summ.get(r["liveness"], 0) + 1
    out = {"plan": "cloud/dependency-recon", "task": "4.2", "generated_at": now(), "timeout_s": TO,
           "method": "one DNS resolve + one TCP connect per (target,port); TLS handshake (no verify) on 443; no HTTP, no scan",
           "summary": summ, "results": results}
    json.dump(out, open(OUT, "w"), indent=1)
    print(json.dumps({"endpoints": len(results), "summary": summ, "out": os.path.relpath(OUT, REPO)}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:  # noqa
        print(f"liveness probe failed: {ex!r}", file=sys.stderr); sys.exit(1)
