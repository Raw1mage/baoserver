"""A4 h2asr stub (cloud/server-replica task 2.6), jp-h2asr /streaming-asr.

Payload framing per protocol-notes §5 (StreamingQnet.java:469-529) & native libclient/libqnet-arm:
  * Live client (AsrClient::Send in libclient.so) prepends 4-byte big-endian uint32 length before
    each packet; raw multipart (TV-2) has no length prefix.
  * Each packet is:
      \\r\\n--DD**ASR**LIB\\r\\n + header + \\r\\n--DD**ASR**LIB\\r\\n + audio + \\r\\n--DD**ASR**LIB--\\r\\n
  * header = gzip(JSON) whose first two bytes were overwritten with 0x75 0x7b ("u{"); restore 1f 8b to inflate.
  * End-of-audio: StreamEnded OR packet header with idx <= 0 or silence_end == 1 (QnetSendDataAndClose does
    not close the HTTP/2 stream before receiving the final result).
  * Full-duplex HTTP/2: Go net/http.(*Client).Do blocks waiting for :status 200 headers before QnetConnect
    returns true, so serve_conn sends response headers immediately on RequestReceived (end_stream=False).
"""
import ctypes, ctypes.util, gzip, json, math, os, ssl, socket, struct, threading, time
from collections import Counter
import front, nlu
from agent_hook import utterance

BOUND = b"--DD**ASR**LIB"
PKT_END = b"\r\n--DD**ASR**LIB--\r\n"
MIN_AUDIO_BYTES = int(os.environ.get("REPLICA_ASR_MIN_BYTES", "640"))
MIN_OPUS_RMS = float(os.environ.get("REPLICA_ASR_MIN_RMS", "30.0"))
_LIBOPUS = None
_LIBOPUS_LOCK = threading.Lock()


def _parse_idx(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return int(v.strip())
        except ValueError:
            return None
    return None


def parse_packets(body, include_audio=False):
    """-> list of {header: dict|None, header_err, audio_len[, audio]}. Tolerant: unknown layouts give []."""
    out = []
    parts = body.split(b"\r\n" + BOUND)
    i = 1
    while i + 1 < len(parts):
        h, a = parts[i], parts[i + 1]
        if h.startswith(b"--"):
            i += 1
            continue
        h = h[2:] if h.startswith(b"\r\n") else h
        a = a[2:] if a.startswith(b"\r\n") else a
        rec = {"header": None, "header_err": None, "audio_len": len(a)}
        if include_audio:
            rec["audio"] = a
        try:
            raw = h
            if raw[:2] == b"u{":
                raw = b"\x1f\x8b" + raw[2:]
            rec["header"] = json.loads(gzip.decompress(raw).rstrip(b"\x00 \t\r\n"))
        except Exception as e:
            try:
                rec["header"] = json.loads(h.rstrip(b"\x00 \t\r\n"))
            except Exception:
                rec["header_err"] = type(e).__name__
        out.append(rec)
        i += 2
    return out


def _drain_frames(buf):
    """Incrementally pop complete packets from `buf` (4B BE length-prefixed OR raw DD**ASR**LIB--\\r\\n).
    Returns (list_of_packet_bytes, remaining_buf)."""
    frames = []
    while buf:
        if len(buf) >= 22 and buf[4:20] == b"\r\n" + BOUND:
            n = struct.unpack_from(">I", buf, 0)[0]
            if 0 < n <= 16 * 1024 * 1024 and len(buf) >= 4 + n:
                frames.append(buf[4:4 + n])
                buf = buf[4 + n:]
                continue
            break
        if buf.startswith(b"\r\n" + BOUND):
            end = buf.find(PKT_END)
            if end != -1:
                cut = end + len(PKT_END)
                frames.append(buf[:cut])
                buf = buf[cut:]
                continue
            break
        pos = buf.find(b"\r\n" + BOUND)
        if pos == -1:
            break
        if pos >= 4:
            n = struct.unpack_from(">I", buf, pos - 4)[0]
            if 0 < n <= 16 * 1024 * 1024 and pos - 4 + 4 + n <= len(buf) and buf[pos - 4 + 4:pos + 16].startswith(b"\r\n" + BOUND):
                frames.append(buf[pos:pos + n])
                buf = buf[pos + n:]
                continue
        end = buf.find(PKT_END, pos)
        if end != -1:
            cut = end + len(PKT_END)
            frames.append(buf[pos:cut])
            buf = buf[cut:]
            continue
        break
    return frames, buf


def _audio_stats(audio):
    n = len(audio)
    if n == 0:
        return {"audio_bytes": 0, "audio_nonzero_bytes": 0, "audio_unique_bytes": 0, "audio_entropy_bpb": 0.0}
    cnt = Counter(audio)
    ent = -sum((c / n) * math.log2(c / n) for c in cnt.values())
    return {"audio_bytes": n, "audio_nonzero_bytes": n - cnt.get(0, 0),
            "audio_unique_bytes": len(cnt), "audio_entropy_bpb": round(ent, 3)}


def _get_libopus():
    global _LIBOPUS
    if _LIBOPUS is not None:
        return _LIBOPUS
    with _LIBOPUS_LOCK:
        if _LIBOPUS is None:
            path = ctypes.util.find_library("opus")
            if path:
                lib = ctypes.CDLL(path)
                lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
                lib.opus_decoder_create.restype = ctypes.c_void_p
                lib.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32,
                                            ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
                lib.opus_decode.restype = ctypes.c_int
                lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
                _LIBOPUS = lib
            else:
                _LIBOPUS = False
    return _LIBOPUS


def _decode_opus_rms(audio):
    """Decode device 4B-hdr + (>II plen, rng + Opus packet) frames at 16 kHz mono; return dict or None."""
    lib = _get_libopus()
    if not lib or len(audio) < 12:
        return None
    plen0, _ = struct.unpack_from(">II", audio, 4)
    if not (1 <= plen0 <= 1500 and 12 + plen0 <= len(audio)):
        return None
    err = ctypes.c_int(0)
    dec = lib.opus_decoder_create(16000, 1, ctypes.byref(err))
    if not dec or err.value != 0:
        return None
    pcm_buf = (ctypes.c_int16 * 5760)()
    tot_sq, tot_n, peak, ok_frames, max_frm_rms = 0.0, 0, 0, 0, 0.0
    off = 4
    try:
        while off + 8 <= len(audio):
            plen, _ = struct.unpack_from(">II", audio, off)
            if not (1 <= plen <= 1500 and off + 8 + plen <= len(audio)):
                break
            n = lib.opus_decode(dec, audio[off + 8:off + 8 + plen], plen, pcm_buf, 5760, 0)
            if n > 0:
                ok_frames += 1
                fsq = 0.0
                for j in range(n):
                    v = pcm_buf[j]
                    fsq += v * v
                    av = abs(v)
                    if av > peak:
                        peak = av
                tot_sq += fsq
                tot_n += n
                frm_rms = math.sqrt(fsq / n)
                if frm_rms > max_frm_rms:
                    max_frm_rms = frm_rms
            off += 8 + plen
    finally:
        lib.opus_decoder_destroy(dec)
    if ok_frames == 0 or tot_n == 0:
        return None
    return {
        "codec": "opus_16k_mono",
        "opus_frames": ok_frames,
        "opus_samples": tot_n,
        "audio_duration_s": round(tot_n / 16000.0, 3),
        "audio_rms": round(math.sqrt(tot_sq / tot_n), 1),
        "audio_max_frame_rms": round(max_frm_rms, 1),
        "audio_peak": peak,
    }


def result_json(sid, ip, nbest_text):
    return {"asr_param": {"sid": sid, "pkg_type": "resource", "idx": -1, "err_no": 0, "end_flag": 1, "cpid": 0,
                          "status": 3, "single_round_sn": "", "single_round_end_flag": 1},
            "asr_content": {"nbest": [nbest_text] if nbest_text else [],
                            "resource": json.dumps(ip, ensure_ascii=False) if ip else "", "backend": ""}}


def respond_packets(pk, backend=None, min_bytes=MIN_AUDIO_BYTES, min_rms=MIN_OPUS_RMS):
    """-> (result dict, scrubbed summary)."""
    hdr = next((p["header"] for p in pk if isinstance(p.get("header"), dict)), {}) or {}
    sid = str(hdr.get("sid") or "")
    ptc = str(hdr.get("protocol") or hdr.get("ptc") or "")
    hdr_pks = [p for p in pk if isinstance(p.get("header"), dict)]
    idxs = [_parse_idx(p["header"].get("idx")) for p in hdr_pks]
    has_end_marker = any(
        (idx is not None and idx <= 0) or p["header"].get("silence_end") == 1
        for p, idx in zip(hdr_pks, idxs)
    )
    audio = b"".join(p.get("audio") or b"" for p in pk)
    ast = _audio_stats(audio)
    opus = _decode_opus_rms(audio)
    canned = False
    recognized = False
    asr_meta = {}
    if opus is not None:
        non_silent = ast["audio_bytes"] >= min_bytes and opus["audio_rms"] >= min_rms
        gate_desc = "opus_rms>=%.1f (bytes>=%d)" % (min_rms, min_bytes)
    else:
        non_silent = ast["audio_bytes"] >= min_bytes and ast["audio_nonzero_bytes"] > 0
        gate_desc = "byte_count_fallback (N>=%d, non_opus)" % min_bytes
    if ptc == "200":
        ip, text, rkind = None, "", "wakeup_ack"
    elif non_silent:
        chunks = [p.get("audio") or b"" for p in pk]
        if backend and hasattr(backend, "recognize_with_meta"):
            text, asr_meta = backend.recognize_with_meta(chunks, hdr)
        elif backend:
            text = backend.recognize(chunks, hdr)
            asr_meta = {"recognized": False, "canned_asr": bool(text), "asr_engine": "canned"}
        else:
            text = None
        recognized = bool(asr_meta.get("recognized"))
        canned = bool(asr_meta.get("canned_asr"))
        if text:
            reply = nlu.HOOK.handle(utterance(sid, "asr", text))
            ip = nlu.build_intent_protocol(reply, sid, text)
            rkind = reply.get("kind")
        else:
            ip, text, rkind = None, "", "unrecognized"
    else:
        ip, text, rkind = None, "", "insufficient_audio"
    cmd_val = ((ip.get("slots") or {}).get("command_value") or [{}])[0].get("value") if ip else None
    summary = {"packets": len(pk), "ptc": ptc or None, "sid_present": bool(sid),
               "header_keys": sorted({k for p in hdr_pks for k in p["header"]}),
               "idx": idxs[:50], "end_marker": has_end_marker,
               "audio_lens": [p["audio_len"] for p in pk][:50],
               "header_errors": sorted({p["header_err"] for p in pk if p["header_err"]}),
               "reply_kind": rkind, "canned_asr": canned,
               "canned_value": cmd_val if canned else None,
               "command_value": cmd_val,
               "recognized": recognized,
               "asr_engine": asr_meta.get("asr_engine"),
               "asr_ms": asr_meta.get("asr_ms"),
               "asr_text_len": len(text) if text else 0,
               "non_silent": non_silent, "non_silent_gate": gate_desc,
               "codec": "unknown", "audio_rms": None,
               **(opus or {}), **ast}
    return result_json(sid, ip, text if (recognized or canned) else ""), summary


def respond(body, backend=None):
    """-> (result dict, scrubbed summary). sid comes from the first packet header when present."""
    return respond_packets(parse_packets(body, include_audio=True), backend)


PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"


def serve_conn(s, log, backend=None, st=None):
    """Run one HTTP/2 connection on an already TLS-wrapped socket `s` (serve_h2 and the R1 mux share it).
    Full-duplex: sends :status 200 headers immediately on RequestReceived, consumes DataReceived
    incrementally, and answers once when StreamEnded or an end-of-audio marker (idx<=0 / silence_end=1)
    arrives. Does not close `s`."""
    import h2.connection, h2.config, h2.events
    raw_dir = os.environ.get("REPLICA_RAW_DIR")  # untracked secret dir: decrypted client bytes (0600)
    if raw_dir:
        os.makedirs(raw_dir, mode=0o700, exist_ok=True)
    st = st if st is not None else {"tls": True, "alpn": s.selected_alpn_protocol(), "bytes": 0, "preface": None}
    dump = None
    streams = {}
    ts_ms = int(time.time() * 1000)

    def finish_stream(stream_id, trigger):
        ss = streams.get(stream_id)
        if not ss or ss["done"]:
            return
        ss["done"] = True
        pk = ss["packets"]
        tail = b""
        if ss["lp_buf"]:
            tail = ss["lp_buf"]
            ss["lp_buf"] = b""
        elif not pk and ss["raw_buf"]:
            tail = ss["raw_buf"]
        if tail:
            for p in parse_packets(tail, include_audio=True):
                pk.append(p)
                if ss["audio_dump"] and p.get("audio"):
                    ss["audio_dump"].write(p["audio"]); ss["audio_dump"].flush()
        if ss["audio_dump"]:
            ss["audio_dump"].close()
            ss["audio_dump"] = None
        res, summ = respond_packets(pk, backend)
        b = json.dumps(res, ensure_ascii=False).encode("utf-8")
        c.send_data(stream_id, b, end_stream=True)
        hd = ss["headers"]
        log.write({"kind": "replica", "role": "h2asr", "stream_id": stream_id, "trigger": trigger,
                   "authority": hd.get(":authority"), "path": front.clean_path(hd.get(":path")),
                   "header_names": sorted(hd), "resp_bytes": len(b), **summ})

    try:
        if raw_dir:
            p = os.path.join(raw_dir, "h2asr-conn-%d.bin" % ts_ms)
            dump = open(p, "wb"); os.chmod(p, 0o600)
        c = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding="utf-8"))
        c.initiate_connection(); s.sendall(c.data_to_send())
        while True:
            data = s.recv(65535)
            if not data:
                break
            if dump:
                dump.write(data); dump.flush()
            if st["preface"] is None:
                st["preface"] = data.startswith(PREFACE)
            st["bytes"] += len(data)
            for ev in c.receive_data(data):
                if isinstance(ev, h2.events.RequestReceived):
                    adump = None
                    if raw_dir:
                        ap = os.path.join(raw_dir, "h2asr-audio-%d-s%d.bin" % (ts_ms, ev.stream_id))
                        adump = open(ap, "wb"); os.chmod(ap, 0o600)
                    streams[ev.stream_id] = {"headers": dict(ev.headers), "raw_buf": b"", "lp_buf": b"",
                                             "packets": [], "audio_dump": adump, "done": False}
                    c.send_headers(ev.stream_id, [(":status", "200"),
                                                  ("content-type", "application/json; charset=utf-8")],
                                   end_stream=False)
                elif isinstance(ev, h2.events.DataReceived):
                    c.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
                    ss = streams.get(ev.stream_id)
                    if not ss or ss["done"]:
                        continue
                    ss["raw_buf"] += ev.data
                    ss["lp_buf"] += ev.data
                    frames, ss["lp_buf"] = _drain_frames(ss["lp_buf"])
                    for fr in frames:
                        parsed = parse_packets(fr, include_audio=True)
                        for p in parsed:
                            ss["packets"].append(p)
                            if ss["audio_dump"] and p.get("audio"):
                                ss["audio_dump"].write(p["audio"]); ss["audio_dump"].flush()
                            hdr = p.get("header")
                            if isinstance(hdr, dict):
                                idx = _parse_idx(hdr.get("idx"))
                                if (idx is not None and idx <= 0) or hdr.get("silence_end") == 1:
                                    finish_stream(ev.stream_id, "end_marker")
                                    break
                        if ss["done"]:
                            break
                elif isinstance(ev, h2.events.StreamEnded):
                    finish_stream(ev.stream_id, "stream_ended")
                elif isinstance(ev, h2.events.StreamReset):
                    ss = streams.get(ev.stream_id)
                    if ss:
                        ss["done"] = True
                        if ss["audio_dump"]:
                            ss["audio_dump"].close(); ss["audio_dump"] = None
            out = c.data_to_send()
            if out:
                s.sendall(out)
    except Exception as e:
        log.write({"kind": "replica-error", "role": "h2asr", "error": type(e).__name__,
                   "detail": str(e)[:160], **st})
    finally:
        for ss in streams.values():
            if ss.get("audio_dump"):
                ss["audio_dump"].close()
        if dump:
            dump.close()
        log.write({"kind": "replica", "role": "h2asr", "event": "conn-closed", **st})


def serve_h2(host, port, certfile, keyfile, log, backend=None):
    """Dedicated TLS + ALPN h2 listener (emulator harness); the real-device stage uses mux.py instead."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile, keyfile)
    ctx.set_alpn_protocols(["h2"])
    ls = socket.create_server((host, port))

    def conn_loop(raw):
        st = {"tls": False, "alpn": None, "bytes": 0, "preface": None}
        try:
            s = ctx.wrap_socket(raw, server_side=True)
            st["tls"], st["alpn"] = True, s.selected_alpn_protocol()
            log.write({"kind": "replica", "role": "h2asr", "event": "tls-accepted", "alpn": st["alpn"],
                       "tls_version": s.version()})
            serve_conn(s, log, backend, st)
        except Exception as e:
            log.write({"kind": "replica-error", "role": "h2asr", "error": type(e).__name__,
                       "detail": str(e)[:160], **st})
        finally:
            raw.close()

    def accept_loop():
        while True:
            raw, _ = ls.accept()
            threading.Thread(target=conn_loop, args=(raw,), daemon=True).start()

    threading.Thread(target=accept_loop, name="replica-h2asr", daemon=True).start()
    return ls
