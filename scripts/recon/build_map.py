"""build_map.py — engine of build-map.sh (recon task 4.1). See build-map.sh for usage."""
import collections, csv, datetime, glob, json, os, re, sys

REPO = sys.argv[1]; CHECK = sys.argv[2:]
R = os.path.join(REPO, "work", "recon")
TZ8 = datetime.timezone(datetime.timedelta(hours=8))
J = lambda p: json.load(open(os.path.join(R, p)))

static = J("static-endpoints.json")
live = J("liveness.json")
nw = json.load(open(sorted(glob.glob(os.path.join(R, "passive", "netwatch-*.json")))[-1]))
lc_path = sorted(glob.glob(os.path.join(R, "passive", "logcat-filtered-*.txt")))[-1]
logcat = open(lc_path, errors="replace").read()
dnscache = J("passive/dns-cache.json")
# final emu runs only (earlier runs are superseded: wrong CA store / hung / wrong override / empty)
CAPS = {"A": "emu/captureA-20261130T020926Z", "B": "emu/captureB-20261130T024350Z"}
caps = {k: [json.loads(l) for l in open(os.path.join(R, v, "flows.jsonl"))] for k, v in CAPS.items()}
router_rows = list(csv.DictReader(open(os.path.join(R, "router", "dst_summary.csv"))))
router_max = 0.0; router_n = 0
for l in open(os.path.join(R, "router", "flows.jsonl")):
    f = json.loads(l); router_n += 1
    router_max = max(router_max, f.get("ts_last_seen") or 0, f.get("ts_first_seen") or 0)

# ---- noise filter: strings that are not endpoints the app can contact ----
NOISE_EXACT = {"asn.com", "test.com", "net.net", "xx.xx.com", "j.com", "odoca.com", "s0907", "logs.info",
               "0hxd.io", "rgbdata.xyz", "netty.io", "bitbucket.org", "xiph.org", "www.audiocoding.com",
               "chrome-devtools-frontend.appspot.com", "xiaomi.com", "qq.com", "baidu.com", "miio.info",
               "git.ainirobot.com", "fgit.ainirobot.com", "ggit.ainirobot.com", "maps.google.com"}
NOISE_RE = re.compile(r"(ocsp|crl|cert|ssl|symc[bd]|wosign|digicert|identrust|letsencrypt|amazontrust|entrust|"
                      r"usertrust|geotrust|thawte|verisign|keynectis|public-trust|ss2\.us|gicert|godaddy|"
                      r"starfield|aia\d?\.)|<redacted>|\.com0|\.net0", re.I)
NOISE_REASON = {"git.ainirobot.com": "build path string in libclient.so", "asn.com": "ASN.1 token",
                "miio.info": "miio protocol method name", "xiaomi.com": "bare domain in thrift/id strings",
                "qq.com": "bare domain (cookie/domain check)", "baidu.com": "bare domain (reachability label)"}

def noise(kind, v, scope):
    if scope in ("multicast/reserved", "private", "loopback"):
        return "non-routable scope " + scope
    if kind == "ip" and re.fullmatch(r"\d\.\d\.\d\.\d+", v):
        return "version-like literal"
    if v in NOISE_EXACT:
        return NOISE_REASON.get(v, "token / sample / library string, not a contacted endpoint")
    if NOISE_RE.search(v):
        return "CA / X.509 / OCSP / CRL string or redacted fragment"
    return None

INFRA = {"168.95.1.1": "ISP DNS resolver (HiNet)", "192.168.50.1": "LAN router", "192.168.50.64": "the device itself",
         "connectivitycheck.android.com": "Android OS captive-portal probe, not the app"}

# ---- component defaults: function, process, criticality, tls, recommendation ----
COMP = {
    "xiaobao-app": ("online", "main", "feature"), "cmcm-orion-kratos": ("nlu", "main", "feature"),
    "baidu-lbs": ("location", "main", "optional"), "tencent-av": ("unknown", "main", "optional"),
    "xiaomi-push": ("push", ":other", "optional"), "other": ("iot", "main", "optional"),
    "xiaomi-miot": ("iot", "main", "optional"), "tencent-txdevice": ("binding", "main", "optional"),
    "tencent-bugly": ("telemetry", "main", "optional"), "tencent-other": ("telemetry", "main", "optional"),
    "tencent-xiaowei": ("asr", "main", "optional"), "lanbao-vendor": ("iot", "vendor app", "optional"),
}
DROP_FUNCS = {"telemetry", "location", "iot", "push", "unknown"}
TEST_PRE = re.compile(r"(test|pre)\b|test\d?\.|pre\.|ovspre|speakerpre|speakertest|^xb1?\.asr|^asr1?\.ovspre|^test1?\.xiaobao")
CN_PROD = {"ovs.ainirobot.com", "passport.ainirobot.com", "xiaobaoapispeaker.ainirobot.com"}
# curated core / notable entries (jadx refs: work/apk/jadx/sources/...)
CUR = {
 "jp-ovs.ainirobot.com": dict(function="nlu", process="main", criticality="blocking", protocol="https",
     path_prefix="/intent/invoke", auth="form fields text,intent,params,sid,sign (signed request)",
     replicability="easy", recommendation="replicate",
     notes="Kratos resource server; NLU + box-status report. orion/kratos/business/net/c.java:12, EnvironmentConfig.java:50"),
 "jp-passport.ainirobot.com": dict(function="online", process="main", criticality="blocking", protocol="https",
     path_prefix="/oauth2/token, /ucenter/foundation/user", auth="OAuth2 access/refresh token",
     replicability="easy", recommendation="replicate", notes="orion/kratos/blades/sauth/a/a.java:14-18"),
 "jp-passport.ainirobot.com:8888": dict(function="online", process="main", criticality="blocking", protocol="https",
     port=8888, auth="unknown (sauth client)", replicability="easy", recommendation="replicate",
     notes="AccountURL + ':8888/' in orion/kratos/blades/sauth/a/b.java:13,21"),
 "jp-xiaobaoapispeaker.ainirobot.com": dict(function="binding", process="main", criticality="feature", protocol="https",
     path_prefix="/SmartHome/checkBindMijia", auth="query appid,data,params,sign", replicability="easy",
     recommendation="replicate", notes="app API base, com/cmcm/xiaobao/speaker/b.java:8"),
 "jp-api.update.ainirobot.com": dict(function="ota", process="main", criticality="optional", protocol="http",
     path_prefix="/check/updateWakeupModel, /check/updateRom, /check/updateApp",
     auth="query client_id,device_id,device_version,dt,os_version,sign", replicability="easy", recommendation="stub",
     notes="alive vendor OTA; stub to 'no update' so a vendor push cannot overwrite a patched build"),
 "jp-h2asr.ainirobot.com": dict(function="asr", process=":asr", criticality="core-voice", protocol="https",
     path_prefix="/streaming-asr", auth="unknown", replicability="medium", recommendation="replicate",
     notes="streaming framing never observed (DD-8); EnvironmentConfig.java:32"),
 "jp-h2tts.ainirobot.com": dict(function="tts", process="main", criticality="core-voice", protocol="http", port=8003,
     path_prefix="/text2audio", auth="unknown", replicability="easy", recommendation="replicate",
     notes="TTS_URL_RELEASE = http://<jp-h2tts>:8003/text2audio, EnvironmentConfig.java:148"),
 "ts.asr.ainirobot.com": dict(function="asr", process=":asr", criticality="core-voice", tls="native-custom",
     protocol="http", replicability="hard", recommendation="bypass", notes="libqnet-arm.so policy/conn URLs"),
 "203.0.113.121": dict(function="wake", process=":asr", criticality="optional", protocol="http", path_prefix="/asr",
     replicability="medium", recommendation="drop", notes="UploadWakeupService wake-audio upload, literal IP"),
 "203.0.113.122": dict(function="tts", process="main", criticality="feature", protocol="http", path_prefix="/text2audio",
     replicability="medium", recommendation="drop", notes="literal-IP TTS in com/orion/a/a/a.java:8; jp-h2tts is the configured path"),
 "jp-recv.bi.ainirobot.com": dict(function="telemetry", process="main", criticality="optional", protocol="http", port=8088,
     path_prefix="/c", replicability="easy", recommendation="drop", component="cmcm-orion-kratos",
     notes="BI post url seen in logcat (SupportWrapper); not a literal string in the APK"),
 "www.baidu.com": dict(function="online", criticality="feature",
     notes="reachability probe target (router ICMP to its IPs); effect of failure on 'offline' state not verified"),
 "ot.io.mi.com": dict(protocol="udp", port=8053, tls="none", notes="miio cloud channel; UDP not probed in 4.2"),
 "register.xmpush.xiaomi.com": dict(protocol="https", path_prefix="/pass/register", auth="Xiaomi push app id/token"),
 "app.chat.global.xiaomi.net": dict(protocol="xmpp", port=5222, tls="unknown"),
 "203.0.113.161": dict(function="push", process=":other", protocol="xmpp", replicability="infeasible",
     component="xiaomi-push", notes="Xiaomi push XMPP :5222; attribution by address block (47.241.x of app.chat.global.xiaomi.net) and port, not by name"),
 "203.0.113.162": dict(function="push", process=":other", protocol="xmpp", replicability="infeasible",
     component="xiaomi-push", notes="emulator capture A CONNECT :5222; same attribution as 203.0.113.161"),
}
QNET_IPS = {"203.0.113.131", "203.0.113.132", "203.0.113.133", "203.0.113.134"}
CONTENT = {"isure.stream.qqmusic.qq.com", "dlbcdn.ocm.ainirobot.com", "fdfs.xmcdn.com", "res.psy-1.com",
           "live.xmcdn.com", "203.0.113.141", "203.0.113.142", "203.0.113.143", "77wdt0.com1.z0.glb.clouddn.com"}
TELEM = {"recv.bi.ainirobot.com", "helpshoujikong0.ksmobile.com", "apns.ksmobile.com", "ovs-device-log.s3.ap-northeast-1.amazonaws.com",
         "android.bugly.qq.com", "rqd.uu.qq.com", "bugly.qq.com", "gz.file.myqcloud.com", "metok.sys.miui.com", "ccc.sys.miui.com"}
LOCN = {"pv.sohu.com", "ip.chinaz.com"}

# ---- name -> IPs (liveness DNS + passive dns-cache); reverse index ----
host_ips = collections.defaultdict(set)
for r in live["results"]:
    if r["kind"] == "host":
        host_ips[r["target"]] |= set(r["resolve"].get("ips") or [])
# single host-side getent made in this task (DD-6 allows one resolve): jp-recv.bi appears only in device logcat
host_ips["jp-recv.bi.ainirobot.com"] |= {"203.0.113.151"}
for h, ips in dnscache.items():
    if not re.fullmatch(r"[\d.]+", h):
        host_ips[h] |= set(ips or [])
ip_hosts = collections.defaultdict(set)
for h, ips in host_ips.items():
    for i in ips:
        ip_hosts[i].add(h)

entries = collections.OrderedDict(); noise_out = []

def key(v, port=None):
    return v + (":%d" % port if port else "")

def ent(v, kind, component=None, port=None):
    k = key(v, port)
    if k not in entries:
        entries[k] = {"id": re.sub(r"[^a-z0-9]+", "-", k.lower()).strip("-"), "_v": v, "_kind": kind,
                      "_ports": set([port] if port else []), "_comps": set([component] if component else []),
                      "evidence": [], "_src": set()}
    return entries[k]

def add_ev(e, source, ref, counted=True, note=None):
    ev = {"source": source, "ref": ref}
    if note: ev["note"] = note
    if not counted: ev["counted_for_dd1"] = False
    if ev not in e["evidence"]: e["evidence"].append(ev)
    if counted: e["_src"].add(source)

# 1) static
for comp, c in static["components"].items():
    for s in c["endpoints"]:
        why = noise(s["kind"], s["value"], s.get("scope"))
        if why:
            noise_out.append({"value": s["value"], "component": comp, "reason": why}); continue
        e = ent(s["value"], s["kind"], comp)
        e["_ports"] |= set(s.get("ports") or [])
        add_ev(e, "static", s["refs"][0], note="%d occurrence(s)" % s["occurrences"])
ent("jp-passport.ainirobot.com", "host", "cmcm-orion-kratos", 8888)
add_ev(entries["jp-passport.ainirobot.com:8888"], "static",
       "stock:sources/orion/kratos/blades/sauth/a/b.java:13", note="AccountURL + ':8888/'")

def by_ip(ip, port, source, ref, note=None):
    """attribute an IP observation; counts only when the IP maps to exactly one known name"""
    if port == 8888 and ip in host_ips["jp-passport.ainirobot.com"]:
        add_ev(entries["jp-passport.ainirobot.com:8888"], source, ref, note="port 8888 is used only by the sauth client")
        return
    hs = sorted(h for h in ip_hosts.get(ip, ()) if key(h) in entries)
    if ip in INFRA:
        return
    if len(hs) == 1:
        add_ev(entries[key(hs[0])], source, ref, note=(note or "") + " ip %s:%s" % (ip, port))
    else:
        for h in hs:
            add_ev(entries[key(h)], source, ref, counted=False,
                   note="ip %s:%s shared by %s; not counted" % (ip, port, ", ".join(hs)))
    if key(ip) in entries:
        add_ev(entries[key(ip)], source, ref)
    elif not hs:
        e = ent(ip, "ip", None, None); e["_ports"].add(port); add_ev(e, source, ref, note=note)

# 2) passive: netwatch sockets + filtered logcat host mentions
NWREF = "work/recon/passive/" + os.path.basename(sorted(glob.glob(os.path.join(R, "passive", "netwatch-*.json")))[-1])
LCREF = "work/recon/passive/" + os.path.basename(lc_path)
for s in nw["remote_endpoints"]:
    if s["scope"] == "external":
        by_ip(s["ip"], s["port"], "passive", NWREF, note="%s %s x%d" % (s["proto"], "/".join(s["states"]), s["snapshots_seen"]))
lc_hosts = collections.Counter(re.findall(r"\b((?:[a-z0-9-]+\.)+(?:com|net|cn))\b", logcat))
for h, n in lc_hosts.items():
    if key(h) in entries:
        add_ev(entries[key(h)], "passive", LCREF, note="%d logcat mention(s)" % n)
    elif h.endswith("ainirobot.com"):
        e = ent(h, "host", "cmcm-orion-kratos"); add_ev(e, "passive", LCREF, note="%d logcat mention(s)" % n)

# 3) router conntrack (warroom poller; real device traffic)
for row in router_rows:
    port = int(row["dport"]) if row["dport"] else None
    note = "%s flows=%s unreplied=%s" % (row["proto"], row["flows"], row["unreplied_flows"])
    if row["proto"] == "icmp":
        note += " (ICMP reachability ping)"
    by_ip(row["dst"], port, "router", "work/recon/router/dst_summary.csv", note=note)

# 4) dynamic: final emulator captures A (stock hosts) and B (jp-* -> CN override)
for cap, fl in caps.items():
    ref = "work/recon/" + CAPS[cap] + "/flows.jsonl"
    for f in fl:
        if f["kind"] in ("http", "http-error"):
            h = f["host"]
            if h in INFRA:
                continue
            e = entries.get(key(h)) or ent(h, "host", None)
            add_ev(e, "dynamic", ref, note="capture %s %s %s -> %s" % (cap, f["method"], f["path"],
                                                                          f.get("status") or (f.get("error") or "")[:40]))
            e.setdefault("_paths", set()).add(f["path"])
        elif f["kind"] == "tcp" and f.get("dst"):
            by_ip(f["dst"][0], f["dst"][1], "dynamic", ref, note="capture %s CONNECT tunnel" % cap)

# ---- classification ----
LIVE = collections.defaultdict(list)
for r in live["results"]:
    LIVE[r["target"]].append(r)

def liveness(v, port):
    rows = LIVE.get(v, [])
    if port:
        rows = [r for r in rows if r.get("port") == port] or rows
    if not rows:
        return "not-run", None, "not in the 4.2 probe set"
    lv = [r["liveness"] for r in rows]
    best = next((x for x in ("alive", "dead", "changed") if x in lv), None)
    pa = max(r["probed_at"] for r in rows)
    if best:
        return best, pa, None
    return "not-run", pa, "dns-only: name resolves, no port known to probe" if "dns-only" in lv else "probe not run (computed address or UDP)"

HOP = {"boot": "boot", "online": "online", "binding": "online", "wake": "wake", "asr": "asr", "nlu": "nlu",
       "tts": "tts", "content": "playback"}
SRC_ORDER = ["static", "passive", "router", "dynamic"]
out = []
for k, e in entries.items():
    v = e["_v"]; comp = sorted(e["_comps"])[0] if e["_comps"] else "unattributed"
    cur = CUR.get(k, {}) or (CUR.get(v, {}) if not e["_ports"] - {443, 80} else {})
    func, proc, crit = COMP.get(comp, ("unknown", "main", "optional"))
    if v in CONTENT: func, crit = "content", "feature"
    if v in TELEM: func, crit = "telemetry", "optional"
    if v in LOCN: func = "location"
    if v in QNET_IPS: func, crit = "asr", "core-voice"
    if "xmpush" in v or "chat" in v and "xiaomi" in v or "resolver.msg" in v: func, proc = "push", ":other"
    if v in ("loc.map.baidu.com", "dns.map.baidu.com", "itsdata.map.baidu.com", "sapi.skyhookwireless.com"): func = "location"
    func = cur.get("function", func); proc = cur.get("process", proc); crit = cur.get("criticality", crit)
    ports = sorted(p for p in e["_ports"] if p)
    port = cur.get("port") or (ports[0] if len(ports) == 1 else (443 if 443 in ports else (ports[0] if ports else None)))
    lv, pa, lv_reason = liveness(v, port)
    if v in INFRA:
        continue
    test_pre = bool(TEST_PRE.search(v)) and v not in CUR
    ips = sorted(host_ips.get(v, ())) if e["_kind"] == "host" else [v]
    # protocol / tls
    proto = cur.get("protocol")
    if not proto:
        proto = "https" if port == 443 else ("http" if port in (80, 8088, 8003, 8091, 18003) else
                                            ("xmpp" if port == 5222 else ("udp" if port == 8053 else "unknown")))
    tls = cur.get("tls") or ("standard" if proto == "https" else ("none" if proto == "http" else "unknown"))
    if comp in ("tencent-txdevice", "tencent-xiaowei") or (comp == "tencent-av" and v.endswith("ainirobot.com")):
        tls = "native-custom" if tls == "unknown" else tls
    repl = cur.get("replicability")
    if not repl:
        if comp in ("tencent-txdevice", "tencent-xiaowei", "xiaomi-miot", "xiaomi-push") or v in QNET_IPS:
            repl = "infeasible" if comp in ("tencent-txdevice", "xiaomi-push", "xiaomi-miot") else "hard"
        elif e["_kind"] == "ip":
            repl = "medium"
        else:
            repl = "easy"
    # recommendation
    rec = cur.get("recommendation")
    if not rec:
        if v in CN_PROD or test_pre: rec = "drop"
        elif repl in ("hard", "infeasible") and crit in ("blocking", "core-voice", "feature"): rec = "bypass"
        elif func == "content": rec = "bypass" if lv == "dead" else "drop"
        else: rec = "drop"
    # redirect method
    if rec == "bypass":
        redir = "bypass"
    elif e["_kind"] == "ip" or tls == "native-custom":
        redir = "apk-patch"
    elif proto == "https":
        redir = "dns+ca"
    else:
        redir = "dns"
    if rec == "drop" and lv == "alive":
        redir_note = "leave untouched (alive third party / not needed by the replica)"
    elif rec == "drop":
        redir_note = "sinkhole via %s or leave failing" % redir
    else:
        redir_note = None
    srcs = [s for s in SRC_ORDER if s in e["_src"]]
    conf = "confirmed" if len(srcs) >= 2 else "suspected"
    missing = [s for s in SRC_ORDER if s not in srcs] if conf == "suspected" else []
    reason = []
    if v in CN_PROD: reason.append("CN production twin; unusable for the stock client (recon DD-10)")
    if test_pre: reason.append("test/pre environment, not selected by the release build (recon DD-9)")
    endpoint = {"ips": ips, "port": port}
    if e["_kind"] == "host": endpoint = {"domain": v, **endpoint}
    pp = cur.get("path_prefix") or (", ".join(sorted(e.get("_paths", ()))) or None)
    if pp: endpoint["path_prefix"] = pp
    out.append({
        "id": e["id"], "endpoint": endpoint, "protocol": proto, "tls": tls,
        "component": cur.get("component", comp), "process": proc, "function": func,
        "chain_hop": HOP.get(func, "off-chain"), "criticality": crit,
        "auth": cur.get("auth", "unknown"), "evidence": e["evidence"],
        "evidence_methods": srcs, "confidence": conf, "missing_methods": missing,
        "liveness": lv, "probed_at": pa, **({"liveness_reason": lv_reason} if lv_reason else {}),
        "alive": {"alive": True, "dead": False}.get(lv),
        "replicability": repl, "redirect_method": redir, **({"redirect_note": redir_note} if redir_note else {}),
        "recommendation": rec, **({"rationale": "; ".join(reason)} if reason else {}),
        **({"notes": cur["notes"]} if cur.get("notes") else {}),
    })

CRIT_RANK = {"blocking": 0, "core-voice": 1, "feature": 2, "optional": 3}
HOP_RANK = {h: i for i, h in enumerate(["boot", "online", "wake", "asr", "nlu", "tts", "playback", "off-chain"])}
out.sort(key=lambda x: (HOP_RANK[x["chain_hop"]], CRIT_RANK[x["criticality"]], x["recommendation"] == "drop", x["id"]))

chain = []
for hop in ["boot", "online", "wake", "asr", "nlu", "tts", "playback"]:
    ids = [x["id"] for x in out if x["chain_hop"] == hop and x["recommendation"] != "drop"]
    item = {"hop": hop, "entries": ids}
    if hop == "boot":
        item.update(local=True, evidence="work/emu/avd-20261130T030532Z/receipt.json (app reaches MainActivity with all cloud hosts dead; StartupService/ORMediaService are local)")
    if hop == "wake":
        item["local_part"] = "wake-word detection is on-device (:asr, libcmTalkAndroid.so / model files); only model update and wake-audio upload are remote"
    if not ids and hop != "boot":
        item["missing_evidence"] = "no live traffic for this hop was ever observed (DD-8, no mic routing)"
    chain.append(item)

rc = datetime.datetime.fromtimestamp(router_max, TZ8)
doc = {
    "plan": "cloud/dependency-recon", "task": "4.1", "schema": "DependencyEntry",
    "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "dd1_rule": "confirmed = >=2 independent methods among static, passive (device netwatch/logcat), router (conntrack), dynamic (emulator mitm); IP evidence counts only when the IP maps to exactly one known name",
    "sources": {"static": "work/recon/static-endpoints.json", "passive": [NWREF, LCREF, "work/recon/passive/dns-cache.json"],
                "liveness": "work/recon/liveness.json", "dynamic": ["work/recon/" + v + "/flows.jsonl" for v in CAPS.values()],
                "region": "work/recon/region-selection.md",
                "router": {"files": ["work/recon/router/flows.jsonl", "work/recon/router/dst_summary.csv"],
                           "flows": router_n, "cutoff": rc.isoformat(), "cutoff_epoch": router_max,
                           "poller_runs_until": "2026-12-01T04:28:23+08:00", "complete": False}},
    "counts": {"entries": len(out), "by_confidence": dict(collections.Counter(x["confidence"] for x in out)),
               "by_recommendation": dict(collections.Counter(x["recommendation"] for x in out)),
               "by_liveness": dict(collections.Counter(x["liveness"] for x in out)),
               "noise_filtered": len(noise_out)},
    "chain": chain, "entries": out, "noise_filtered": noise_out,
    "excluded_infrastructure": INFRA,
}
txt = json.dumps(doc, indent=1, ensure_ascii=False)

# ---- leak guard (spec: RECON_SECRET_LEAK_GUARD, file not written) ----
vals = set()
for f in ("leak-values.txt", "leak-values-static.txt"):
    p = os.path.join(R, "secret", f)
    if os.path.exists(p):
        vals |= {l.strip() for l in open(p, errors="replace") if len(l.strip()) >= 6}
hits = [("dependency-map.json", len(v)) for v in vals if v in txt]
for c in CHECK:
    t = open(c, errors="replace").read()
    hits += [(os.path.relpath(c, REPO), len(v)) for v in vals if v in t]
if hits:
    print("RECON_SECRET_LEAK_GUARD", json.dumps(sorted({h[0] for h in hits})), file=sys.stderr)
    sys.exit(5)
open(os.path.join(R, "dependency-map.json"), "w").write(txt + "\n")
print(json.dumps({"entries": len(out), **doc["counts"], "router_cutoff": rc.isoformat(), "leak_guard": "clean",
                  "checked": [os.path.relpath(c, REPO) for c in CHECK]}, ensure_ascii=False))
