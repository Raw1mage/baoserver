"""check_vectors.py — cloud/server-replica task 3.1: run TV-1..TV-9 (plans/cloud_server-replica/test-vectors.json)
against a freshly started local replica (test range, 127.0.0.1 only). Host-side only: no emulator, no device.
Expected bodies are subset matches; a string "<...>" matches any non-empty value, "<echo>" must equal the sid,
and ":812N" ports are rebased to the test base. Schemas are checked with a minimal type/required/enum validator.
Usage: check_vectors.py [--base-port 18120] [--out work/replica/emu/vectors-receipt.json]
Exit: 0 all pass | 1 any fail
"""
import argparse, ctypes, ctypes.util, gzip, json, math, os, re, socket, ssl, struct, subprocess, sys, time, urllib.parse, urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCR = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "scratch", "baobao-replica")
ap = argparse.ArgumentParser()
ap.add_argument("--base-port", type=int, default=18120)
ap.add_argument("--out", default=os.path.join(REPO, "work/replica/emu/vectors-receipt.json"))
ap.add_argument("--mux-port", type=int, help="R1 single-port mode (DD-16): every vector goes to this port; TLS "
                "hosts (jp-ovs, jp-xiaobaoapispeaker, jp-passport, jp-h2asr) use SNI and verify against --ca")
ap.add_argument("--direct", action="store_true", help="LXC direct mode: 443 (front/h2asr TLS), 8888 (passport TLS), "
                "8003 (h2tts plain), 80 (ota/media plain); verifies TLS against --ca")
ap.add_argument("--target", default="127.0.0.1", help="target host for TCP connections")
ap.add_argument("--no-spawn", action="store_true", help="test an already-running replica instead of spawning main.py")
ap.add_argument("--server", choices=["replica", "baoserver"], default="replica", help="which server to spawn when --no-spawn is not set")
ap.add_argument("--agent", default=None, help="override baoserver --agent adapter when spawning or filtering agent-specific vectors")
ap.add_argument("--ca"); ap.add_argument("--tls-cert"); ap.add_argument("--tls-key")
ap.add_argument("--media-host", default="192.168.50.10")
a = ap.parse_args()
B = a.base_port
MUX = a.mux_port
DIRECT = a.direct
TGT = a.target
TLS_HOSTS = {"jp-ovs.ainirobot.com", "jp-xiaobaoapispeaker.ainirobot.com", "jp-passport.ainirobot.com"}
DIRECT_PORT = {
    "jp-ovs.ainirobot.com": 443,
    "jp-xiaobaoapispeaker.ainirobot.com": 443,
    "jp-h2asr.ainirobot.com": 443,
    "jp-passport.ainirobot.com": 8888,
    "jp-h2tts.ainirobot.com": 8003,
    "xb.asr.ainirobot.com": 8003,
    "jp-api.update.ainirobot.com": 80,
}


def vctx(alpn):
    c = ssl.create_default_context(cafile=a.ca)
    c.set_alpn_protocols(alpn)
    return c
TV = json.load(open(os.path.join(REPO, "plans/cloud_server-replica/test-vectors.json")))


def rebase(s):
    if MUX or DIRECT:  # device-side media URL: http://<front>/ainirobot/... (portproxy or direct :80)
        s = re.sub(r"<replica-host>:8125", a.media_host, s)
    return re.sub(r":812([0-7])\b", lambda m: ":%d" % (B + int(m.group(1))), s)


def verify_kratos_opus(blob):
    """Mirror SpeechCodec.decodeOPUS (libKratosCodec.so 0x2cd6c) + TTSPlayer bounds (c.java:63-94)."""
    errs = []
    if len(blob) < 5:
        return ["kratos_opus: len %d < 5 (decodeOPUS=-1)" % len(blob)]
    if blob[:4] != b"\x44\x00\x00\x00":
        return ["kratos_opus: bad header %r != 44000000 (decodeOPUS=-2)" % blob[:4].hex()]
    path = ctypes.util.find_library("opus")
    if not path:
        return ["kratos_opus: libopus not found"]
    lib = ctypes.CDLL(path)
    lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    lib.opus_decoder_create.restype = ctypes.c_void_p
    lib.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32,
                                ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
    lib.opus_decode.restype = ctypes.c_int
    lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
    err = ctypes.c_int(0)
    dec = lib.opus_decoder_create(16000, 1, ctypes.byref(err))
    if not dec or err.value != 0:
        return ["kratos_opus: opus_decoder_create err=%d" % err.value]
    pcm_buf = (ctypes.c_int16 * 5760)()
    off, frames, tot_samples, tot_sq, peak = 4, 0, 0, 0.0, 0
    try:
        while len(blob) - off >= 4:
            if len(blob) - off < 8:
                errs.append("kratos_opus: truncated frame header at %d" % off)
                break
            plen, rng = struct.unpack_from(">II", blob, off)
            if not (1 <= plen <= 320):
                errs.append("kratos_opus: frame %d plen=%d outside 1..320 stack limit" % (frames, plen))
                break
            if off + 8 + plen > len(blob):
                errs.append("kratos_opus: frame %d truncated (%d > %d)" % (frames, off + 8 + plen, len(blob)))
                break
            ns = lib.opus_decode(dec, blob[off + 8:off + 8 + plen], plen, pcm_buf, 5760, 0)
            if ns <= 0:
                errs.append("kratos_opus: frame %d opus_decode=%d" % (frames, ns))
                break
            for j in range(ns):
                v = pcm_buf[j]
                tot_sq += v * v
                if abs(v) > peak:
                    peak = abs(v)
            tot_samples += ns
            frames += 1
            off += 8 + plen
    finally:
        lib.opus_decoder_destroy(dec)
    if off != len(blob):
        errs.append("kratos_opus: unconsumed tail (%d != %d)" % (off, len(blob)))
    if frames == 0 or tot_samples <= 0:
        errs.append("kratos_opus: decodedDataLength <= 0")
    if tot_samples > len(blob) * 16:
        errs.append("kratos_opus: samples %d > maxOutSamples %d" % (tot_samples, len(blob) * 16))
    if tot_samples > max(320000, len(blob) * 8):
        errs.append("kratos_opus: samples %d > sArr %d" % (tot_samples, max(320000, len(blob) * 8)))
    rms = math.sqrt(tot_sq / tot_samples) if tot_samples else 0.0
    if rms < 100.0 or peak == 0:
        errs.append("kratos_opus: silent decoded PCM (rms=%.2f peak=%d)" % (rms, peak))
    return errs


def match(exp, got, sid, path="$"):
    errs = []
    if isinstance(exp, dict):
        if not isinstance(got, dict):
            return ["%s: want object" % path]
        for k, v in exp.items():
            if k not in got:
                errs.append("%s.%s: missing" % (path, k))
            else:
                errs += match(v, got[k], sid, path + "." + k)
    elif isinstance(exp, list):
        if not isinstance(got, list) or len(got) < len(exp):
            return ["%s: want list>=%d" % (path, len(exp))]
        for i, v in enumerate(exp):
            errs += match(v, got[i], sid, "%s[%d]" % (path, i))
    elif isinstance(exp, str):
        e = rebase(exp)
        if e == "<echo>":
            ok = got == sid
        elif "<" in e:
            rx = "^" + re.sub(r"<[^>]*>", ".+", re.escape(e)) + "$"  # re.escape keeps < > literal (py3.7+)
            ok = isinstance(got, str) and re.match(rx, got) is not None
        else:
            ok = got == e
        if not ok:
            errs.append("%s: want %r got %r" % (path, e, got))
    elif exp != got:
        errs.append("%s: want %r got %r" % (path, exp, got))
    return errs


def load_schema(ref):
    p, _, frag = ref.partition("#")
    s = json.load(open(os.path.join(REPO, p)))
    for part in [x for x in frag.split("/") if x]:
        s = s[part]
    return s


TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}


def validate(s, v, path="$"):
    errs = []
    t = s.get("type")
    if isinstance(t, list):
        ok_t = any(
            (v is None if x == "null" else (isinstance(v, TYPES.get(x, object)) and not (x in ("integer", "number") and isinstance(v, bool))))
            for x in t
        )
        if not ok_t:
            return ["%s: type %s" % (path, t)]
    elif t:
        if t == "null":
            if v is not None:
                return ["%s: type null" % path]
        elif not isinstance(v, TYPES.get(t, object)) or (t in ("integer", "number") and isinstance(v, bool)):
            return ["%s: type %s" % (path, t)]
    if "const" in s and v != s["const"]:
        errs.append("%s: const" % path)
    if "enum" in s and v not in s["enum"]:
        errs.append("%s: enum" % path)
    if isinstance(v, dict):
        errs += ["%s.%s: required" % (path, k) for k in s.get("required", []) if k not in v]
        for k, sub in s.get("properties", {}).items():
            if k in v and isinstance(sub, dict):
                errs += validate(sub, v[k], path + "." + k)
    return errs


def http(method, role_off, host, path, form=None, query=None, alpn_offer=None):
    if MUX or DIRECT:
        import http.client
        port = MUX if MUX else DIRECT_PORT[host]
        p = path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        c = http.client.HTTPConnection(host, port, timeout=10)
        raw = socket.create_connection((TGT, port), timeout=10)
        negotiated_alpn = None
        if host in TLS_HOSTS:
            c.sock = vctx(alpn_offer or ["http/1.1"]).wrap_socket(raw, server_hostname=host)
            negotiated_alpn = c.sock.selected_alpn_protocol()
        else:
            c.sock = raw
        hd = {"Host": host}
        if data is not None:
            hd["Content-Type"] = "application/x-www-form-urlencoded"
        c.request(method, p, body=data, headers=hd)
        r = c.getresponse()
        out = (r.status, r.getheader("Content-Type", ""), r.read(), negotiated_alpn)
        c.close()
        return out
    url = "http://127.0.0.1:%d%s" % (B + role_off, path)
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Host": host})
    if data is not None:
        r.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read(), None
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read(), None


_SAMPLE_KRATOS_OPUS = None


def _get_sample_kratos_opus():
    """Load deterministic Kratos-framed 16 kHz mono Opus fixture ('音量调到五' -> '音量调到5。') for TV-2/TV-10."""
    global _SAMPLE_KRATOS_OPUS
    if _SAMPLE_KRATOS_OPUS is not None:
        return _SAMPLE_KRATOS_OPUS
    fix_path = os.path.join(REPO, "work", "replica", "fixtures", "asr-vol5.kratos.opus")
    _SAMPLE_KRATOS_OPUS = open(fix_path, "rb").read()
    return _SAMPLE_KRATOS_OPUS


def h2asr_session(sid, duplex=False):
    """One h2 stream: two framed packets (idx 1, then idx -2 last) carrying real Kratos Opus speech."""
    import h2.connection, h2.config, h2.events, struct
    def pkt(hdr, audio):
        gz = bytearray(gzip.compress(json.dumps(hdr).encode()))
        gz[0:2] = b"u{"
        return (b"\r\n--DD**ASR**LIB\r\n" + bytes(gz) + b"\r\n--DD**ASR**LIB\r\n" + audio + b"\r\n--DD**ASR**LIB--\r\n")
    blob = _get_sample_kratos_opus()
    split_at = len(blob) // 2
    p1 = pkt({"sid": sid, "idx": 1, "protocol": "309"}, blob[:split_at])
    p2 = pkt({"sid": sid, "idx": -2, "protocol": "309"}, blob[split_at:])
    if MUX or DIRECT:
        ctx = vctx(["h2"])
    else:
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        ctx.set_alpn_protocols(["h2"])
    h2_port = MUX or (443 if DIRECT else B + 4)
    s = ctx.wrap_socket(socket.create_connection((TGT, h2_port), timeout=5),
                        server_hostname="jp-h2asr.ainirobot.com")
    c = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding="utf-8"))
    c.initiate_connection()
    c.send_headers(1, [(":method", "POST"), (":path", "/streaming-asr"), (":scheme", "https"),
                       (":authority", "jp-h2asr.ainirobot.com")])
    if duplex:
        s.sendall(c.data_to_send())
        resp_headers = None
        while resp_headers is None:
            d = s.recv(65535)
            if not d:
                raise RuntimeError("EOF before response headers")
            for ev in c.receive_data(d):
                if isinstance(ev, h2.events.ResponseReceived):
                    resp_headers = dict(ev.headers)
                elif isinstance(ev, h2.events.StreamEnded):
                    raise RuntimeError("StreamEnded before client sent audio")
            out_ctrl = c.data_to_send()
            if out_ctrl:
                s.sendall(out_ctrl)
        assert resp_headers.get(":status") == "200", "want :status 200 got %r" % (resp_headers,)
        # Send 4B BE length-prefixed packets WITHOUT end_stream=True (simulating AsrClient::Send)
        c.send_data(1, struct.pack(">I", len(p1)) + p1, end_stream=False)
        s.sendall(c.data_to_send())
        time.sleep(0.05)
        c.send_data(1, struct.pack(">I", len(p2)) + p2, end_stream=False)
        s.sendall(c.data_to_send())
    else:
        c.send_data(1, p1 + p2, end_stream=True)
        s.sendall(c.data_to_send())
    out, done = b"", False
    while not done:
        d = s.recv(65535)
        if not d:
            break
        for ev in c.receive_data(d):
            if isinstance(ev, h2.events.DataReceived):
                out += ev.data; c.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
            elif isinstance(ev, h2.events.StreamEnded):
                done = True
        out_ctrl = c.data_to_send()
        if out_ctrl:
            s.sendall(out_ctrl)
    if duplex:
        assert done, "server did not end stream on idx<=0 before client END_STREAM"
        c.end_stream(1)
        s.sendall(c.data_to_send())
    s.close()
    return json.loads(out)


def h2asr_replay(capture_rel, max_reply_s=2.0):
    """Replay a captured secret/raw h2asr 309 connection (4B length-prefixed, NUL-terminated u{ gzip, string idx, no END_STREAM)."""
    import h2.connection, h2.config, h2.events, struct
    cap_path = os.path.join(REPO, capture_rel)
    if not os.path.isfile(cap_path):
        raise FileNotFoundError("capture_file missing: %s" % capture_rel)
    raw = open(cap_path, "rb").read()
    srv = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding="utf-8"))
    srv.initiate_connection()
    buf = b"".join(ev.data for ev in srv.receive_data(raw) if isinstance(ev, h2.events.DataReceived))
    chunks, pos = [], 0
    while pos + 4 <= len(buf):
        n = struct.unpack_from(">I", buf, pos)[0]
        assert 0 < n <= 16 * 1024 * 1024 and pos + 4 + n <= len(buf), "bad frame len at %d" % pos
        chunks.append(buf[pos:pos + 4 + n])
        pos += 4 + n
    assert pos == len(buf) and len(chunks) >= 2, "incomplete captured frames"

    def parse_hdr(chunk):
        part = chunk[4:].split(b"\r\n--DD**ASR**LIB")[1]
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part[:2] == b"u{":
            part = b"\x1f\x8b" + part[2:]
        return json.loads(gzip.decompress(part).rstrip(b"\x00 \t\r\n"))

    first_hdr = parse_hdr(chunks[0])
    last_hdr = parse_hdr(chunks[-1])
    sid = str(first_hdr["sid"])
    assert isinstance(last_hdr.get("idx"), str) and int(last_hdr["idx"]) <= 0, "last frame idx not negative string"
    if MUX or DIRECT:
        ctx = vctx(["h2"])
    else:
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        ctx.set_alpn_protocols(["h2"])
    h2_port = MUX or (443 if DIRECT else B + 4)
    s = ctx.wrap_socket(socket.create_connection((TGT, h2_port), timeout=5),
                        server_hostname="jp-h2asr.ainirobot.com")
    c = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding="utf-8"))
    c.initiate_connection()
    c.send_headers(1, [(":method", "POST"), (":path", "/streaming-asr"), (":scheme", "https"),
                       (":authority", "jp-h2asr.ainirobot.com")])
    s.sendall(c.data_to_send())
    resp_headers = None
    while resp_headers is None:
        d = s.recv(65535)
        if not d:
            raise RuntimeError("EOF before response headers")
        for ev in c.receive_data(d):
            if isinstance(ev, h2.events.ResponseReceived):
                resp_headers = dict(ev.headers)
            elif isinstance(ev, h2.events.StreamEnded):
                raise RuntimeError("StreamEnded before audio")
        out_ctrl = c.data_to_send()
        if out_ctrl:
            s.sendall(out_ctrl)
    assert resp_headers.get(":status") == "200", "want :status 200 got %r" % (resp_headers,)
    for ch in chunks[:-1]:
        c.send_data(1, ch, end_stream=False)
        s.sendall(c.data_to_send())
    t0 = time.monotonic()
    c.send_data(1, chunks[-1], end_stream=False)  # NO END_STREAM
    s.sendall(c.data_to_send())
    s.settimeout(max_reply_s)
    out, done = b"", False
    while not done:
        d = s.recv(65535)
        if not d:
            break
        for ev in c.receive_data(d):
            if isinstance(ev, h2.events.DataReceived):
                out += ev.data; c.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
            elif isinstance(ev, h2.events.StreamEnded):
                done = True
        out_ctrl = c.data_to_send()
        if out_ctrl:
            s.sendall(out_ctrl)
    dt = time.monotonic() - t0
    assert done, "server did not finish stream within %.2fs without END_STREAM" % max_reply_s
    assert dt <= max_reply_s, "reply took %.3fs > %.2fs" % (dt, max_reply_s)
    c.end_stream(1)
    s.sendall(c.data_to_send())
    s.close()
    return json.loads(out), sid


def _spawn_server(agent_override=None):
    logp = os.path.join(SCR, "vectors-replica.jsonl")
    if a.server == "baoserver":
        cmd = [sys.executable, "-m", "baoserver", "--config", os.path.join(REPO, "baoserver/config/example.toml"), "--log", logp]
        if MUX:
            cmd += ["--mux-port", str(MUX), "--bind", "0.0.0.0", "--media-host", a.media_host]
        else:
            cmd += ["--base-port", str(B)]
        if a.tls_cert and a.tls_key:
            cmd += ["--tls-cert", a.tls_cert, "--tls-key", a.tls_key]
        eff_agent = agent_override if agent_override is not None else a.agent
        if eff_agent:
            cmd += ["--agent", eff_agent]
        if agent_override is not None:
            cmd += ["--health-port", "0"]
        return subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if MUX:
        logp = os.path.join(SCR, "vectors-mux-replica.jsonl")
        argv = ["--mux-port", str(MUX), "--bind", "0.0.0.0", "--media-host", a.media_host,
                "--tls-cert", a.tls_cert, "--tls-key", a.tls_key]
    else:
        cert = os.path.join(SCR, "certs", "h2asr.crt")
        if not os.path.exists(cert):
            sys.exit("h2asr cert missing (%s): run scripts/replica/run-m1.sh once" % cert)
        argv = ["--base-port", str(B), "--media-host", "127.0.0.1", "--h2-cert", cert,
                "--h2-key", os.path.join(SCR, "certs", "h2asr.key")]
    return subprocess.Popen([sys.executable, os.path.join(REPO, "server/replica/main.py"), "--log", logp] + argv,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _run_vector(tv):
    i, exp = tv["input"], tv["expected"]
    ep = i["endpoint"]
    sid = (i.get("form") or {}).get("sid", "")
    errs, got = [], None
    try:
        if ep.startswith("h2asr"):
            if ep.startswith("h2asr-replay"):
                got, sid = h2asr_replay(i["capture_file"], float(i.get("max_reply_s", 2.0)))
            else:
                duplex = ep.startswith("h2asr-duplex")
                sid = "tv10-sid" if duplex else "tv2-sid"
                got = h2asr_session(sid, duplex=duplex)
            errs += match({k: v for k, v in exp["body"].items() if k != "asr_content"}, got, sid)
            res = got.get("asr_content", {})
            errs += match({"nbest": exp["body"]["asr_content"]["nbest"]}, res, sid)
            errs += match(json.loads(exp["body"]["asr_content"]["resource"]), json.loads(res.get("resource", "{}")),
                          sid, "$.asr_content.resource")
            # Static Java-bean numeric field guard: ASRParam / TTSParam / IntentProtocol / AnswerBean
            bean_numeric = [
                (got.get("asr_param") or {}, ("decoder_time_cost", "idx", "end_flag", "time_cost", "status",
                                              "err_no", "tts_time_cost", "cpid", "dialog_time_cost"), "$.asr_param"),
                (got.get("tts_param") or {}, ("tts_idx", "tts_percent", "err_no"), "$.tts_param"),
            ]
            if res.get("resource"):
                ip_obj = json.loads(res["resource"])
                bean_numeric.append((ip_obj, ("is_middle_result", "is_timeout", "alarmId"), "$.asr_content.resource"))
                if isinstance(ip_obj.get("answer"), dict):
                    bean_numeric.append((ip_obj["answer"], ("audio_type", "flagForcePlayResType"), "$.asr_content.resource.answer"))
            for obj, keys, jpath in bean_numeric:
                for k in keys:
                    if k in obj and (obj[k] == "" or isinstance(obj[k], bool) or not isinstance(obj[k], (int, float))):
                        errs.append("%s.%s: want numeric (not %r)" % (jpath, k, obj[k]))
            errs += validate(load_schema(exp["schema"] + "#/$defs/result") if "$defs" in json.load(
                open(os.path.join(REPO, exp["schema"]))) and "result" in json.load(
                open(os.path.join(REPO, exp["schema"])))["$defs"] else {}, got)
        else:
            method, host, path = ep.split()[0], ep.split()[1].split(":")[0] + ".ainirobot.com", ep.split()[2]
            off = {"jp-ovs": 0, "jp-xiaobaoapispeaker": 0, "jp-passport": 1, "jp-h2tts": 2, "jp-api.update": 3}[ep.split()[1].split(":")[0]]

            def _prep_form(raw_form):
                if method != "POST":
                    return None
                fm = {k: v for k, v in (raw_form or {}).items()}
                if "tex_repeat" in fm:
                    spec = fm.pop("tex_repeat")
                    fm["tex"] = str(spec["char"]) * int(spec["count"])
                elif "tex" in fm:
                    fm["tex"] = urllib.parse.unquote(fm["tex"])
                return fm

            def _check_one_http(step_form, step_exp, step_query=None, step_alpn=None, label=""):
                step_errs = []
                st, ct, raw, alpn = http(method, off, host, path, step_form, step_query, step_alpn)
                if st != step_exp.get("http", 200):
                    step_errs.append("%shttp %s" % (label, st))
                if "alpn" in step_exp and alpn != step_exp["alpn"]:
                    step_errs.append("%salpn want %r got %r" % (label, step_exp["alpn"], alpn))
                if "parts" in step_exp:
                    if "application/json" in ct:
                        step_errs.append("%scontent-type is json" % label)
                    sep = b"----BD**TTS++LIB"
                    parts = raw.split(sep)
                    if len(parts) != 4 or parts[0] != b"" or parts[3] != b"":
                        step_errs.append("%sbad multipart framing (parts=%d)" % (label, len(parts)))
                    else:
                        got = {"content_type": ct, "parts": len(parts), "json": json.loads(parts[1]), "audio_bytes": len(parts[2])}
                        step_errs += match(step_exp["parts"][0]["json"], got["json"], sid, "$" if not label else "$" + label)
                        if got["audio_bytes"] == 0:
                            step_errs.append("%sno audio" % label)
                        elif (step_form or {}).get("aue") == "2":
                            step_errs += verify_kratos_opus(parts[2])
                else:
                    if step_exp.get("content_type") == "application/json" and "application/json" not in ct:
                        step_errs.append("%swant application/json content-type, got %r" % (label, ct))
                    got = json.loads(raw)
                    step_errs += match(step_exp["body"], got, sid, "$" if not label else "$" + label)
                    if step_exp.get("schema"):
                        step_errs += validate(load_schema(step_exp["schema"]), got)
                return step_errs

            if "steps" in i:
                for s_idx, step in enumerate(i["steps"], 1):
                    s_form = _prep_form(step.get("form"))
                    errs += _check_one_http(s_form, step["expected"], step.get("query"), step.get("tls_alpn_offer"), label="step%d:" % s_idx)
            else:
                form = _prep_form(i.get("form"))
                errs += _check_one_http(form, exp, i.get("query"), i.get("tls_alpn_offer"))
    except Exception as e:
        errs.append("%s: %s" % (type(e).__name__, str(e)[:160]))
    return {"id": tv["id"], "endpoint": ep, "pass": not errs, "errors": errs}


proc = None
if not a.no_spawn:
    proc = _spawn_server()
results = []
try:
    if proc:
        time.sleep(3.5)
    deferred_by_agent = {}
    for tv in TV:
        if tv.get("mux_only") and not (MUX or DIRECT):
            continue
        if tv.get("baoserver_only") and not a.no_spawn and a.server != "baoserver":
            continue
        req_agent = tv.get("agent")
        if req_agent:
            if a.no_spawn:
                if a.agent != req_agent:
                    continue
            elif a.server == "baoserver" and a.agent is None:
                deferred_by_agent.setdefault(req_agent, []).append(tv)
                continue
            elif a.agent != req_agent:
                continue
        results.append(_run_vector(tv))

    for req_agent, tv_list in deferred_by_agent.items():
        if proc:
            proc.terminate(); proc.wait(5)
            proc = None
        proc = _spawn_server(agent_override=req_agent)
        time.sleep(3.5)
        for tv in tv_list:
            results.append(_run_vector(tv))
finally:
    if proc:
        proc.terminate(); proc.wait(5)
rec = {"plan": "cloud/server-replica", "task": "3.1", "base_port": B, "mux_port": MUX,
       "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
       "passed": sum(r["pass"] for r in results), "total": len(results),
       "outcome": "ok" if results and all(r["pass"] for r in results) else "failed", "results": results}
os.makedirs(os.path.dirname(a.out), exist_ok=True)
json.dump(rec, open(a.out, "w"), indent=1, ensure_ascii=False)
for r in results:
    print(r["id"], "PASS" if r["pass"] else "FAIL", "; ".join(r["errors"])[:300])
print("%d/%d" % (rec["passed"], rec["total"]))
sys.exit(0 if rec["outcome"] == "ok" else 1)
