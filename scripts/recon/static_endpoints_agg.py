#!/usr/bin/env python3
"""Aggregator for static-endpoints.sh (plan cloud/dependency-recon, A1 tasks 1.1/1.2/1.3/1.5).

Reads jadx output + native strings from $SCR, writes:
  $OUT/static-endpoints.json      scrubbed (no query strings, long opaque tokens masked, no SDK values)
  $SECRET/sdk-params.json         raw SDK init values / manifest meta-data values (untracked, 0600)
"""
import json, os, re, sys, glob, hashlib, datetime, xml.etree.ElementTree as ET
from collections import defaultdict

REPO, SCR, OUT, SECRET, APK, VEND = (os.environ[k] for k in ("REPO", "SCR", "OUT", "SECRET", "APK", "VEND"))
ANS = "{http://schemas.android.com/apk/res/android}"

TLDS = r"(?:com|cn|net|org|tw|io|cc|me|info|top|xyz|hk|so|tv|im|co|us|jp|de|ly|la|mobi|link|ai)"
HOST_RE = re.compile(r"(?<![\w.@-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+" + TLDS + r")(?![\w-]|\.[A-Za-z0-9_])", re.I)
URL_RE = re.compile(r"\b((?:https?|wss?|tcp|udp|mqtts?|rtmp|rtsp|ftp)://[^\s\"'<>\\]{3,})", re.I)
IP_RE = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?::(\d{2,5}))?(?![\d.])")
STRLIT_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
NOISE_HOSTS = re.compile(r"^(?:java|javax|android|dalvik|sun|org\.(?:apache|json|xml|w3c)|schemas\.android|www\.w3|xml\.org|ns\.adobe|apache\.org|example\.(?:com|org))", re.I)
NOISE_EXACT = {"java.net", "android.net", "javax.net", "android.com", "w3.org", "www.w3.org", "schemas.android.com",
               "xmlpull.org", "apache.org", "ns.adobe.com", "purl.org", "json.org", "example.com", "github.com"}
TOKEN_SEG = re.compile(r"[A-Za-z0-9+/=_-]{24,}")
# file names / build paths / CA-policy URLs embedded in X.509 code, not service endpoints
NOISE_SUFFIX = re.compile(r"\.(?:so|pb\.cc|cc|cpp|h|html?|java|lua)$", re.I)
CA_HOSTS = re.compile(r"(?:^|\.)(?:verisign|geotrust|thawte|symcb|symcd|symauth|entrust|digicert|omniroot|globalsign|godaddy|comodo|usertrust|openssl|gnu|golang|lua|ffmpeg|slf4j|jivesoftware|dns-sd|idna)\.(?:com|net|org|info)$", re.I)

COMPONENTS = [  # (name, path/lib regex, host regex)
    ("tencent-bugly", r"com/tencent/bugly|tencent/feedback", r"bugly\.qq\.com|bugly"),
    ("tencent-txdevice", r"com/tencent/device|libtxdevicesdk|libtencentECC|libTXSHA1|libtxlancommunication|libTVLANCommunication|libDeviceRpcBridge|libwifi_info", r"qcloud|iot\.qq|device\.qq|txdevice"),
    ("tencent-av", r"com/tencent/av|libqav_|libtraeimp|libtraeopus|libTc|libVideoCtrl|libAudio|libCodec|libhwcodec|libqnet|libxplatform|libsilk|libopustool|libstlport", r"avc\.qq|qav|openmsf"),
    ("tencent-xiaowei", r"xiaowei|com/tencent/(?:ai|wx|xw)|libWXVoice|libwxvoiceembed", r"xiaowei|weixin|wx\.qq|ai\.qq"),
    ("tencent-other", r"com/tencent/", r"qq\.com|tencent|gtimg|qpic|qcloud|myqcloud|tencent-cloud"),
    ("xiaomi-push", r"com/xiaomi/(?:push|mipush|xmpush|smack|network|channel|slim|stats)|xmpush", r"xmpush|mipush|push\.xiaomi|xiaomi\.net|mi-img|xmsf"),
    ("xiaomi-miot", r"com/xiaomi/(?:miot|miio|smarthome|youpin|mihome)|libmiio|libmsmart|miot", r"miot|miio|io\.mi\.com|mi\.com|xiaomi\.com"),
    ("baidu-lbs", r"com/baidu/|liblocSDK", r"baidu|bdimg|bdstatic"),
    ("cmcm-orion-kratos", r"com/cmcm/(?:orion|kratos)|orion|kratos|libKratos|libcmTalk|libkksdk|libcmcm_support|com/cm/speech|com/cmcm/(?!xiaobao)", r"cmcm|ksmobile|orion|kratos|liebao|cmcmcdn|cheetah|kingsoft|ijinshan"),
    ("xiaobao-app", r"com/cmcm/xiaobao|com/xiaobao|com/cm/", r"xiaobao|lanbao"),
    ("media-player", r"tv/danmaku/ijk|libijk", r""),
    ("openssl", r"libssl|libcrypto", r""),
    ("lanbao-vendor", r"com/lanbao|libxiaobaoRk3229|libBLIrda|libluajava|liball-in-one|libclient|libNetworkAPI|libAndroidSDK|libm4adec", r"lanbao"),
]


def classify(path, host=""):
    for name, pre, hre in COMPONENTS:
        if re.search(pre, path, re.I):
            return name
    for name, _, hre in COMPONENTS:
        if hre and host and re.search(hre, host, re.I):
            return name
    return "other"


def scrub_url(u):
    u = re.split(r"[?#]", u, 1)[0].rstrip(".,;)")
    m = re.match(r"([a-z]+://[^/]+)(.*)", u, re.I)
    return (m.group(1) + TOKEN_SEG.sub("<redacted>", m.group(2))) if m else TOKEN_SEG.sub("<redacted>", u)


def noise_host(h):
    return (h in NOISE_EXACT or bool(NOISE_HOSTS.match(h)) or bool(NOISE_SUFFIX.search(h)) or bool(CA_HOSTS.search(h))
            or "%" in h or "{" in h)


def valid_ip(ip):
    o = [int(x) for x in ip.split(".")]
    if any(x > 255 for x in o) or o[0] in (0, 255) or ip in ("1.0.0.0",):
        return False
    return True


def ip_scope(ip):
    o = [int(x) for x in ip.split(".")]
    if o[0] == 10 or (o[0] == 172 and 16 <= o[1] <= 31) or (o[0] == 192 and o[1] == 168):
        return "private"
    if o[0] == 127:
        return "loopback"
    if o[0] >= 224:
        return "multicast/reserved"
    return "public"


class Acc:
    def __init__(self):
        self.d = defaultdict(lambda: {"count": 0, "refs": [], "urls": set(), "ports": set()})

    def add(self, key, ref, url=None, port=None):
        e = self.d[key]
        e["count"] += 1
        if len(e["refs"]) < 6 and ref not in e["refs"]:
            e["refs"].append(ref)
        if url and len(e["urls"]) < 40:
            e["urls"].add(url)
        if port:
            e["ports"].add(int(port))


def scan_text(acc, text_iter, ref_fn, comp_fn):
    for lineno, s in text_iter:
        for m in URL_RE.finditer(s):
            u = scrub_url(m.group(1))
            hm = re.match(r"[a-z]+://([^/:]+)(?::(\d+))?", u, re.I)
            host = hm.group(1).lower() if hm else ""
            if not host or noise_host(host):
                continue
            acc.add((comp_fn(host), "host", host), ref_fn(lineno), url=u, port=hm.group(2))
        for m in HOST_RE.finditer(s):
            h = m.group(1).lower()
            if noise_host(h) or h.count(".") < 1:
                continue
            acc.add((comp_fn(h), "host", h), ref_fn(lineno))
        for m in IP_RE.finditer(s):
            ip = m.group(1)
            if valid_ip(ip) and not re.search(r"version|ver\b|v\d", s[max(0, m.start() - 12):m.start()], re.I):
                acc.add((comp_fn(""), "ip", ip), ref_fn(lineno), port=m.group(2))


PIN_PATTERNS = {
    "okhttp_certificate_pinner": r"CertificatePinner",
    "custom_trust_manager": r"implements\s+(?:X509TrustManager|TrustManager)\b|extends\s+X509ExtendedTrustManager",
    "trust_all_checkServerTrusted_empty": r"void\s+checkServerTrusted\([^)]*\)\s*(?:throws[^{]*)?\{\s*\}",
    "custom_hostname_verifier": r"implements\s+HostnameVerifier\b|new\s+HostnameVerifier\s*\(",
    "allow_all_hostname_verifier": r"ALLOW_ALL_HOSTNAME_VERIFIER|AllowAllHostnameVerifier",
    "set_default_ssl_socket_factory": r"setDefaultSSLSocketFactory|setSSLSocketFactory\(",
    "set_default_hostname_verifier": r"setDefaultHostnameVerifier|setHostnameVerifier\(",
    "ssl_context_init": r"SSLContext\.getInstance",
    "pinned_cert_asset": r"\.(?:cer|crt|pem|bks)\"|getAssets\(\)\.open\(\"[^\"]*(?:cer|crt|pem|bks)",
    "public_key_pin_hash": r"sha(?:1|256)/[A-Za-z0-9+/=]{20,}",
}
SDK_PATTERNS = {  # init calls / config keys; VALUES go to secret only
    "tencent-txdevice": r"TXDeviceService\.\w*(?:init|Init|start)\w*\(|TXDeviceSDK|setDeviceInfo|productId|product_id|guid|licence|license|srvPubKey|server_pub_key",
    "tencent-xiaowei": r"XWSDK|XiaoWei\w*\.(?:init|start)|AISDK|appKey|appkey|xiaowei",
    "xiaomi-push": r"MiPushClient\.registerPush|registerPush\(|MIPUSH_APP_ID|MIPUSH_APP_KEY|mipush_appid",
    "xiaomi-miot": r"MiotManager|AppConfiguration|setAppId|miot_app_id|MIOT_APP",
    "baidu-lbs": r"LocationClient|com\.baidu\.lbsapi\.API_KEY|setAK|LocationClientOption",
    "cmcm-orion-kratos": r"Kratos\w*\.(?:init|start)|Orion\w*\.(?:init|start)|kratos|orion",
    "tencent-bugly": r"CrashReport\.initCrashReport|Bugly\.init|BUGLY_APPID",
    "lanbao-ota": r"update_url|UPDATE_URL|checkUpdate|ota|OTA_URL|otaUrl",
}


def java_files(root):
    for p in glob.glob(os.path.join(root, "sources", "**", "*.java"), recursive=True):
        yield p


def scan_java_tree(name, root, acc, pins, sdk, secret_vals):
    nfiles = 0
    for p in java_files(root):
        rel = os.path.relpath(p, root)
        nfiles += 1
        try:
            src = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        lines = src.splitlines()
        comp_default = classify(rel)

        def lit_iter():
            for i, ln in enumerate(lines, 1):
                for m in STRLIT_RE.finditer(ln):
                    yield i, m.group(1)

        scan_text(acc, lit_iter(), lambda ln, rel=rel: f"{name}:{rel}:{ln}",
                  lambda h, c=comp_default: c if c != "other" else classify("", h))
        for k, pat in PIN_PATTERNS.items():
            for m in re.finditer(pat, src):
                ln = src.count("\n", 0, m.start()) + 1
                pins[k].append(f"{name}:{rel}:{ln}")
        for comp, pat in SDK_PATTERNS.items():
            for m in re.finditer(pat, src):
                ln = src.count("\n", 0, m.start()) + 1
                sdk[comp].add(f"{name}:{rel}:{ln}")
                line = lines[ln - 1] if ln - 1 < len(lines) else ""
                secret_vals.append({"component": comp, "ref": f"{name}:{rel}:{ln}", "line": line.strip()[:400]})
    return nfiles


def scan_resources(name, root, acc, secret_vals, manifest_meta):
    res = os.path.join(root, "resources")
    for p in glob.glob(os.path.join(res, "**", "*.xml"), recursive=True):
        rel = os.path.relpath(p, root)
        try:
            lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        scan_text(acc, enumerate(lines, 1), lambda ln, rel=rel: f"{name}:{rel}:{ln}", lambda h: classify("", h))
    man = os.path.join(res, "AndroidManifest.xml")
    if os.path.exists(man):
        try:
            t = ET.parse(man)
            for md in t.iter("meta-data"):
                k = md.get(ANS + "name"); v = md.get(ANS + "value") or md.get(ANS + "resource")
                manifest_meta.append({"app": name, "key": k, "has_value": v is not None})
                secret_vals.append({"component": "manifest-meta", "ref": f"{name}:AndroidManifest.xml", "key": k, "value": v})
        except ET.ParseError:
            pass


def scan_native(acc, strdir, native):
    for t in sorted(glob.glob(os.path.join(strdir, "*.so.txt"))):
        lib = os.path.basename(t)[:-4]
        lines = open(t, encoding="utf-8", errors="replace").read().splitlines()
        comp = classify(lib)
        before = sum(e["count"] for e in acc.d.values())
        scan_text(acc, enumerate(lines, 1), lambda ln, lib=lib: f"native:{lib}:strings#{ln}", lambda h, c=comp: c)
        hits = sum(e["count"] for e in acc.d.values()) - before
        needed = open(t[:-4] + ".needed").read().split() if os.path.exists(t[:-4] + ".needed") else []
        syms = open(t[:-4] + ".syms").read().split() if os.path.exists(t[:-4] + ".syms") else []
        blob = "\n".join(lines)
        markers = sorted({m for m in re.findall(r"\b(HTTP/1\.[01]|POST |GET |Content-Type|Host: |websocket|Sec-WebSocket|XMPP|<stream:stream|jabber|MQTT|protobuf|TLSv1(?:\.\d)?|SSLv3|BEGIN CERTIFICATE|BEGIN PUBLIC KEY|BEGIN RSA PUBLIC KEY|ecdh|ECDH|secp\d+\w+|x-tencent|wup|jce|tars)", blob)})
        native.append({"lib": lib, "component": comp, "endpoint_hits": hits, "needed": needed,
                       "net_tls_symbols": syms, "uses_libssl": any(n in ("libssl.so", "libcrypto.so") for n in needed),
                       "protocol_markers": markers[:30],
                       "embedded_cert_or_key": bool(re.search(r"BEGIN (?:CERTIFICATE|PUBLIC KEY|RSA PUBLIC KEY)", blob))})


def main():
    acc = Acc(); pins = defaultdict(list); sdk = defaultdict(set); secret_vals = []; meta = []; native = []
    apps = {}
    for name in ("stock", "com.lanbao.rk3229.service", "com.lanbao.update", "com.lanbao.bcdiag"):
        root = os.path.join(SCR, "jadx", name)
        sub = Acc(); spins = defaultdict(list); ssdk = defaultdict(set)
        n = scan_java_tree(name, root, sub, spins, ssdk, secret_vals)
        scan_resources(name, root, sub, secret_vals, meta)
        apps[name] = {"java_files": n, "pinning": {k: {"count": len(v), "refs": v[:8]} for k, v in spins.items()},
                      "sdk_init_refs": {k: sorted(v)[:12] for k, v in ssdk.items()}}
        for k, e in sub.d.items():
            acc.d[(name,) + k] = e
    scan_native(acc, os.path.join(SCR, "strings"), native)

    comps = defaultdict(lambda: {"endpoints": []})
    for key, e in sorted(acc.d.items(), key=lambda kv: -kv[1]["count"]):
        if len(key) == 4:
            src, comp, kind, val = key
        else:
            src = "native"; comp, kind, val = key
        entry = {"kind": kind, "value": val, "source_app": src, "occurrences": e["count"], "refs": e["refs"],
                 "ports": sorted(e["ports"]), "url_samples": sorted(e["urls"])[:15]}
        if kind == "ip":
            entry["scope"] = ip_scope(val)
        comps[comp]["endpoints"].append(entry)
    for c in [x[0] for x in COMPONENTS] + ["other"]:
        comps[c]  # ensure present -> empty class visible
    for c, v in comps.items():
        v["outcome"] = "ok" if v["endpoints"] else "empty"
        v["host_count"] = sum(1 for x in v["endpoints"] if x["kind"] == "host")
        v["ip_count"] = sum(1 for x in v["endpoints"] if x["kind"] == "ip")

    out = {"generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "plan": "cloud/dependency-recon", "tasks": ["1.1", "1.2", "1.3", "1.5"],
           "inputs": {"apk_sha256": hashlib.sha256(open(APK, "rb").read()).hexdigest(),
                      "vendor_apks": {os.path.basename(p): hashlib.sha256(open(p, "rb").read()).hexdigest()
                                      for p in sorted(glob.glob(os.path.join(VEND, "*")))}},
           "scrub_policy": "query strings dropped; opaque segments >=24 chars masked; SDK/manifest values only in work/recon/secret/sdk-params.json",
           "apps": apps, "manifest_meta_keys": meta, "native": native, "components": comps}
    json.dump(out, open(os.path.join(OUT, "static-endpoints.json"), "w"), indent=1, sort_keys=False, default=list)
    sp = os.path.join(SECRET, "sdk-params.json")
    json.dump(secret_vals, open(sp, "w"), indent=1)
    os.chmod(sp, 0o600)
    lv = os.path.join(SECRET, "leak-values-static.txt")  # manifest/SDK values for RECON_SECRET_LEAK_GUARD
    with open(lv, "w") as f:
        f.write("\n".join(sorted({str(v["value"]) for v in secret_vals
                                  if v.get("value") and len(str(v["value"])) >= 8 and not str(v["value"]).startswith("@")})) + "\n")
    os.chmod(lv, 0o600)
    print(json.dumps({c: (v["host_count"], v["ip_count"]) for c, v in comps.items()}))


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:  # noqa
        print(f"aggregate failed: {ex!r}", file=sys.stderr); sys.exit(1)
