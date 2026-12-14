"""h2asr edge handler: jp-h2asr /streaming-asr (seeded from server/replica/h2asr.py)."""
from __future__ import annotations

import gzip
import json
import math
import os
import re
import socket
import ssl
import struct
import threading
import time
from collections import Counter
from typing import Any

from baoserver.codec.kratos_opus import decode_opus_rms
from baoserver.core.mapper import DEFAULT_MAPPER
from baoserver.core.turns import TurnReply
from baoserver.edge import http1, nlu
from baoserver.edge.ports import extract_device_id, is_agent_error
from baoserver.edge.zero_ai_dispatch import is_alarm_ack_utterance

BOUND = b"--DD**ASR**LIB"
PKT_END = b"\r\n--DD**ASR**LIB--\r\n"
MIN_AUDIO_BYTES = int(os.environ.get("REPLICA_ASR_MIN_BYTES", "640"))
MIN_OPUS_RMS = float(os.environ.get("REPLICA_ASR_MIN_RMS", "30.0"))
MAX_FILLER_AUDIO_BYTES = int(os.environ.get("BAOSERVER_MAX_FILLER_AUDIO_BYTES", "18000"))
MAX_FILLER_AUDIO_DURATION_S = float(os.environ.get("BAOSERVER_MAX_FILLER_AUDIO_DURATION_S", "2.5"))
MAX_NAG_RETRIES = 2
NAG_RETRY_PROMPT_TEXT = "沒聽清楚，請說知道了關閉提醒。"
DEFAULT_H2_IDLE_TIMEOUT_S = 60.0
DEFAULT_H2_GOAWAY_FLUSH_S = 2.0
_FALLBACK_NAG_RETRY_LOCK = threading.Lock()
_FALLBACK_NAG_RETRY_COUNTS: dict[tuple[int, str], int] = {}
_FILLER_STRIP_RX = re.compile(r"[\s,，.。!！?？、~～…·\-—'\"「」『』]+")
_GHOST_FILLER_WORDS = frozenset(
    {
        "嗯",
        "啊",
        "呃",
        "哦",
        "喔",
        "哎",
        "唉",
        "欸",
        "诶",
        "喂",
        "嗯嗯",
        "嗯啊",
        "喔喔",
        "哦哦",
        "uh",
        "um",
        "hm",
        "hmm",
    }
)


_SECRET_BEARER_RX = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE)
_SECRET_QUERY_RX = re.compile(r"([?&](?:key|api_key|token|access_token|secret)=)[^&\s\"']+", re.IGNORECASE)
_SECRET_AIZA_RX = re.compile(r"AIza[0-9A-Za-z_-]{8,}")
_SECRET_SK_RX = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}")
_SECRET_PEM_RX = re.compile(r"-----BEGIN [^-]+ PRIVATE KEY-----[\s\S]*?-----END [^-]+ PRIVATE KEY-----")


def _sanitize_provider_error_detail(raw_msg: str, *, max_len: int = 512) -> str:
    """Redact credentials/query-keys and preserve upstream diagnostic detail up to max_len chars."""
    text = str(raw_msg or "")
    text = _SECRET_PEM_RX.sub("<REDACTED_PEM>", text)
    text = _SECRET_BEARER_RX.sub(r"\1<REDACTED>", text)
    text = _SECRET_QUERY_RX.sub(r"\1<REDACTED>", text)
    text = _SECRET_AIZA_RX.sub("<REDACTED>", text)
    text = _SECRET_SK_RX.sub("<REDACTED>", text)
    if len(text) <= max_len:
        return text
    idx = text.find("{")
    if idx >= 0:
        try:
            parsed = json.loads(text[idx:])
            if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
                err_obj = parsed["error"]
                summary = f"{text[:idx].strip()} [{err_obj.get('code') or ''}] {err_obj.get('message') or ''}".strip()
                if len(summary) <= max_len:
                    return summary
                return summary[:max_len]
        except Exception:
            pass
    return text[:max_len]


def is_post_wakeup_ghost_filler(
    text: str | None,
    audio_bytes: int,
    max_audio_bytes: int = MAX_FILLER_AUDIO_BYTES,
    *,
    audio_duration_s: float | None = None,
    max_duration_s: float = MAX_FILLER_AUDIO_DURATION_S,
) -> bool:
    if not text or audio_bytes > max_audio_bytes:
        return False
    if audio_duration_s is not None and float(audio_duration_s) > max_duration_s:
        return False
    norm = _FILLER_STRIP_RX.sub("", text).strip().lower()
    return norm in _GHOST_FILLER_WORDS


def _has_active_nag_for_device(portal: Any, devid: str) -> bool:
    sched = getattr(portal, "alarm_scheduler", None) if portal is not None else None
    if sched is None or not callable(getattr(sched, "has_active_nags", None)):
        return False
    try:
        active = bool(sched.has_active_nags(devid))
    except Exception:
        return False
    if not active and not callable(getattr(sched, "consume_nag_retry_budget", None)):
        with _FALLBACK_NAG_RETRY_LOCK:
            _FALLBACK_NAG_RETRY_COUNTS.pop((id(sched), (devid or "").strip()), None)
    return active


def _reset_fallback_nag_retry(portal: Any, devid: str) -> None:
    sched = getattr(portal, "alarm_scheduler", None) if portal is not None else None
    if sched is not None:
        with _FALLBACK_NAG_RETRY_LOCK:
            _FALLBACK_NAG_RETRY_COUNTS.pop((id(sched), (devid or "").strip()), None)


def _consume_nag_retry_budget(portal: Any, devid: str, *, max_retries: int = MAX_NAG_RETRIES) -> tuple[bool, int]:
    sched = getattr(portal, "alarm_scheduler", None) if portal is not None else None
    if sched is None:
        return False, 0
    consume_fn = getattr(sched, "consume_nag_retry_budget", None)
    if callable(consume_fn):
        try:
            allowed, used = consume_fn(devid, max_retries=max_retries)
            if allowed and callable(getattr(sched, "extend_listen_window", None)):
                try:
                    sched.extend_listen_window(devid)
                except Exception:
                    pass
            return bool(allowed), int(used or 0)
        except Exception:
            return False, 0
    key = (id(sched), (devid or "").strip())
    with _FALLBACK_NAG_RETRY_LOCK:
        used = int(_FALLBACK_NAG_RETRY_COUNTS.get(key, 0))
        if used >= max_retries:
            return False, used
        used += 1
        _FALLBACK_NAG_RETRY_COUNTS[key] = used
        return True, used
PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"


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
    """Incrementally pop complete packets from `buf` (4B BE length-prefixed OR raw DD**ASR**LIB--\\r\\n)."""
    frames = []
    while buf:
        if len(buf) >= 22 and buf[4:20] == b"\r\n" + BOUND:
            n = struct.unpack_from(">I", buf, 0)[0]
            if 0 < n <= 16 * 1024 * 1024 and len(buf) >= 4 + n:
                frames.append(buf[4 : 4 + n])
                buf = buf[4 + n :]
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
            if (
                0 < n <= 16 * 1024 * 1024
                and pos - 4 + 4 + n <= len(buf)
                and buf[pos - 4 + 4 : pos + 16].startswith(b"\r\n" + BOUND)
            ):
                frames.append(buf[pos : pos + n])
                buf = buf[pos + n :]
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
        return {
            "audio_bytes": 0,
            "audio_nonzero_bytes": 0,
            "audio_unique_bytes": 0,
            "audio_entropy_bpb": 0.0,
        }
    cnt = Counter(audio)
    ent = -sum((c / n) * math.log2(c / n) for c in cnt.values())
    return {
        "audio_bytes": n,
        "audio_nonzero_bytes": n - cnt.get(0, 0),
        "audio_unique_bytes": len(cnt),
        "audio_entropy_bpb": round(ent, 3),
    }


def _enforce_h2asr_open_mic_fences(ip: dict | None, rkind: str | None) -> None:
    """Ensure open-mic flags never leak on media, empty/error, or non-'T' /streaming-asr replies."""
    if not isinstance(ip, dict):
        return
    ans = ip.get("answer")
    ans_type = str(ans.get("type") or "").strip().upper() if isinstance(ans, dict) else ""
    ans_text = str(ans.get("text") or "").strip() if isinstance(ans, dict) else ""
    blocked_kind = rkind in ("agent_error", "filler_filtered", "unrecognized", "insufficient_audio", "wakeup_ack", "play")
    if blocked_kind or ans_type != "T" or not ans_text:
        ip.pop("is_middle_result", None)
        ip.pop("is_timeout", None)


def result_json(sid, ip, nbest_text):
    return {
        "asr_param": {
            "sid": sid,
            "pkg_type": "resource",
            "idx": -1,
            "err_no": 0,
            "end_flag": 1,
            "cpid": 0,
            "status": 3,
            "single_round_sn": "",
            "single_round_end_flag": 1,
        },
        "asr_content": {
            "nbest": [nbest_text] if nbest_text else [],
            "resource": json.dumps(ip, ensure_ascii=False) if ip else "",
            "backend": "",
        },
    }


def respond_packets(pk, backend=None, min_bytes=MIN_AUDIO_BYTES, min_rms=MIN_OPUS_RMS):
    """-> (result dict, scrubbed summary)."""
    t_end = time.monotonic()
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
    opus = decode_opus_rms(audio)
    canned = False
    recognized = False
    asr_meta = {}
    turn_id = None
    turn_status = None
    agent_adapter = None
    agent_deadline = False
    replayed = False
    nag_ack_count = 0
    nag_ack_reason: str | None = None
    nag_retry_count = 0
    portal = getattr(nlu, "PORTAL", None)
    devid = extract_device_id(hdr=hdr, default_id=nlu.DEVICE_ID)
    actor = getattr(portal, "playback_actor", None) if portal is not None else None
    active_nag = _has_active_nag_for_device(portal, devid)
    if opus is not None:
        non_silent = ast["audio_bytes"] >= min_bytes and opus["audio_rms"] >= min_rms
        gate_desc = "opus_rms>=%.1f (bytes>=%d)" % (min_rms, min_bytes)
    else:
        non_silent = ast["audio_bytes"] >= min_bytes and ast["audio_nonzero_bytes"] > 0
        gate_desc = "byte_count_fallback (N>=%d, non_opus)" % min_bytes
    if ptc == "200":
        ip, text, rkind = None, "", "wakeup_ack"
        sched = getattr(portal, "alarm_scheduler", None) if portal is not None else None
        if sched is not None:
            try:
                nag_ack_count = int(sched.ack_active_nags_for_device(devid, reason="wake_ptc_200") or 0)
                if nag_ack_count > 0:
                    nag_ack_reason = "wake_ptc_200"
                _reset_fallback_nag_retry(portal, devid)
            except Exception:
                pass
        if actor is not None:
            try:
                actor.interrupt_start(devid, "wakeup")
            except Exception:
                pass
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
        opus_dur = opus.get("audio_duration_s") if opus else None
        if text and is_post_wakeup_ghost_filler(text, ast["audio_bytes"], audio_duration_s=opus_dur) and not (active_nag and is_alarm_ack_utterance(text)):
            ip, text, rkind = None, "", "filler_filtered"
            recognized = False
        elif text:
            audio_ms = int(round(float(opus.get("audio_duration_s") or 0.0) * 1000)) if opus else 0
            stt_prov = str(asr_meta.get("asr_engine") or "")
            stt_ms = int(round(float(asr_meta.get("asr_ms") or 0.0)))
            devid = extract_device_id(hdr=hdr, default_id=nlu.DEVICE_ID)
            try:
                elapsed_ms = int(round(max(0.0, (time.monotonic() - t_end) * 1000.0)))
                ip, turn_meta = nlu.dispatch_turn(
                    sid=sid,
                    source="asr",
                    text=text,
                    stt_provider=stt_prov,
                    audio_ms=audio_ms,
                    elapsed_ms=elapsed_ms,
                    device_id=devid,
                    stt_ms=stt_ms,
                )
                rkind = turn_meta.get("reply_kind")
                turn_id = turn_meta.get("turn_id")
                turn_status = turn_meta.get("turn_status")
                agent_adapter = turn_meta.get("agent_adapter")
                agent_deadline = bool(turn_meta.get("agent_deadline"))
                replayed = bool(turn_meta.get("replayed"))
                if turn_meta.get("nag_ack_count"):
                    nag_ack_count = int(turn_meta.get("nag_ack_count") or 0)
                    nag_ack_reason = turn_meta.get("nag_ack_reason")
                    _reset_fallback_nag_retry(portal, devid)
            except Exception as exc:
                if not is_agent_error(exc):
                    raise
                rkind = "agent_error"
                agent_adapter = getattr(exc, "adapter", "") or "unknown"
                http1.LOG.write(
                    {
                        "kind": "provider_error",
                        "role": "agent",
                        "provider": agent_adapter,
                        "code": getattr(exc, "code", "agent_error"),
                        "detail": _sanitize_provider_error_detail(getattr(exc, "message", str(exc)), max_len=512),
                    }
                )
                ip = nlu.MAPPER.map(
                    TurnReply(
                        speak_text=nlu.PROVIDER_ERROR_LINE_TEXT,
                        commands=[],
                        session="end_session",
                    ),
                    sid=sid,
                    transcript=text,
                )
        else:
            ip, text, rkind = None, "", "unrecognized"
    else:
        ip, text, rkind = None, "", "insufficient_audio"
    if active_nag and ptc != "200" and rkind in ("unrecognized", "insufficient_audio", "filler_filtered"):
        allowed, retry_num = _consume_nag_retry_budget(portal, devid, max_retries=MAX_NAG_RETRIES)
        if allowed:
            mapper = getattr(nlu, "MAPPER", None) or DEFAULT_MAPPER
            ip = mapper.map(
                TurnReply(
                    speak_text=NAG_RETRY_PROMPT_TEXT,
                    commands=[],
                    session="continue",
                ),
                sid=sid,
                transcript="",
            )
            rkind = "nag_retry"
            nag_retry_count = retry_num
    _enforce_h2asr_open_mic_fences(ip, rkind)
    if ptc != "200" and actor is not None and rkind != "play":
        try:
            actor.interrupt_end(devid, "wakeup")
        except Exception:
            pass
    asr_speech_flag = bool(recognized or canned)
    if ptc == "200" or ptc == "309" or nag_ack_count > 0 or nag_retry_count > 0 or asr_speech_flag:
        http1.LOG.write({
            "kind": "h2asr_nag_observability", "devid": devid, "ptc": ptc or None,
            "asr_speech": asr_speech_flag, "nag_ack_count": nag_ack_count, "nag_ack_reason": nag_ack_reason,
            "reply_kind": rkind, "nag_retry_count": nag_retry_count,
        })
    cmd_val = ((ip.get("slots") or {}).get("command_value") or [{}])[0].get("value") if ip else None
    summary = {
        "packets": len(pk),
        "ptc": ptc or None,
        "sid_present": bool(sid),
        "header_keys": sorted({k for p in hdr_pks for k in p["header"]}),
        "idx": idxs[:50],
        "end_marker": has_end_marker,
        "audio_lens": [p["audio_len"] for p in pk][:50],
        "header_errors": sorted({p["header_err"] for p in pk if p["header_err"]}),
        "reply_kind": rkind,
        "open_mic": bool(isinstance(ip, dict) and ip.get("is_middle_result") == 1 and ip.get("is_timeout")),
        "turn_id": turn_id,
        "turn_status": turn_status,
        "agent_adapter": agent_adapter,
        "agent_deadline": agent_deadline,
        "replayed": replayed,
        "canned_asr": canned,
        "canned_value": cmd_val if canned else None,
        "command_intent": ip.get("intent") if ip else None,
        "command_value": cmd_val,
        "recognized": recognized,
        "asr_speech": asr_speech_flag,
        "nag_ack_count": nag_ack_count,
        "nag_ack_reason": nag_ack_reason,
        "nag_retry_count": nag_retry_count,
        "asr_engine": asr_meta.get("asr_engine"),
        "asr_ms": asr_meta.get("asr_ms"),
        "asr_text_len": len(text) if text else 0,
        "transcript_len": len(text) if text else 0,
        "non_silent": non_silent,
        "non_silent_gate": gate_desc,
        "codec": "unknown",
        "audio_rms": None,
        **(opus or {}),
        **ast,
    }
    return result_json(sid, ip, text if (recognized or canned) else ""), summary


def respond(body, backend=None):
    """-> (result dict, scrubbed summary)."""
    return respond_packets(parse_packets(body, include_audio=True), backend)


def _send_h2_goaway(
    conn: Any,
    sock: Any,
    *,
    error_code: int = 0,
    flush_timeout_s: float = DEFAULT_H2_GOAWAY_FLUSH_S,
) -> bool:
    """Emit HTTP/2 GOAWAY(error_code) and flush to socket cleanly without raising."""
    try:
        conn.close_connection(error_code=error_code)
        out = conn.data_to_send()
    except Exception:
        return False
    if not out:
        return True
    orig_timeout = None
    has_timeout = hasattr(sock, "gettimeout") and hasattr(sock, "settimeout")
    try:
        if has_timeout:
            orig_timeout = sock.gettimeout()
            sock.settimeout(max(0.1, float(flush_timeout_s)))
        sock.sendall(out)
        return True
    except (OSError, TimeoutError, socket.timeout, ConnectionError):
        return False
    finally:
        if has_timeout:
            try:
                sock.settimeout(orig_timeout)
            except OSError:
                pass


def serve_conn(s, log, backend=None, st=None, raw_dir=None, *, idle_timeout_s: float = DEFAULT_H2_IDLE_TIMEOUT_S):
    """Run one HTTP/2 connection on an already TLS-wrapped socket `s`."""
    import h2.config
    import h2.connection
    import h2.errors
    import h2.events

    raw_dir = raw_dir or os.environ.get("REPLICA_RAW_DIR")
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
                    ss["audio_dump"].write(p["audio"])
                    ss["audio_dump"].flush()
        if ss["audio_dump"]:
            ss["audio_dump"].close()
            ss["audio_dump"] = None
        res, summ = respond_packets(pk, backend)
        b = json.dumps(res, ensure_ascii=False).encode("utf-8")
        c.send_data(stream_id, b, end_stream=True)
        hd = ss["headers"]
        log.write(
            {
                "kind": "replica",
                "role": "h2asr",
                "stream_id": stream_id,
                "trigger": trigger,
                "authority": hd.get(":authority"),
                "path": http1.clean_path(hd.get(":path")),
                "header_names": sorted(hd),
                "resp_bytes": len(b),
                **summ,
            }
        )

    try:
        if raw_dir:
            p = os.path.join(raw_dir, "h2asr-conn-%d.bin" % ts_ms)
            dump = open(p, "wb")
            os.chmod(p, 0o600)
        c = h2.connection.H2Connection(
            h2.config.H2Configuration(client_side=False, header_encoding="utf-8")
        )
        c.initiate_connection()
        s.sendall(c.data_to_send())
        if idle_timeout_s is not None and hasattr(s, "gettimeout") and hasattr(s, "settimeout"):
            if s.gettimeout() is None:
                s.settimeout(max(0.05, float(idle_timeout_s)))
        while True:
            try:
                data = s.recv(65535)
            except (TimeoutError, socket.timeout):
                no_err = getattr(getattr(h2.errors, "ErrorCodes", None), "NO_ERROR", 0)
                st["idle_closed"] = True
                st["goaway_sent"] = _send_h2_goaway(c, s, error_code=no_err)
                log.write({"kind": "replica", "role": "h2asr", "event": "conn-idle-goaway", **st})
                break
            if not data:
                break
            if dump:
                dump.write(data)
                dump.flush()
            if st["preface"] is None:
                st["preface"] = data.startswith(PREFACE)
            st["bytes"] += len(data)
            for ev in c.receive_data(data):
                if isinstance(ev, h2.events.RequestReceived):
                    adump = None
                    if raw_dir:
                        ap = os.path.join(raw_dir, "h2asr-audio-%d-s%d.bin" % (ts_ms, ev.stream_id))
                        adump = open(ap, "wb")
                        os.chmod(ap, 0o600)
                    streams[ev.stream_id] = {
                        "headers": dict(ev.headers),
                        "raw_buf": b"",
                        "lp_buf": b"",
                        "packets": [],
                        "audio_dump": adump,
                        "done": False,
                    }
                    c.send_headers(
                        ev.stream_id,
                        [(":status", "200"), ("content-type", "application/json; charset=utf-8")],
                        end_stream=False,
                    )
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
                                ss["audio_dump"].write(p["audio"])
                                ss["audio_dump"].flush()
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
                            ss["audio_dump"].close()
                            ss["audio_dump"] = None
            out = c.data_to_send()
            if out:
                s.sendall(out)
    except Exception as e:
        log.write(
            {
                "kind": "replica-error",
                "role": "h2asr",
                "error": type(e).__name__,
                "detail": str(e)[:160],
                **st,
            }
        )
    finally:
        for ss in streams.values():
            if ss.get("audio_dump"):
                ss["audio_dump"].close()
        if dump:
            dump.close()
        log.write({"kind": "replica", "role": "h2asr", "event": "conn-closed", **st})


def serve_h2(host, port, certfile, keyfile, log, backend=None, raw_dir=None):
    """Dedicated TLS + ALPN h2 listener (roles/emulator mode)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile, keyfile)
    ctx.set_alpn_protocols(["h2"])
    ls = socket.create_server((host, port))

    def conn_loop(raw):
        st = {"tls": False, "alpn": None, "bytes": 0, "preface": None}
        try:
            s = ctx.wrap_socket(raw, server_side=True)
            st["tls"], st["alpn"] = True, s.selected_alpn_protocol()
            log.write(
                {
                    "kind": "replica",
                    "role": "h2asr",
                    "event": "tls-accepted",
                    "alpn": st["alpn"],
                    "tls_version": s.version(),
                }
            )
            serve_conn(s, log, backend, st, raw_dir=raw_dir)
        except Exception as e:
            log.write(
                {
                    "kind": "replica-error",
                    "role": "h2asr",
                    "error": type(e).__name__,
                    "detail": str(e)[:160],
                    **st,
                }
            )
        finally:
            raw.close()

    def accept_loop():
        while True:
            try:
                raw, _ = ls.accept()
            except OSError:
                break
            threading.Thread(target=conn_loop, args=(raw,), daemon=True).start()

    threading.Thread(target=accept_loop, name="baoserver-h2asr", daemon=True).start()
    return ls
