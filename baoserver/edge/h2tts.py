"""h2tts edge handler: jp-h2tts /text2audio (multi-chunk per design §8) and xb.asr /text-asr/v1."""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
import hashlib
import json
import re
import threading
import time
from typing import Any
import urllib.parse

from baoserver.codec.kratos_opus import KRATOS_HEADER
from baoserver.edge import nlu
from baoserver.edge.http1 import LOG, Response, json_resp, route
from baoserver.edge.ports import is_quota_error, make_utterance
from baoserver.edge.tts_silence import (
    apply_trailing_silence,
    check_cold_start_silence,
    clear_device_playback_history,
    clear_open_mic_silence,
    env_cold_start_idle_s,
    env_cold_start_leading_silence_ms,
    pop_open_mic_silence,
    prepend_leading_silence,
    record_open_mic_silence,
    touch_device_playback,
)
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
DEFAULT_TTS_CACHE_MAX_ENTRIES = 128
DEFAULT_TTS_CACHE_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_TTS_CACHE_MAX_CHARS = 256
DEFAULT_TTS_CACHE_TTL_S = 3600.0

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
        is_break = ch == "\n" or ch in _TERMINAL_PUNCT or (
            ch == "." and not (i > 0 and text[i - 1].isdigit() and i + 1 < n and text[i + 1].isdigit())
        )
        if is_break:
            if seg := "".join(buf).strip():
                out.append(seg)
            buf.clear()
    if buf and (seg := "".join(buf).strip()):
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
TTS_CACHE_ENABLED = True
TTS_CACHE_MAX_ENTRIES = DEFAULT_TTS_CACHE_MAX_ENTRIES
TTS_CACHE_MAX_BYTES = DEFAULT_TTS_CACHE_MAX_BYTES
TTS_CACHE_MAX_CHARS = DEFAULT_TTS_CACHE_MAX_CHARS
TTS_CACHE_TTL_S = DEFAULT_TTS_CACHE_TTL_S
COLD_START_LEADING_SILENCE_MS = env_cold_start_leading_silence_ms()
COLD_START_IDLE_S = env_cold_start_idle_s()

_TTS_CACHE_LOCK = threading.Lock()
_TTS_CACHE: OrderedDict[tuple[Any, ...], tuple[bytes, dict[str, Any], float]] = OrderedDict()
_TTS_CACHE_BYTES = 0


def clear_tts_cache() -> None:
    global _TTS_CACHE_BYTES
    with _TTS_CACHE_LOCK:
        _TTS_CACHE.clear()
        _TTS_CACHE_BYTES = 0


def tts_cache_stats() -> dict[str, Any]:
    with _TTS_CACHE_LOCK:
        return {"entries": len(_TTS_CACHE), "bytes": _TTS_CACHE_BYTES}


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


def _cancel_session(sess: TtsChunkSession) -> None:
    sess.cancelled.set()
    for ev in sess.events.values():
        ev.set()


def _drop_session(sn: str, sess: TtsChunkSession | None = None) -> None:
    with _SESSIONS_LOCK:
        _SESSIONS.pop(sn, None)
    if sess is not None:
        sess.cancelled.set()


def configure(
    backend: Any, *, header_per_chunk: bool = True, chunk_max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
    first_chunk_max_chars: int | None = None, single_chunk_max_chars: int | None = None,
    chunk_late_s: float = DEFAULT_CHUNK_LATE_S, session_ttl_s: float = DEFAULT_SESSION_TTL_S,
    cold_start_leading_silence_ms: int | None = None, cold_start_idle_s: float | None = None,
    policy_resolver: Any = None, portal: Any = None,
) -> None:
    global BACKEND, HEADER_PER_CHUNK, CHUNK_MAX_CHARS, FIRST_CHUNK_MAX_CHARS, SINGLE_CHUNK_MAX_CHARS, CHUNK_LATE_S, SESSION_TTL_S, POLICY_RESOLVER, PORTAL, COLD_START_LEADING_SILENCE_MS, COLD_START_IDLE_S
    BACKEND, POLICY_RESOLVER, PORTAL = backend, policy_resolver, portal
    HEADER_PER_CHUNK = bool(header_per_chunk)
    CHUNK_MAX_CHARS = max(10, int(chunk_max_chars))
    FIRST_CHUNK_MAX_CHARS = min(DEFAULT_FIRST_CHUNK_MAX_CHARS, CHUNK_MAX_CHARS) if first_chunk_max_chars is None else max(10, min(int(first_chunk_max_chars), CHUNK_MAX_CHARS))
    SINGLE_CHUNK_MAX_CHARS = (DEFAULT_SINGLE_CHUNK_MAX_CHARS if CHUNK_MAX_CHARS >= DEFAULT_SINGLE_CHUNK_MAX_CHARS else 0) if single_chunk_max_chars is None else max(0, int(single_chunk_max_chars))
    CHUNK_LATE_S, SESSION_TTL_S = max(0.05, float(chunk_late_s)), max(1.0, float(session_ttl_s))
    COLD_START_LEADING_SILENCE_MS = env_cold_start_leading_silence_ms() if cold_start_leading_silence_ms is None else max(0, int(cold_start_leading_silence_ms))
    COLD_START_IDLE_S = env_cold_start_idle_s() if cold_start_idle_s is None else max(0.0, float(cold_start_idle_s))
    clear_sessions()
    clear_tts_cache()
    clear_open_mic_silence()
    clear_device_playback_history()


def clear_sessions() -> None:
    with _SESSIONS_LOCK:
        for sess in _SESSIONS.values():
            _cancel_session(sess)
        _SESSIONS.clear()


def session_count() -> int:
    with _SESSIONS_LOCK:
        return len(_SESSIONS)


def evict_expired_sessions(now: float | None = None) -> int:
    cur = time.monotonic() if now is None else now
    with _SESSIONS_LOCK:
        expired_keys = [sn for sn, sess in _SESSIONS.items() if (cur - sess.last_access) > SESSION_TTL_S]
        for sn in expired_keys:
            _cancel_session(_SESSIONS.pop(sn))
    return len(expired_keys)


def gbk_byte_len(text: str) -> int:
    return len((text or "").encode("gbk", errors="replace"))


def _has_speakable(text: str) -> bool:
    return bool(_HAS_SPEAKABLE_RX.search(text or ""))


def split_tts_chunks(
    text: str, max_chars: int | None = None, *, first_max_chars: int | None = None, single_max_chars: int | None = None,
) -> list[str]:
    """Split text into sentence-aligned chunks targeting <= first_max_chars then <= max_chars (design §8)."""
    limit = max(10, int(CHUNK_MAX_CHARS if max_chars is None else max_chars))
    first_limit = (FIRST_CHUNK_MAX_CHARS if max_chars is None else limit) if first_max_chars is None else max(10, min(int(first_max_chars), limit))
    single_limit = (SINGLE_CHUNK_MAX_CHARS if max_chars is None else 0) if single_max_chars is None else max(0, int(single_max_chars))

    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if single_limit > 0 and len(cleaned) <= single_limit:
        return [cleaned]

    clauses: list[str] = []
    pending_prefix = ""
    for cl in (_split_clauses(cleaned) or [cleaned]):
        if not _has_speakable(cl):
            if clauses:
                clauses[-1] = clauses[-1] + cl
            else:
                pending_prefix += cl
        else:
            clauses.append(pending_prefix + cl if pending_prefix else cl)
            pending_prefix = ""
    if pending_prefix:
        if clauses:
            clauses[-1] = clauses[-1] + pending_prefix
        else:
            clauses.append(pending_prefix)

    chunks, buf = [], ""
    for cl in clauses:
        cur_limit = first_limit if not chunks else limit
        if len(cl) > cur_limit:
            if buf:
                chunks.append(buf)
                buf, cur_limit = "", limit
            while cl:
                piece, cl = cl[:cur_limit], cl[cur_limit:]
                if _has_speakable(piece) or not chunks:
                    chunks.append(piece)
                else:
                    chunks[-1] = chunks[-1] + piece
            continue
        if not buf or len(buf) + len(cl) <= cur_limit:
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
    if raw_tex and (_PCT_HEX.search(raw_tex) or "+" in raw_tex):
        return urllib.parse.unquote_plus(raw_tex, encoding=_COD_CHARSET.get(str(cod or "2"), "utf-8"), errors="replace")
    return raw_tex or ""


def _tts_json_error(err_no: int, err_msg: str) -> Response:
    body = json.dumps({"err_no": int(err_no), "err_msg": str(err_msg)}, ensure_ascii=False).encode("utf-8")
    return Response(200, body, "application/json")


def _log_provider_error(provider: str, code: str, detail: str, *, sn: str = "", idx: int | None = None) -> None:
    LOG.write({"kind": "provider_error", "role": "tts", "provider": provider or "unknown", "code": code, "detail": detail[:200], "sn": sn, "idx": idx})


def _chunk_error_response(req: Any, exc: BaseException, *, sn: str, idx: int) -> Response:
    if isinstance(exc, TtsProviderError):
        req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider=exc.provider, tts_error=exc.code)
        _log_provider_error(exc.provider, exc.code, exc.message, sn=sn, idx=idx)
        return _tts_json_error(ERR_PROVIDER_FAILED, f"provider_error: {exc.code}")
    prov = getattr(BACKEND, "name", "unknown")
    code = type(exc).__name__
    req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider=prov, tts_error=code)
    _log_provider_error(prov, code, str(exc), sn=sn, idx=idx)
    return _tts_json_error(ERR_PROVIDER_FAILED, f"provider_error: {code}")


def _chunk_ok_response(req: Any, audio: bytes, meta: dict[str, Any], *, sn: str, req_idx: int, total: int) -> Response:
    is_last = req_idx == total
    resp_idx = -total if is_last else req_idx
    percent = 100 if is_last else max(1, min(99, int(round(req_idx * 100.0 / total))))
    req.note.update(meta)
    req.note.update(total_chunks=total, resp_idx=resp_idx, header_per_chunk=HEADER_PER_CHUNK)
    head = json.dumps({"err_no": 0, "sn": sn, "idx": resp_idx, "percent": percent}).encode("utf-8")
    return Response(200, SEP + head + SEP + audio + SEP, "multipart/form-data; boundary=--BD**TTS++LIB")


def _is_tts_cache_allowed(chunk_text: str, params: dict[str, Any]) -> bool:
    if not TTS_CACHE_ENABLED or TTS_CACHE_MAX_ENTRIES <= 0 or TTS_CACHE_MAX_BYTES <= 0:
        return False
    if params.get("_probe") or params.get("_bypass_cache"):
        return False
    if len((chunk_text or "").strip()) > TTS_CACHE_MAX_CHARS:
        return False
    if PORTAL is not None:
        portal_tts_cfg = getattr(getattr(PORTAL, "cfg", None), "tts", None)
        if portal_tts_cfg is not None and not bool(getattr(portal_tts_cfg, "cache_enabled", True)):
            return False
    tts_mode = str(params.get("_tts_mode") or "")
    if tts_mode not in ("byok_gemini_ai_studio", "slot_cmsgw_relay", "slot_gcp_vertex", "slot_vertex_oauth"):
        if BACKEND is not None and getattr(BACKEND, "cache_enabled", True) is False:
            return False
    return True


def _build_tts_cache_key(chunk_text: str, params: dict[str, Any], chunk_idx: int, *, is_last: bool = True) -> tuple[Any, ...]:
    spd_raw = params.get("_speed")
    try:
        spd_key = f"{float(spd_raw):.4f}" if spd_raw is not None and spd_raw != "" else ""
    except (TypeError, ValueError):
        spd_key = str(spd_raw)
    byok_key = str(params.get("_byok_api_key") or "").strip()
    byok_base = str(params.get("_byok_base_url") or "").strip().rstrip("/")
    byok_scope = hashlib.sha256(f"{byok_key}|{byok_base}".encode("utf-8")).hexdigest()[:16] if byok_key else ""
    target = params.get("_tts_target")
    target_scope: tuple[Any, ...] | None = None
    if target is not None:
        cred_raw = f"{getattr(target, 'sa_json', '')}|{getattr(target, 'ed25519_private_key_pem', '')}|{getattr(target, 'bearer_token', '')}|{getattr(target, 'oauth_cred_hash', '')}".encode("utf-8")
        target_scope = (
            str(getattr(target, "mode", "") or ""),
            str(getattr(target, "owner_user_id", "") or ""),
            str(getattr(target, "provider_id", "") or ""),
            str(getattr(target, "slot_id", "") or ""),
            str(getattr(target, "gcp_project", "") or ""),
            str(getattr(target, "gcp_location", "") or ""),
            str(getattr(target, "base_url", "") or ""),
            str(getattr(target, "client_id", "") or ""),
            str(getattr(target, "auth_mode", "") or ""),
            str(getattr(target, "account_mode", "") or ""),
            str(getattr(target, "pinned_account_id", "") or ""),
            hashlib.sha256(cred_raw).hexdigest()[:16],
        )
    backend_scope = (
        id(BACKEND),
        str(getattr(BACKEND, "name", "") or ""),
        str(getattr(BACKEND, "model", "") or ""),
        str(getattr(BACKEND, "voice", "") or ""),
        getattr(BACKEND, "tts_speed", None),
    ) if BACKEND is not None else None
    return (
        chunk_text,
        bool(chunk_idx > 1 and not HEADER_PER_CHUNK),
        str(params.get("aue") or "2"),
        str(params.get("rate") or ""),
        str(params.get("_voice") or params.get("voice") or ""),
        spd_key,
        str(params.get("per") or ""),
        str(params.get("spd") or ""),
        str(params.get("pit") or ""),
        str(params.get("vol") or ""),
        str(params.get("_tts_mode") or ""),
        str(params.get("_tenant_id") or ""),
        str(params.get("_resolved_devid") or params.get("deviceid") or params.get("devid") or ""),
        str(params.get("_tts_provider_id") or ""),
        str(params.get("_tts_slot_id") or ""),
        byok_scope,
        target_scope,
        backend_scope,
        bool(params.get("_allow_sherpa_fallback")),
        round(float(params.get("_leading_silence_s") or 0.0), 3) if chunk_idx == 1 else 0.0,
        round(float(params.get("_trailing_silence_s") or 0.0), 3) if is_last else 0.0,
    )


def _synthesize_one(chunk_text: str, params: dict[str, Any], chunk_idx: int, *, is_last: bool = True) -> tuple[bytes, dict[str, Any]]:
    global _TTS_CACHE_BYTES
    can_cache = _is_tts_cache_allowed(chunk_text, params)
    cache_key = _build_tts_cache_key(chunk_text, params, chunk_idx, is_last=is_last) if can_cache else None
    if cache_key is not None:
        now = time.monotonic()
        with _TTS_CACHE_LOCK:
            hit = _TTS_CACHE.get(cache_key)
            if hit is not None:
                c_audio, c_meta, c_ts = hit
                if TTS_CACHE_TTL_S > 0 and (now - c_ts) > TTS_CACHE_TTL_S:
                    _TTS_CACHE.pop(cache_key, None)
                    _TTS_CACHE_BYTES = max(0, _TTS_CACHE_BYTES - len(c_audio))
                else:
                    _TTS_CACHE.move_to_end(cache_key)
                    return c_audio, {**c_meta, "tts_cached": True, "tts_ms": 0.0}

    tts_mode = str(params.get("_tts_mode") or "")
    if tts_mode in ("slot_cmsgw_relay", "slot_gcp_vertex", "slot_vertex_oauth") and params.get("_byok_portal") is not None:
        try:
            audio, meta = params["_byok_portal"].synthesize_byok_gemini_tts(chunk_text, params)
        except TtsProviderError as exc:
            if getattr(exc, "code", "") in ("OAUTH_TOKEN_REVOKED", "OAUTH_PROJECT_REQUIRED"):
                raise  # DD-3/DD-7: revoked OAuth or empty project fails closed, never Sherpa
            if BACKEND is not None and getattr(BACKEND, "name", "") in ("sherpa_vits", "sherpa_local") and params.get("_allow_sherpa_fallback"):
                _log_provider_error(exc.provider, exc.code, str(exc.message or ""), sn=str(params.get("sn") or ""), idx=chunk_idx)
                audio, meta = BACKEND.synthesize_tts(chunk_text, params)
                meta = {**meta, "tts_fallback_from": exc.provider, "tts_fallback_error": f"{exc.code}: {str(exc.message or '')[:160]}"}
            else:
                raise
    elif params.get("_byok_api_key"):
        if BACKEND is not None and getattr(BACKEND, "supports_byok_gemini", False):
            audio, meta = BACKEND.synthesize_tts(chunk_text, params)
        elif params.get("_byok_portal") is not None:
            audio, meta = params["_byok_portal"].synthesize_byok_gemini_tts(chunk_text, params)
        else:
            raise TtsProviderError("byok_unsupported", "active TTS backend does not support Gemini BYOK", provider=getattr(BACKEND, "name", "unknown"))
    else:
        if BACKEND is None:
            raise TtsProviderError("backend_missing", "TTS backend is not configured", provider="none")
        if hasattr(BACKEND, "synthesize_tts"):
            audio, meta = BACKEND.synthesize_tts(chunk_text, params)
        else:
            audio, meta = BACKEND.synthesize(chunk_text, params), {"tts_engine": getattr(BACKEND, "name", "unknown")}
    sample_rate = int(getattr(BACKEND, "sample_rate", 16000) or 16000)
    eff_aue = str(params.get("aue") or "2")
    if chunk_idx == 1 and (lead_s := float(params.get("_leading_silence_s") or 0.0)) > 0:
        audio, meta = prepend_leading_silence(audio, meta, aue=eff_aue, silence_s=lead_s, sample_rate=sample_rate)
    if is_last and (trail_s := float(params.get("_trailing_silence_s") or 0.0)) > 0:
        audio, meta = apply_trailing_silence(audio, meta, aue=eff_aue, silence_s=trail_s, sample_rate=sample_rate)
    if chunk_idx > 1 and not HEADER_PER_CHUNK and audio.startswith(KRATOS_HEADER):
        audio = audio[len(KRATOS_HEADER):]
    clean_meta = {k: v for k, v in meta.items() if not str(k).startswith("_")}
    if cache_key is not None and not meta.get("tts_fallback_from") and audio and len(audio) <= TTS_CACHE_MAX_BYTES:
        now = time.monotonic()
        with _TTS_CACHE_LOCK:
            if (old := _TTS_CACHE.get(cache_key)) is not None:
                _TTS_CACHE_BYTES = max(0, _TTS_CACHE_BYTES - len(old[0]))
            _TTS_CACHE[cache_key] = (audio, dict(clean_meta), now)
            _TTS_CACHE.move_to_end(cache_key)
            _TTS_CACHE_BYTES += len(audio)
            while len(_TTS_CACHE) > TTS_CACHE_MAX_ENTRIES or _TTS_CACHE_BYTES > TTS_CACHE_MAX_BYTES:
                _, (ev_audio, _, _) = _TTS_CACHE.popitem(last=False)
                _TTS_CACHE_BYTES = max(0, _TTS_CACHE_BYTES - len(ev_audio))
    return audio, clean_meta


def _background_synthesize(sess: TtsChunkSession) -> None:
    total = len(sess.chunks)
    for c_idx in range(2, total + 1):
        if sess.cancelled.is_set():
            break
        try:
            sess.results[c_idx] = _synthesize_one(sess.chunks[c_idx - 1], sess.params, c_idx, is_last=(c_idx == total))
        except Exception as exc:
            sess.errors[c_idx] = exc
        finally:
            sess.events[c_idx].set()


def _parse_int_idx(raw_idx: Any) -> int | None:
    try:
        return None if raw_idx is None else int(str(raw_idx).strip())
    except (TypeError, ValueError):
        return None


def _resolve_req_params(req: Any, form: dict[str, Any], sn: str) -> tuple[dict[str, Any], Response | None]:
    req_params = dict(form)
    if PORTAL is not None:
        local_sherpa = BACKEND is not None and getattr(BACKEND, "name", "") in ("sherpa_vits", "sherpa_local")
        policy, tts_target = None, None
        try:
            policy, tts_target = PORTAL.resolve_tts_execution(form=req_params)
        except Exception as exc:
            if is_quota_error(exc):
                if local_sherpa and getattr(exc, "code", "") != "OAUTH_PROJECT_REQUIRED":  # DD-7: empty project never falls back to Sherpa
                    req_params["_tts_mode"], req_params["_allow_sherpa_fallback"] = "sherpa_local", True
                else:
                    code = str(getattr(exc, "code", "QUOTA_ERROR"))
                    req.note.update(err_no=ERR_PROVIDER_FAILED, tts_provider="portal_quota", tts_error=code)
                    _log_provider_error("portal_quota", code, str(getattr(exc, "message", exc)), sn=sn, idx=1)
                    return req_params, _tts_json_error(ERR_PROVIDER_FAILED, f"quota_error: {code}")
        if policy is not None:
            if policy.tts_voice and "_voice" not in req_params:
                req_params["_voice"] = policy.tts_voice
            if policy.tts_speed is not None and "_speed" not in req_params:
                req_params["_speed"] = policy.tts_speed
            if getattr(policy, "owner_user_id", None):
                req_params["_tenant_id"] = str(policy.owner_user_id)
            if getattr(policy, "devid", None):
                req_params["_resolved_devid"] = str(policy.devid)
            if getattr(policy, "tts_provider", None):
                req_params["_tts_provider_id"] = str(policy.tts_provider)
            if getattr(policy, "tts_slot_id", None):
                req_params["_tts_slot_id"] = str(policy.tts_slot_id)
        if tts_target is not None:
            req_params["_tts_mode"] = tts_target.mode
            if getattr(tts_target, "owner_user_id", None):
                req_params["_tenant_id"] = str(tts_target.owner_user_id)
            if getattr(tts_target, "provider_id", None):
                req_params["_tts_provider_id"] = str(tts_target.provider_id)
            if getattr(tts_target, "slot_id", None):
                req_params["_tts_slot_id"] = str(tts_target.slot_id)
            if tts_target.mode == "byok_gemini_ai_studio":
                req_params["_byok_api_key"], req_params["_byok_base_url"], req_params["_byok_portal"] = tts_target.api_key, tts_target.base_url, PORTAL
            elif tts_target.mode in ("slot_cmsgw_relay", "slot_gcp_vertex", "slot_vertex_oauth"):
                req_params["_tts_target"], req_params["_byok_portal"] = tts_target, PORTAL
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
    return req_params, None


@route("tts", "POST", r"/text2audio")
def text2audio(req):
    evict_expired_sessions()
    f = req.form
    sn, req_idx, raw_tex = str(f.get("sn") or "").strip(), _parse_int_idx(f.get("idx")), f.get("tex", "")
    tex = _decode_tex(raw_tex, f.get("cod", "2"))
    req.note.update(idx=f.get("idx"), sn=sn, tex_len=len(raw_tex), tex_decoded_len=len(tex), aue=f.get("aue"), rate=f.get("rate"))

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
        req_params, quota_err = _resolve_req_params(req, f, sn)
        if quota_err is not None:
            return quota_err
        req_dev = str(req_params.get("_resolved_devid") or req_params.get("deviceid") or req_params.get("devid") or req_params.get("cuid") or "").strip()
        dev_key = req_dev or "_default"
        req_params["_dev_key"] = dev_key
        if (lead_s := check_cold_start_silence(dev_key, idle_s=COLD_START_IDLE_S, leading_silence_s=COLD_START_LEADING_SILENCE_MS / 1000.0)) > 0:
            req_params["_leading_silence_s"] = lead_s
        if (silence_s := pop_open_mic_silence(tex, devid=req_dev)) > 0:
            req_params["_trailing_silence_s"] = silence_s
        total, now = len(chunks), time.monotonic()
        sess = TtsChunkSession(sn=sn, chunks=chunks, params=req_params, created_at=now, last_access=now, events={i: threading.Event() for i in range(1, total + 1)})
        if total > 1:
            with _SESSIONS_LOCK:
                if (prev := _SESSIONS.pop(sn, None)) is not None:
                    _cancel_session(prev)
                _SESSIONS[sn] = sess
            threading.Thread(target=_background_synthesize, args=(sess,), name=f"baoserver-tts-{sn[:12]}", daemon=True).start()
        try:
            audio, meta = _synthesize_one(chunks[0], sess.params, 1, is_last=(total == 1))
        except Exception as exc:
            if total > 1:
                _drop_session(sn, sess)
            return _chunk_error_response(req, exc, sn=sn, idx=1)
        touch_device_playback(dev_key)
        return _chunk_ok_response(req, audio, meta, sn=sn, req_idx=1, total=total)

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
    if not sess.events[req_idx].wait(timeout=CHUNK_LATE_S):
        req.note.update(err_no=ERR_CHUNK_LATE, tts_error="tts_chunk_late", tts_chunk_late=True, total_chunks=total)
        LOG.write({"kind": "tts_chunk_late", "role": "tts", "sn": sn, "idx": req_idx, "total_chunks": total, "chunk_late_s": CHUNK_LATE_S})
        return _tts_json_error(ERR_CHUNK_LATE, f"tts_chunk_late waiting for chunk {req_idx}/{total}")
    if req_idx in sess.errors:
        err = sess.errors[req_idx]
        _drop_session(sn, sess)
        return _chunk_error_response(req, err, sn=sn, idx=req_idx)
    audio, meta = sess.results[req_idx]
    dev_key = str(sess.params.get("_dev_key") or sess.params.get("_resolved_devid") or sess.params.get("deviceid") or sess.params.get("devid") or "_default")
    if req_idx == total:
        _drop_session(sn, sess)
    touch_device_playback(dev_key)
    return _chunk_ok_response(req, audio, meta, sn=sn, req_idx=req_idx, total=total)


_PENDING_TTS_BROADCASTS: deque[tuple[str, bool, str, str, float]] = deque(maxlen=64)
_PENDING_TTS_LOCK = threading.Lock()
_TTS_END_TIMERS: dict[str, threading.Timer] = {}
TTS_BROADCAST_WINDOW_MIN_S = 2.0
TTS_BROADCAST_WINDOW_MAX_S = 15.0
TTS_BROADCAST_WINDOW_SCALE_S = 0.25
YT_PREVIEW_SENTINEL_PREFIX = "__bao_yt_preview__:"
_PENDING_YT_PREVIEWS: deque[tuple[str, str, str, bool, bool, str, int | None, float]] = deque(maxlen=64)
_PENDING_PREVIEW_LOCK = threading.Lock()


def _schedule_tts_broadcast_end(portal: Any, devid: str, spoken_len: int) -> None:
    actor = getattr(portal, "playback_actor", None) if portal is not None else None
    clean_dev = (devid or "").strip()
    if actor is None or not clean_dev:
        return
    try:
        expected_epoch = actor.current_epoch_id(clean_dev)
    except Exception:
        expected_epoch = None
    win_s = max(float(TTS_BROADCAST_WINDOW_MIN_S), min(float(TTS_BROADCAST_WINDOW_MAX_S), 1.0 + max(0, spoken_len) * float(TTS_BROADCAST_WINDOW_SCALE_S)))

    def _finish() -> None:
        with _PENDING_TTS_LOCK:
            _TTS_END_TIMERS.pop(clean_dev, None)
        try:
            if expected_epoch is None or actor.is_epoch_current(clean_dev, expected_epoch):
                actor.interrupt_end(clean_dev, "tts_broadcast", source="tts_broadcast")
        except Exception:
            pass

    tmr = threading.Timer(win_s, _finish)
    tmr.daemon = True
    with _PENDING_TTS_LOCK:
        old = _TTS_END_TIMERS.pop(clean_dev, None)
        if old is not None:
            old.cancel()
        _TTS_END_TIMERS[clean_dev] = tmr
    tmr.start()


def register_pending_yt_preview(
    text_sentinel: str,
    audio_url: str,
    *,
    title: str = "",
    ttl_s: float = 30.0,
    has_next: bool = False,
    open_mic: bool = False,
    devid: str = "",
    epoch_id: int | None = None,
) -> None:
    """Register an ephemeral sentinel so action=13 /text-asr/v1 serves direct audio without TTS/LLM."""
    clean_sentinel, clean_url = (text_sentinel or "").strip(), (audio_url or "").strip()
    if not clean_sentinel.startswith(YT_PREVIEW_SENTINEL_PREFIX) or not clean_url:
        return
    exp = time.monotonic() + max(5.0, float(ttl_s))
    eff_epoch = None if epoch_id is None else int(epoch_id)
    with _PENDING_PREVIEW_LOCK:
        _PENDING_YT_PREVIEWS.append((clean_sentinel, clean_url, str(title or "").strip(), bool(has_next), bool(open_mic), (devid or "").strip(), eff_epoch, exp))


def _pop_pending_yt_preview_ctx(text: str) -> tuple[str, tuple[str, str, bool, bool, str, int | None] | None]:
    if not (clean := (text or "").strip()):
        return "miss", None
    now = time.monotonic()
    actor = getattr(PORTAL, "playback_actor", None) if PORTAL is not None else None
    with _PENDING_PREVIEW_LOCK:
        kept: list[tuple[str, str, str, bool, bool, str, int | None, float]] = []
        matched: tuple[str, str, bool, bool, str, int | None] | None = None
        saw_stale = False
        for item_sentinel, audio_url, title, has_next, open_mic, item_devid, item_epoch_id, exp in _PENDING_YT_PREVIEWS:
            if exp <= now:
                continue
            if matched is None and item_sentinel == clean:
                if actor is not None and item_devid and item_epoch_id is not None:
                    try:
                        if not actor.is_epoch_current(item_devid, item_epoch_id):
                            saw_stale = True
                            continue
                    except Exception:
                        pass
                matched = (audio_url, title, has_next, open_mic, item_devid, item_epoch_id)
                continue
            kept.append((item_sentinel, audio_url, title, has_next, open_mic, item_devid, item_epoch_id, exp))
        _PENDING_YT_PREVIEWS.clear()
        _PENDING_YT_PREVIEWS.extend(kept)
        if matched is not None:
            return "hit", matched
        return ("stale" if saw_stale else "miss"), None


def _pop_pending_yt_preview(text: str) -> tuple[str, str, bool, bool] | None:
    st, hit = _pop_pending_yt_preview_ctx(text)
    if st != "hit" or hit is None:
        return None
    return hit[0], hit[1], hit[2], hit[3]


def _consume_pending_yt_preview(text: str) -> tuple[str, str, bool] | None:
    hit = _pop_pending_yt_preview(text)
    return (hit[0], hit[1], hit[2]) if hit is not None else None


def register_pending_tts_broadcast(
    text: str, *, ttl_s: float = 60.0, open_mic: bool = False, devid: str = "", source_kind: str = "tts_broadcast",
) -> None:
    """Record a recent Portal tts_broadcast text so action=13 /text-asr/v1 speaks it verbatim."""
    if clean := (text or "").strip():
        if open_mic:
            clean = clean.replace("确认", "確認")
        exp = time.monotonic() + max(5.0, float(ttl_s))
        with _PENDING_TTS_LOCK:
            _PENDING_TTS_BROADCASTS.append((clean, bool(open_mic), (devid or "").strip(), str(source_kind or "tts_broadcast"), exp))


def _pop_pending_tts_broadcast_ctx(text: str) -> tuple[bool, bool, str, str]:
    if not (clean := (text or "").strip()):
        return False, False, "", "tts_broadcast"
    now = time.monotonic()
    with _PENDING_TTS_LOCK:
        kept: list[tuple[str, bool, str, str, float]] = []
        matched, open_mic, hit_dev, hit_src = False, False, "", "tts_broadcast"
        for item_text, item_open_mic, item_devid, item_src, exp in _PENDING_TTS_BROADCASTS:
            if exp <= now:
                continue
            if not matched and item_text == clean:
                matched, open_mic, hit_dev, hit_src = True, bool(item_open_mic), item_devid, item_src
                continue
            kept.append((item_text, item_open_mic, item_devid, item_src, exp))
        _PENDING_TTS_BROADCASTS.clear()
        _PENDING_TTS_BROADCASTS.extend(kept)
        return matched, open_mic, hit_dev, hit_src


def _pop_pending_tts_broadcast(text: str) -> tuple[bool, bool]:
    m, om, _, _ = _pop_pending_tts_broadcast_ctx(text)
    return m, om


def _consume_pending_tts_broadcast(text: str) -> bool:
    return _pop_pending_tts_broadcast(text)[0]


@route("tts", "POST", r"/text-asr/v1")
def text_asr(req):
    try:
        body = json.loads(req.body or b"{}")
    except Exception:
        body = {}
    sid, text = str(body.get("sid", "")), body.get("text") or ""
    clean_text = str(text).strip()
    body_devid = str(body.get("deviceid") or body.get("device_id") or "").strip()
    req.note.update(json_keys=sorted(body), text_len=len(text))
    actor = getattr(PORTAL, "playback_actor", None) if PORTAL is not None else None
    eff_dev = body_devid
    open_mic = False
    pv_status, pv_hit = _pop_pending_yt_preview_ctx(clean_text)
    if pv_status == "hit" and pv_hit is not None:
        audio_url, preview_title, has_next, open_mic, pv_devid, _ = pv_hit
        eff_dev = pv_devid or body_devid
        if actor is not None and eff_dev:
            try:
                actor.mark_preload_window(eff_dev)
            except Exception:
                pass
        reply = {"kind": "play", "audio_url": audio_url, "text": "", "domain": "music", "intent": "play_audio", "title": preview_title, "has_next": bool(has_next)}
        req.note["reply_kind"] = "yt_preview"
    elif pv_status == "stale":
        reply = {"kind": "none", "domain": "music", "intent": "noop"}
        req.note["reply_kind"] = "yt_preview_stale"
    elif clean_text.startswith(YT_PREVIEW_SENTINEL_PREFIX):
        reply = {"kind": "none", "domain": "music", "intent": "noop"}
        req.note["reply_kind"] = "yt_preview_expired"
    elif (tts_hit := _pop_pending_tts_broadcast_ctx(text))[0]:
        open_mic, tts_devid, tts_src = bool(tts_hit[1]), tts_hit[2], tts_hit[3]
        eff_dev = tts_devid or body_devid
        spoken = clean_text.replace("确认", "確認") if open_mic else clean_text
        if actor is not None and eff_dev:
            try:
                actor.mark_preload_window(eff_dev)
                if tts_src == "tts_broadcast":
                    cur_intr = str(actor.get_snapshot(eff_dev, hydrate=False).get("interrupt_state") or "none")
                    if cur_intr not in ("tts_broadcast", "alarm_nag"):
                        actor.interrupt_start(eff_dev, "tts_broadcast", source="tts_broadcast")
                    _schedule_tts_broadcast_end(PORTAL, eff_dev, len(spoken))
            except Exception:
                pass
        reply = {"kind": "speak", "domain": "chat", "intent": "chat", "text": spoken}
        req.note["reply_kind"] = "tts_broadcast"
    else:
        reply = nlu.HOOK.handle(make_utterance(sid, "text_query", text))
        req.note["reply_kind"] = reply.get("kind")
    ip = nlu.build_intent_protocol(reply, sid, text)
    ans_type = str((ip.get("answer") or {}).get("type") or "").upper() if isinstance(ip.get("answer"), dict) else ""
    eff_open_mic = bool(open_mic) and ans_type != "A"
    if open_mic and ans_type == "A":
        req.note["open_mic_suppressed_for_audio"] = True
    if eff_open_mic:
        ip["is_middle_result"] = 1
        ip["is_timeout"] = 1
        if isinstance(ip.get("answer"), dict) and ip["answer"].get("text"):
            spoken_ans = str(ip["answer"]["text"]).replace("确认", "確認")
            ip["answer"]["text"] = spoken_ans
            record_open_mic_silence(spoken_ans, devid=eff_dev)
    req.note["open_mic"] = eff_open_mic
    LOG.write({
        "kind": "text_asr_open_mic", "role": "tts", "sid": sid, "reply_kind": req.note.get("reply_kind"),
        "answer_type": ans_type or None, "open_mic": eff_open_mic,
        "is_middle_result": ip.get("is_middle_result"), "is_timeout": ip.get("is_timeout"),
    })
    return json_resp({
        "asr_param": {"sid": sid, "err_no": 0, "status": 3, "end_flag": 1, "cpid": 0, "single_round_sn": "", "single_round_end_flag": 1},
        "asr_content": {"nbest": [text], "resource": json.dumps(ip, ensure_ascii=False), "backend": ""},
    })
