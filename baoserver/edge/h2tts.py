"""h2tts edge handler: jp-h2tts /text2audio (multi-chunk per design §8) and xb.asr /text-asr/v1."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
import re
import threading
import time
from typing import Any
import urllib.parse

from baoserver.agent.hook import utterance
from baoserver.codec.kratos_opus import KRATOS_HEADER
from baoserver.edge import nlu
from baoserver.edge.http1 import LOG, Response, json_resp, route
from baoserver.portal.db import PortalQuotaError
from baoserver.providers.tts.base import TtsProviderError

BACKEND: Any = None
SEP = b"----BD**TTS++LIB"
_PCT_HEX = re.compile(r"%[0-9A-Fa-f]{2}")
_COD_CHARSET = {"0": "gb18030", "1": "big5", "2": "utf-8"}

MAX_GBK_BYTES = 6144
DEFAULT_CHUNK_MAX_CHARS = 60
DEFAULT_FIRST_CHUNK_MAX_CHARS = 28
DEFAULT_SINGLE_CHUNK_MAX_CHARS = 35
DEFAULT_CHUNK_LATE_S = 8.0
DEFAULT_SESSION_TTL_S = 120.0

ERR_EMPTY_TEXT = 2004
ERR_TEXT_TOO_LONG = 2005
ERR_BAD_REQUEST = 400
ERR_UNKNOWN_SN = 499
ERR_CHUNK_LATE = 504
ERR_PROVIDER_FAILED = 502

_HAS_SPEAKABLE_RX = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")
_TERMINAL_PUNCT = set("。！？；，!?;")


def _split_clauses(text: str) -> list[str]:
    out: list[str] = []
    buf: list[str] = []
    n = len(text)
    for i, ch in enumerate(text):
        buf.append(ch)
        is_break = False
        if ch == "\n" or ch in _TERMINAL_PUNCT:
            is_break = True
        elif ch == ".":
            prev_digit = i > 0 and text[i - 1].isdigit()
            next_digit = i + 1 < n and text[i + 1].isdigit()
            if not (prev_digit and next_digit):
                is_break = True
        if is_break:
            seg = "".join(buf).strip()
            if seg:
                out.append(seg)
            buf.clear()
    if buf:
        seg = "".join(buf).strip()
        if seg:
            out.append(seg)
    return out

HEADER_PER_CHUNK = True
CHUNK_MAX_CHARS = DEFAULT_CHUNK_MAX_CHARS
FIRST_CHUNK_MAX_CHARS = DEFAULT_FIRST_CHUNK_MAX_CHARS
SINGLE_CHUNK_MAX_CHARS = DEFAULT_SINGLE_CHUNK_MAX_CHARS
CHUNK_LATE_S = DEFAULT_CHUNK_LATE_S
SESSION_TTL_S = DEFAULT_SESSION_TTL_S
POLICY_RESOLVER: Any = None
PORTAL: Any = None


@dataclass
class TtsChunkSession:
    sn: str
    chunks: list[str]
    params: dict[str, Any]
    created_at: float
    last_access: float
    results: dict[int, tuple[bytes, dict[str, Any]]] = field(default_factory=dict)
    errors: dict[int, Exception] = field(default_factory=dict)
    events: dict[int, threading.Event] = field(default_factory=dict)
    cancelled: threading.Event = field(default_factory=threading.Event)


_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, TtsChunkSession] = {}


def configure(
    backend: Any,
    *,
    header_per_chunk: bool = True,
    chunk_max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
    first_chunk_max_chars: int | None = None,
    single_chunk_max_chars: int | None = None,
    chunk_late_s: float = DEFAULT_CHUNK_LATE_S,
    session_ttl_s: float = DEFAULT_SESSION_TTL_S,
    policy_resolver: Any = None,
    portal: Any = None,
) -> None:
    global BACKEND, HEADER_PER_CHUNK, CHUNK_MAX_CHARS, FIRST_CHUNK_MAX_CHARS, SINGLE_CHUNK_MAX_CHARS, CHUNK_LATE_S, SESSION_TTL_S, POLICY_RESOLVER, PORTAL
    BACKEND = backend
    POLICY_RESOLVER = policy_resolver
    PORTAL = portal
    HEADER_PER_CHUNK = bool(header_per_chunk)
    CHUNK_MAX_CHARS = max(10, int(chunk_max_chars))
    if first_chunk_max_chars is None:
        FIRST_CHUNK_MAX_CHARS = min(DEFAULT_FIRST_CHUNK_MAX_CHARS, CHUNK_MAX_CHARS)
    else:
        FIRST_CHUNK_MAX_CHARS = max(10, min(int(first_chunk_max_chars), CHUNK_MAX_CHARS))
    if single_chunk_max_chars is None:
        SINGLE_CHUNK_MAX_CHARS = DEFAULT_SINGLE_CHUNK_MAX_CHARS if CHUNK_MAX_CHARS >= DEFAULT_SINGLE_CHUNK_MAX_CHARS else 0
    else:
        SINGLE_CHUNK_MAX_CHARS = max(0, int(single_chunk_max_chars))
    CHUNK_LATE_S = max(0.05, float(chunk_late_s))
    SESSION_TTL_S = max(1.0, float(session_ttl_s))
    clear_sessions()


def clear_sessions() -> None:
    with _SESSIONS_LOCK:
        for sess in _SESSIONS.values():
            sess.cancelled.set()
            for ev in sess.events.values():
                ev.set()
        _SESSIONS.clear()


def session_count() -> int:
    with _SESSIONS_LOCK:
        return len(_SESSIONS)


def evict_expired_sessions(now: float | None = None) -> int:
    cur = time.monotonic() if now is None else now
    expired_keys: list[str] = []
    with _SESSIONS_LOCK:
        for sn, sess in _SESSIONS.items():
            if (cur - sess.last_access) > SESSION_TTL_S:
                expired_keys.append(sn)
        for sn in expired_keys:
            sess = _SESSIONS.pop(sn)
            sess.cancelled.set()
            for ev in sess.events.values():
                ev.set()
    return len(expired_keys)


def gbk_byte_len(text: str) -> int:
    return len((text or "").encode("gbk", errors="replace"))


def _has_speakable(text: str) -> bool:
    return bool(_HAS_SPEAKABLE_RX.search(text or ""))


def _hard_split(text: str, max_chars: int) -> list[str]:
    out: list[str] = []
    cur = text
    while len(cur) > max_chars:
        out.append(cur[:max_chars])
        cur = cur[max_chars:]
    if cur:
        out.append(cur)
    return out


def split_tts_chunks(
    text: str,
    max_chars: int | None = None,
    *,
    first_max_chars: int | None = None,
    single_max_chars: int | None = None,
) -> list[str]:
    """Split text into sentence-aligned chunks targeting <= first_max_chars then <= max_chars (design §8)."""
    limit = max(10, int(CHUNK_MAX_CHARS if max_chars is None else max_chars))
    if first_max_chars is None:
        first_limit = FIRST_CHUNK_MAX_CHARS if max_chars is None else limit
    else:
        first_limit = max(10, min(int(first_max_chars), limit))
    if single_max_chars is None:
        single_limit = SINGLE_CHUNK_MAX_CHARS if max_chars is None else 0
    else:
        single_limit = max(0, int(single_max_chars))

    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if single_limit > 0 and len(cleaned) <= single_limit:
        return [cleaned]

    raw_clauses = _split_clauses(cleaned)
    if not raw_clauses:
        raw_clauses = [cleaned]

    # Merge punctuation-only segments into an adjacent speakable clause
    clauses: list[str] = []
    pending_prefix = ""
    for cl in raw_clauses:
        if not _has_speakable(cl):
            if clauses:
                clauses[-1] = clauses[-1] + cl
            else:
                pending_prefix += cl
        else:
            if pending_prefix:
                cl = pending_prefix + cl
                pending_prefix = ""
            clauses.append(cl)
    if pending_prefix:
        if clauses:
            clauses[-1] = clauses[-1] + pending_prefix
        else:
            clauses.append(pending_prefix)

    chunks: list[str] = []
    buf = ""
    for cl in clauses:
        cur_limit = first_limit if not chunks else limit
        if len(cl) > cur_limit:
            if buf:
                chunks.append(buf)
                buf = ""
                cur_limit = limit
            for piece in _hard_split(cl, cur_limit):
                if _has_speakable(piece):
                    chunks.append(piece)
                elif chunks:
                    chunks[-1] = chunks[-1] + piece
            continue
        if not buf:
            buf = cl
        elif len(buf) + len(cl) <= cur_limit:
            buf += cl
        else:
            chunks.append(buf)
            buf = cl
    if buf:
        if _has_speakable(buf) or not chunks:
            chunks.append(buf)
        else:
            chunks[-1] = chunks[-1] + buf
    return chunks


def _decode_tex(raw_tex: str, cod: str) -> str:
    if not raw_tex:
        return ""
    if _PCT_HEX.search(raw_tex) or "+" in raw_tex:
        cs = _COD_CHARSET.get(str(cod or "2"), "utf-8")
        return urllib.parse.unquote_plus(raw_tex, encoding=cs, errors="replace")
    return raw_tex


def _tts_json_error(err_no: int, err_msg: str) -> Response:
    # com/orion/a/b/c.java:169 requires exact Content-Type "application/json"
    body = json.dumps({"err_no": int(err_no), "err_msg": str(err_msg)}, ensure_ascii=False).encode("utf-8")
    return Response(200, body, "application/json")


def _log_provider_error(provider: str, code: str, detail: str, *, sn: str = "", idx: int | None = None) -> None:
    LOG.write(
        {
            "kind": "provider_error",
            "role": "tts",
            "provider": provider or "unknown",
            "code": code,
            "detail": detail[:200],
            "sn": sn,
            "idx": idx,
        }
    )


def _synthesize_one(chunk_text: str, params: dict[str, Any], chunk_idx: int) -> tuple[bytes, dict[str, Any]]:
    tts_mode = str(params.get("_tts_mode") or "")
    if tts_mode in ("slot_cmsgw_relay", "slot_gcp_vertex") and params.get("_byok_portal") is not None:
        try:
            audio, meta = params["_byok_portal"].synthesize_byok_gemini_tts(chunk_text, params)
        except TtsProviderError:
            if BACKEND is not None and getattr(BACKEND, "name", "") in ("sherpa_vits", "sherpa_local") and params.get("_allow_sherpa_fallback"):
                audio, meta = BACKEND.synthesize_tts(chunk_text, params)
            else:
                raise
    elif params.get("_byok_api_key"):
        if BACKEND is not None and getattr(BACKEND, "supports_byok_gemini", False):
            audio, meta = BACKEND.synthesize_tts(chunk_text, params)
        elif params.get("_byok_portal") is not None:
            audio, meta = params["_byok_portal"].synthesize_byok_gemini_tts(chunk_text, params)
        else:
            raise TtsProviderError(
                "byok_unsupported",
                "active TTS backend does not support Gemini BYOK",
                provider=getattr(BACKEND, "name", "unknown"),
            )
    else:
        if BACKEND is None:
            raise TtsProviderError("backend_missing", "TTS backend is not configured", provider="none")
        if hasattr(BACKEND, "synthesize_tts"):
            audio, meta = BACKEND.synthesize_tts(chunk_text, params)
        else:
            audio = BACKEND.synthesize(chunk_text, params)
            meta = {"tts_engine": getattr(BACKEND, "name", "unknown")}
    if chunk_idx > 1 and not HEADER_PER_CHUNK and audio.startswith(KRATOS_HEADER):
        audio = audio[len(KRATOS_HEADER) :]
    clean_meta = dict(meta)
    clean_meta.pop("_byok_api_key", None)
    clean_meta.pop("_byok_base_url", None)
    clean_meta.pop("_byok_portal", None)
    clean_meta.pop("_tts_target", None)
    clean_meta.pop("_tts_mode", None)
    clean_meta.pop("_allow_sherpa_fallback", None)
    return audio, clean_meta


def _background_synthesize(sess: TtsChunkSession) -> None:
    total = len(sess.chunks)
    for c_idx in range(2, total + 1):
        if sess.cancelled.is_set():
            break
        ev = sess.events[c_idx]
        try:
            audio, meta = _synthesize_one(sess.chunks[c_idx - 1], sess.params, c_idx)
            sess.results[c_idx] = (audio, meta)
        except Exception as e:
            sess.errors[c_idx] = e
        finally:
            ev.set()


def _parse_int_idx(raw_idx: Any) -> int | None:
    if raw_idx is None:
        return None
    try:
        return int(str(raw_idx).strip())
    except (TypeError, ValueError):
        return None


@route("tts", "POST", r"/text2audio")
def text2audio(req):
    evict_expired_sessions()
    f = req.form
    sn = str(f.get("sn") or "").strip()
    req_idx = _parse_int_idx(f.get("idx"))
    raw_tex = f.get("tex", "")
    tex = _decode_tex(raw_tex, f.get("cod", "2"))

    req.note.update(
        idx=f.get("idx"),
        sn=sn,
        tex_len=len(raw_tex),
        tex_decoded_len=len(tex),
        aue=f.get("aue"),
        rate=f.get("rate"),
    )

    if not sn or req_idx is None or req_idx < 1:
        req.note.update(err_no=ERR_BAD_REQUEST, tts_error="invalid sn or idx")
        return _tts_json_error(ERR_BAD_REQUEST, "invalid sn or idx")

    if req_idx == 1:
        if not tex.strip() or not _has_speakable(tex):
            req.note.update(err_no=ERR_EMPTY_TEXT, tts_error="empty_tex")
            return _tts_json_error(ERR_EMPTY_TEXT, "empty tex")
        gbk_bytes = gbk_byte_len(tex)
        req.note["tex_gbk_bytes"] = gbk_bytes
        if gbk_bytes > MAX_GBK_BYTES:
            req.note.update(err_no=ERR_TEXT_TOO_LONG, tts_error="text_too_long")
            return _tts_json_error(ERR_TEXT_TOO_LONG, f"tex exceeds {MAX_GBK_BYTES} GBK bytes ({gbk_bytes})")

        chunks = split_tts_chunks(tex)
        if not chunks:
            req.note.update(err_no=ERR_EMPTY_TEXT, tts_error="empty_chunks")
            return _tts_json_error(ERR_EMPTY_TEXT, "empty tex")

        total = len(chunks)
        now = time.monotonic()
        req_params = dict(f)
        if PORTAL is not None:
            local_sherpa = BACKEND is not None and getattr(BACKEND, "name", "") in ("sherpa_vits", "sherpa_local")
            try:
                policy, tts_target = PORTAL.resolve_tts_execution(form=req_params)
            except PortalQuotaError as qexc:
                # Safe fallback to sherpa_local ONLY when local sherpa_vits runtime is configured.
                if local_sherpa:
                    policy = None
                    tts_target = None
                    req_params["_tts_mode"] = "sherpa_local"
                    req_params["_allow_sherpa_fallback"] = True
                else:
                    req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider="portal_quota", tts_error=qexc.code)
                    _log_provider_error("portal_quota", qexc.code, qexc.message, sn=sn, idx=1)
                    return _tts_json_error(ERR_PROVIDER_FAILED, f"quota_error: {qexc.code}")
            except Exception:
                policy = None
                tts_target = None
            if policy is not None:
                if policy.tts_voice and "_voice" not in req_params:
                    req_params["_voice"] = policy.tts_voice
                if policy.tts_speed is not None and "_speed" not in req_params:
                    req_params["_speed"] = policy.tts_speed
            if tts_target is not None:
                req_params["_tts_mode"] = tts_target.mode
                if tts_target.mode == "byok_gemini_ai_studio":
                    req_params["_byok_api_key"] = tts_target.api_key
                    req_params["_byok_base_url"] = tts_target.base_url
                    req_params["_byok_portal"] = PORTAL
                elif tts_target.mode in ("slot_cmsgw_relay", "slot_gcp_vertex"):
                    req_params["_tts_target"] = tts_target
                    req_params["_byok_portal"] = PORTAL
                    if local_sherpa:
                        req_params["_allow_sherpa_fallback"] = True
        elif POLICY_RESOLVER is not None:
            try:
                voice_ov, speed_ov = POLICY_RESOLVER(form=req_params)
                if voice_ov and "_voice" not in req_params:
                    req_params["_voice"] = voice_ov
                if speed_ov is not None and "_speed" not in req_params:
                    req_params["_speed"] = speed_ov
            except Exception:
                pass
        sess = TtsChunkSession(
            sn=sn,
            chunks=chunks,
            params=req_params,
            created_at=now,
            last_access=now,
            events={i: threading.Event() for i in range(1, total + 1)},
        )
        if total > 1:
            with _SESSIONS_LOCK:
                prev = _SESSIONS.pop(sn, None)
                if prev is not None:
                    prev.cancelled.set()
                    for ev in prev.events.values():
                        ev.set()
                _SESSIONS[sn] = sess
            t = threading.Thread(
                target=_background_synthesize,
                args=(sess,),
                name=f"baoserver-tts-{sn[:12]}",
                daemon=True,
            )
            t.start()

        try:
            audio, meta = _synthesize_one(chunks[0], sess.params, 1)
        except TtsProviderError as e:
            if total > 1:
                with _SESSIONS_LOCK:
                    _SESSIONS.pop(sn, None)
                sess.cancelled.set()
            req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider=e.provider, tts_error=e.code)
            _log_provider_error(e.provider, e.code, e.message, sn=sn, idx=1)
            return _tts_json_error(ERR_PROVIDER_FAILED, f"provider_error: {e.code}")
        except Exception as e:
            if total > 1:
                with _SESSIONS_LOCK:
                    _SESSIONS.pop(sn, None)
                sess.cancelled.set()
            prov = getattr(BACKEND, "name", "unknown")
            req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider=prov, tts_error=type(e).__name__)
            _log_provider_error(prov, type(e).__name__, str(e), sn=sn, idx=1)
            return _tts_json_error(ERR_PROVIDER_FAILED, f"provider_error: {type(e).__name__}")

        resp_idx = -1 if total == 1 else 1
        percent = 100 if total == 1 else max(1, min(99, int(round(100.0 / total))))
        req.note.update(meta)
        req.note.update(total_chunks=total, resp_idx=resp_idx, header_per_chunk=HEADER_PER_CHUNK)
        head = json.dumps({"err_no": 0, "sn": sn, "idx": resp_idx, "percent": percent}).encode("utf-8")
        return Response(
            200,
            SEP + head + SEP + audio + SEP,
            "multipart/form-data; boundary=--BD**TTS++LIB",
        )

    # req_idx > 1: continuation chunk keyed by sn
    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(sn)
        if sess is not None:
            sess.last_access = time.monotonic()

    if sess is None:
        req.note.update(err_no=ERR_UNKNOWN_SN, tts_error="unknown_or_expired_sn")
        return _tts_json_error(ERR_UNKNOWN_SN, f"unknown or expired sn: {sn}")

    total = len(sess.chunks)
    if req_idx > total:
        req.note.update(err_no=ERR_BAD_REQUEST, tts_error="idx_out_of_range", total_chunks=total)
        return _tts_json_error(ERR_BAD_REQUEST, f"idx {req_idx} out of range 1..{total}")

    ev = sess.events[req_idx]
    ready = ev.wait(timeout=CHUNK_LATE_S)
    if not ready:
        req.note.update(
            err_no=ERR_CHUNK_LATE,
            tts_error="tts_chunk_late",
            tts_chunk_late=True,
            total_chunks=total,
        )
        LOG.write(
            {
                "kind": "tts_chunk_late",
                "role": "tts",
                "sn": sn,
                "idx": req_idx,
                "total_chunks": total,
                "chunk_late_s": CHUNK_LATE_S,
            }
        )
        return _tts_json_error(ERR_CHUNK_LATE, f"tts_chunk_late waiting for chunk {req_idx}/{total}")

    if req_idx in sess.errors:
        err = sess.errors[req_idx]
        with _SESSIONS_LOCK:
            _SESSIONS.pop(sn, None)
        sess.cancelled.set()
        if isinstance(err, TtsProviderError):
            req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider=err.provider, tts_error=err.code)
            _log_provider_error(err.provider, err.code, err.message, sn=sn, idx=req_idx)
            return _tts_json_error(ERR_PROVIDER_FAILED, f"provider_error: {err.code}")
        prov = getattr(BACKEND, "name", "unknown")
        req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider=prov, tts_error=type(err).__name__)
        _log_provider_error(prov, type(err).__name__, str(err), sn=sn, idx=req_idx)
        return _tts_json_error(ERR_PROVIDER_FAILED, f"provider_error: {type(err).__name__}")

    audio, meta = sess.results[req_idx]
    is_last = req_idx == total
    resp_idx = -total if is_last else req_idx
    percent = 100 if is_last else max(1, min(99, int(round(req_idx * 100.0 / total))))

    if is_last:
        with _SESSIONS_LOCK:
            _SESSIONS.pop(sn, None)
        sess.cancelled.set()

    req.note.update(meta)
    req.note.update(total_chunks=total, resp_idx=resp_idx, header_per_chunk=HEADER_PER_CHUNK)
    head = json.dumps({"err_no": 0, "sn": sn, "idx": resp_idx, "percent": percent}).encode("utf-8")
    return Response(
        200,
        SEP + head + SEP + audio + SEP,
        "multipart/form-data; boundary=--BD**TTS++LIB",
    )


_PENDING_TTS_BROADCASTS: deque[tuple[str, float]] = deque(maxlen=64)
_PENDING_TTS_LOCK = threading.Lock()
YT_PREVIEW_SENTINEL_PREFIX = "__bao_yt_preview__:"
_PENDING_YT_PREVIEWS: deque[tuple[str, str, str, float]] = deque(maxlen=64)
_PENDING_PREVIEW_LOCK = threading.Lock()


def register_pending_yt_preview(
    text_sentinel: str,
    audio_url: str,
    *,
    title: str = "",
    ttl_s: float = 30.0,
) -> None:
    """Register an ephemeral sentinel so action=13 /text-asr/v1 serves direct audio without TTS/LLM."""
    clean_sentinel = (text_sentinel or "").strip()
    clean_url = (audio_url or "").strip()
    if not clean_sentinel.startswith(YT_PREVIEW_SENTINEL_PREFIX) or not clean_url:
        return
    exp = time.monotonic() + max(5.0, float(ttl_s))
    with _PENDING_PREVIEW_LOCK:
        _PENDING_YT_PREVIEWS.append((clean_sentinel, clean_url, str(title or "").strip(), exp))


def _consume_pending_yt_preview(text: str) -> tuple[str, str] | None:
    clean = (text or "").strip()
    if not clean:
        return None
    now = time.monotonic()
    with _PENDING_PREVIEW_LOCK:
        kept: list[tuple[str, str, str, float]] = []
        matched: tuple[str, str] | None = None
        for item_sentinel, audio_url, title, exp in _PENDING_YT_PREVIEWS:
            if exp <= now:
                continue
            if matched is None and item_sentinel == clean:
                matched = (audio_url, title)
                continue
            kept.append((item_sentinel, audio_url, title, exp))
        _PENDING_YT_PREVIEWS.clear()
        _PENDING_YT_PREVIEWS.extend(kept)
        return matched


def register_pending_tts_broadcast(text: str, *, ttl_s: float = 60.0) -> None:
    """Record a recent Portal tts_broadcast text so action=13 /text-asr/v1 speaks it verbatim."""
    clean = (text or "").strip()
    if not clean:
        return
    exp = time.monotonic() + max(5.0, float(ttl_s))
    with _PENDING_TTS_LOCK:
        _PENDING_TTS_BROADCASTS.append((clean, exp))


def _consume_pending_tts_broadcast(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return False
    now = time.monotonic()
    with _PENDING_TTS_LOCK:
        kept: list[tuple[str, float]] = []
        matched = False
        for item_text, exp in _PENDING_TTS_BROADCASTS:
            if exp <= now:
                continue
            if not matched and item_text == clean:
                matched = True
                continue
            kept.append((item_text, exp))
        _PENDING_TTS_BROADCASTS.clear()
        _PENDING_TTS_BROADCASTS.extend(kept)
        return matched


@route("tts", "POST", r"/text-asr/v1")
def text_asr(req):
    try:
        body = json.loads(req.body or b"{}")
    except Exception:
        body = {}
    sid, text = str(body.get("sid", "")), body.get("text") or ""
    clean_text = str(text).strip()
    req.note.update(json_keys=sorted(body), text_len=len(text))
    preview_hit = _consume_pending_yt_preview(clean_text)
    if preview_hit is not None:
        audio_url, preview_title = preview_hit
        reply = {
            "kind": "play",
            "audio_url": audio_url,
            "text": "",
            "domain": "music",
            "intent": "play_audio",
            "title": preview_title,
            "has_next": False,
        }
        req.note["reply_kind"] = "yt_preview"
    elif clean_text.startswith(YT_PREVIEW_SENTINEL_PREFIX):
        reply = {"kind": "none", "domain": "music", "intent": "noop"}
        req.note["reply_kind"] = "yt_preview_expired"
    elif _consume_pending_tts_broadcast(text):
        reply = {"kind": "speak", "domain": "chat", "intent": "chat", "text": clean_text}
        req.note["reply_kind"] = "tts_broadcast"
    else:
        reply = nlu.HOOK.handle(utterance(sid, "text_query", text))
        req.note["reply_kind"] = reply.get("kind")
    ip = nlu.build_intent_protocol(reply, sid, text)
    return json_resp(
        {
            "asr_param": {
                "sid": sid,
                "err_no": 0,
                "status": 3,
                "end_flag": 1,
                "cpid": 0,
                "single_round_sn": "",
                "single_round_end_flag": 1,
            },
            "asr_content": {
                "nbest": [text],
                "resource": json.dumps(ip, ensure_ascii=False),
                "backend": "",
            },
        }
    )
