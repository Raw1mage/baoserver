"""Vertex AI Gemini TTS provider (A32, design §6, D-4/D-7 strict no fallback)."""
from __future__ import annotations

import array
import base64
from collections import OrderedDict
import hashlib
import json
import math
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.codec.kratos_opus import FRAME_SAMPLES, SAMPLE_RATE
from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.providers.tts.base import BaseTtsProvider, TtsProviderError, TtsResult
from baoserver.providers.tts.pcm_postprocess import (
    adjust_pcm_tempo,
    resolve_tts_speed,
    trim_excessive_silence_pcm,
)
from baoserver.providers.tts.resampler import parse_vertex_tts_response, resample_pcm_s16le
from baoserver.providers.vertex_auth import mint_gcp_sa_access_token
from baoserver.providers.vertex_transport import (
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_CMSGW_TOKEN_FILE,
    DEFAULT_ED25519_KEY_FILE,
    DEFAULT_ENDPOINT_TEMPLATE,
    DEFAULT_MAX_RESPONSE_BYTES,
    PINNED_GCP_PROJECT,
    VertexGenerateContentClient,
    VertexTransportError,
    build_vertex_generate_content_url,
    resolve_vertex_location,
)

DEFAULT_VERTEX_PROJECT = PINNED_GCP_PROJECT
DEFAULT_VERTEX_LOCATION = "us-central1"
DEFAULT_VERTEX_MODEL = "gemini-2.5-flash-preview-tts"
DEFAULT_VERTEX_VOICE = "Kore"
DEFAULT_GCP_SA_FILE = "/etc/baoserver/gcp-sa.json"
DEFAULT_TTS_TRANSPORT = "vertex_sa"
ALLOWED_TTS_TRANSPORTS: tuple[str, ...] = ("cmsgw_relay", "vertex_sa", "vertex_oauth")
OAUTH_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"


def _build_tts_prompt(clean_text: str) -> str:
    """Wrap transcript with explicit read-aloud framing to prevent dramatic pauses or self-direction."""
    return (
        "Read aloud the following transcript clearly at a steady, natural pace "
        "with no extra pauses, filler, or trailing silence.\n\n"
        f"#### TRANSCRIPT\n{clean_text}"
    )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_rs256(signing_input: bytes, private_key_pem: str) -> bytes:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as e:
        raise TtsProviderError("auth_dependency_missing", "cryptography package is required for RS256 service-account JWT signing", provider="vertex_gemini") from e
    try:
        key_obj = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
        return key_obj.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception as e:
        raise TtsProviderError("auth_sign_error", f"failed to sign service-account JWT: {type(e).__name__}: {e}", provider="vertex_gemini") from e


def _default_http_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as e:
        try:
            return int(e.code), e.read()
        except Exception:
            return int(e.code), b""
    except (TimeoutError, socket.timeout) as e:
        raise TtsProviderError("timeout", f"Vertex HTTP timeout after {timeout_s}s: {e}", provider="vertex_gemini") from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        code = "timeout" if isinstance(reason, (TimeoutError, socket.timeout)) else "network_error"
        msg = f"Vertex HTTP timeout after {timeout_s}s: {reason}" if code == "timeout" else f"Vertex HTTP request failed: {reason}"
        raise TtsProviderError(code, msg, provider="vertex_gemini") from e


class VertexGeminiTtsProvider(BaseTtsProvider):
    """Vertex AI Gemini TTS provider (`cmsgw_relay` Mode A or `vertex_sa` JWT) with bounded cache."""

    name = "vertex_gemini"
    supports_byok_gemini = True

    def __init__(
        self, *, transport: str | None = None, project: str = DEFAULT_VERTEX_PROJECT, location: str = DEFAULT_VERTEX_LOCATION,
        model: str = DEFAULT_VERTEX_MODEL, voice: str = DEFAULT_VERTEX_VOICE, timeout_s: float = 8.0,
        gcp_sa_file: str = DEFAULT_GCP_SA_FILE, gcp_sa_json: str = "", cmsgw_base_url: str = "",
        cmsgw_client_id: str = DEFAULT_CLIENT_ID, cmsgw_auth_mode: str = DEFAULT_AUTH_MODE,
        cmsgw_ed25519_key_file: str = DEFAULT_ED25519_KEY_FILE, cmsgw_ed25519_key_pem: str = "",
        cmsgw_token_file: str = DEFAULT_CMSGW_TOKEN_FILE, cmsgw_bearer_token: str = "",
        cmsgw_account_mode: str = "pinned", cmsgw_pinned_account_id: str = "", strict_project_pin: bool = False,
        cmsgw_endpoint_template: str = DEFAULT_ENDPOINT_TEMPLATE, cmsgw_max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        vertex_client: VertexGenerateContentClient | None = None, cache_enabled: bool = True,
        cache_max_entries: int = 128, cache_max_chars: int = 40,
        tts_speed: float | None = None, ffmpeg_bin: str = "ffmpeg",
        oauth_refresh_fn: Callable[[bool], str] | None = None,
        http_post: Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]] | None = None,
    ) -> None:
        eff_transport = ("cmsgw_relay" if (vertex_client is not None or (cmsgw_base_url or "").strip()) else DEFAULT_TTS_TRANSPORT) if transport is None else (transport or "").strip().lower()
        if eff_transport not in ALLOWED_TTS_TRANSPORTS:
            raise TtsProviderError("invalid_config", f"unsupported tts.transport {transport!r}; expected one of {ALLOWED_TTS_TRANSPORTS}", provider=self.name)
        self.transport = eff_transport
        self.project = (project or "").strip() or DEFAULT_VERTEX_PROJECT
        self.location = (location or "").strip() or DEFAULT_VERTEX_LOCATION
        self.model = (model or "").strip() or DEFAULT_VERTEX_MODEL
        self.voice = (voice or "").strip() or DEFAULT_VERTEX_VOICE
        self.timeout_s = float(timeout_s)
        self.gcp_sa_json = (gcp_sa_json or "").strip()
        self.gcp_sa_file = (gcp_sa_file or "").strip() or ("" if self.gcp_sa_json else DEFAULT_GCP_SA_FILE)
        self.cmsgw_base_url = (cmsgw_base_url or "").strip()
        self.cmsgw_client_id = (cmsgw_client_id or "").strip() or DEFAULT_CLIENT_ID
        self.cmsgw_auth_mode = (cmsgw_auth_mode or "").strip().lower() or DEFAULT_AUTH_MODE
        self.cmsgw_ed25519_key_pem = (cmsgw_ed25519_key_pem or "").strip()
        self.cmsgw_ed25519_key_file = (cmsgw_ed25519_key_file or "").strip() or ("" if self.cmsgw_ed25519_key_pem else DEFAULT_ED25519_KEY_FILE)
        self.cmsgw_bearer_token = (cmsgw_bearer_token or "").strip()
        self.cmsgw_token_file = (cmsgw_token_file or "").strip() or ("" if self.cmsgw_bearer_token else DEFAULT_CMSGW_TOKEN_FILE)
        self.cmsgw_account_mode = (cmsgw_account_mode or "pinned").strip().lower() or "pinned"
        self.cmsgw_pinned_account_id = (cmsgw_pinned_account_id or "").strip()
        self.strict_project_pin = bool(strict_project_pin)
        self.cmsgw_endpoint_template = (cmsgw_endpoint_template or DEFAULT_ENDPOINT_TEMPLATE).strip()
        self.cmsgw_max_response_bytes = int(cmsgw_max_response_bytes)
        self._vertex_client = vertex_client
        self.cache_enabled = bool(cache_enabled)
        self.cache_max_entries = max(0, int(cache_max_entries))
        self.cache_max_chars = max(0, int(cache_max_chars))
        self.tts_speed = None if tts_speed is None else resolve_tts_speed(tts_speed)
        self.ffmpeg_bin = (ffmpeg_bin or "").strip() or "ffmpeg"
        self._custom_http_post = http_post
        self._oauth_refresh_fn = oauth_refresh_fn
        self._http_post = http_post or _default_http_post
        self._token_lock, self._access_token, self._token_expires_at = threading.Lock(), None, 0.0
        self._cache_lock = threading.Lock()
        self._pcm_cache: OrderedDict[tuple[str, str, str, str, str], tuple[bytes, str]] = OrderedDict()

    def _get_vertex_client(self) -> VertexGenerateContentClient:
        if self._vertex_client is not None:
            return self._vertex_client
        http_adapter = None
        if (custom_fn := self._custom_http_post) is not None:
            def _http_adapter(url: str, body: bytes, headers: dict[str, str], timeout_s: float, max_bytes: int):
                del max_bytes
                res = custom_fn(url, body, headers, timeout_s)
                return res if (isinstance(res, tuple) and len(res) == 3) else (int(res[0]), res[1], {})
            http_adapter = _http_adapter
        try:
            self._vertex_client = VertexGenerateContentClient(
                mode="cmsgw_relay", base_url=self.cmsgw_base_url, endpoint_template=self.cmsgw_endpoint_template,
                client_id=self.cmsgw_client_id, auth_mode=self.cmsgw_auth_mode,
                ed25519_key_file=self.cmsgw_ed25519_key_file, ed25519_private_key_pem=self.cmsgw_ed25519_key_pem,
                token_file=self.cmsgw_token_file, bearer_token=self.cmsgw_bearer_token,
                account_mode=self.cmsgw_account_mode, pinned_account_id=self.cmsgw_pinned_account_id,
                strict_project_pin=self.strict_project_pin, project=self.project, location=self.location,
                model=self.model, timeout_s=self.timeout_s, max_response_bytes=self.cmsgw_max_response_bytes, http_post=http_adapter,
            )
            return self._vertex_client
        except VertexTransportError as e:
            raise TtsProviderError(e.code, str(e), provider=self.name, http_status=e.http_status) from e

    def probe(self) -> tuple[bool, str | None]:
        try:
            if self.transport == "cmsgw_relay":
                return self._get_vertex_client().probe()
            if self.transport == "vertex_oauth":
                self._get_oauth_token(force=False)
                return True, None
            self._load_service_account()
            return True, None
        except Exception as e:
            return False, str(e)

    def _get_oauth_token(self, force: bool = False) -> str:
        if not callable(self._oauth_refresh_fn):
            raise TtsProviderError("OAUTH_TOKEN_REVOKED", "OAuth token refresh handler unavailable", provider=self.name, http_status=401)
        try:
            tok = str(self._oauth_refresh_fn(force) or "").strip()
        except Exception as exc:
            code = str(getattr(exc, "code", "") or "OAUTH_EXCHANGE_FAILED")
            http_st = getattr(exc, "http_status", None)
            raise TtsProviderError(code, str(exc), provider=self.name, http_status=http_st) from exc
        if not tok:
            raise TtsProviderError("OAUTH_TOKEN_REVOKED", "OAuth access token is empty", provider=self.name, http_status=401)
        return tok

    def endpoint_url(self) -> str:
        eff_loc = resolve_vertex_location(self.model, self.location, default_location=DEFAULT_VERTEX_LOCATION)
        if self.transport == "cmsgw_relay":
            return self._get_vertex_client().endpoint_url(location=eff_loc, model=self.model)
        return build_vertex_generate_content_url(self.project, self.model, eff_loc, default_location=DEFAULT_VERTEX_LOCATION)[0]

    def _load_service_account(self) -> dict[str, Any]:
        if self.gcp_sa_json:
            try:
                sa = json.loads(self.gcp_sa_json)
            except Exception as e:
                raise TtsProviderError("sa_invalid", f"failed to parse inline service account JSON: {e}", provider=self.name) from e
            if not isinstance(sa, dict) or not sa.get("client_email") or not sa.get("private_key"):
                raise TtsProviderError("sa_invalid", "inline service account JSON missing client_email/private_key", provider=self.name)
            return sa
        try:
            check_secret_file(self.gcp_sa_file, required=True)
        except SecretPermissionError as e:
            raise TtsProviderError("sa_permission", str(e), provider=self.name) from e
        except ConfigError as e:
            raise TtsProviderError("sa_missing", str(e), provider=self.name) from e
        try:
            with open(self.gcp_sa_file, encoding="utf-8") as f:
                sa = json.load(f)
        except Exception as e:
            raise TtsProviderError("sa_invalid", f"failed to parse service account JSON {self.gcp_sa_file}: {e}", provider=self.name) from e
        if not isinstance(sa, dict) or not sa.get("client_email") or not sa.get("private_key"):
            raise TtsProviderError("sa_invalid", f"service account JSON missing client_email/private_key: {self.gcp_sa_file}", provider=self.name)
        return sa

    def _get_access_token(self) -> str:
        now = time.time()
        with self._token_lock:
            if self._access_token and now < (self._token_expires_at - 120.0):
                return self._access_token
            sa = self._load_service_account()
            try:
                tok, exp_at = mint_gcp_sa_access_token(sa, http_post=self._http_post, timeout_s=self.timeout_s)
            except VertexTransportError as e:
                raise TtsProviderError(e.code, str(e), provider=self.name, http_status=e.http_status) from e
            self._access_token, self._token_expires_at = tok, exp_at
            return tok

    def _ai_studio_endpoint_url(self, base_url: str = "") -> str:
        base = (base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise TtsProviderError("invalid_config", f"invalid gemini base_url: {base!r}", provider=self.name)
        return f"{base}/v1beta/models/{urllib.parse.quote(self.model, safe='')}:generateContent"

    def _call_tts_backend(self, req_obj: dict[str, Any], clean_byok_key: str, eff_byok_base: str) -> dict[str, Any]:
        if clean_byok_key:
            url = self._ai_studio_endpoint_url(eff_byok_base)
            hdrs = {"x-goog-api-key": clean_byok_key, "Content-Type": "application/json; charset=utf-8", "Accept": "application/json"}
            try:
                status, raw = self._http_post(url, json.dumps(req_obj, ensure_ascii=False).encode("utf-8"), hdrs, self.timeout_s)
            except TtsProviderError as e:
                raise TtsProviderError(e.code, str(e.message or "").replace(clean_byok_key, "<REDACTED>"), provider=self.name, http_status=e.http_status) from e
            if status != 200:
                detail = raw.decode("utf-8", "replace")[:240].replace(clean_byok_key, "<REDACTED>")
                raise TtsProviderError(f"http_{status}", f"Gemini AI Studio TTS HTTP {status}: {detail}", provider=self.name, http_status=status)
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception as e:
                raise TtsProviderError("bad_payload", f"Gemini AI Studio TTS response is not valid JSON: {e}", provider=self.name) from e
        if self.transport == "cmsgw_relay":
            eff_loc = resolve_vertex_location(self.model, self.location, default_location=DEFAULT_VERTEX_LOCATION)
            try:
                return self._get_vertex_client().generate_content(req_obj, location=eff_loc, model=self.model, timeout_s=self.timeout_s)
            except VertexTransportError as e:
                raise TtsProviderError(e.code, str(e), provider=self.name, http_status=e.http_status) from e
        if self.transport == "vertex_oauth":
            token = self._get_oauth_token(force=False)
            body_bytes = json.dumps(req_obj, ensure_ascii=False).encode("utf-8")
            for attempt in range(2):
                hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"}
                status, raw = self._http_post(self.endpoint_url(), body_bytes, hdrs, self.timeout_s)
                if status == 401 and attempt == 0:
                    token = self._get_oauth_token(force=True)
                    continue
                if status != 200:
                    detail = raw.decode("utf-8", "replace")[:240].replace(token, "<REDACTED>")
                    raise TtsProviderError(f"http_{status}", f"Vertex TTS HTTP {status}: {detail}", provider=self.name, http_status=status)
                try:
                    return json.loads(raw.decode("utf-8"))
                except Exception as e:
                    raise TtsProviderError("bad_payload", f"Vertex TTS response is not valid JSON: {e}", provider=self.name) from e
            raise TtsProviderError("http_401", "Vertex TTS HTTP 401 after OAuth refresh retry", provider=self.name, http_status=401)
        token = self._get_access_token()
        hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"}
        status, raw = self._http_post(self.endpoint_url(), json.dumps(req_obj, ensure_ascii=False).encode("utf-8"), hdrs, self.timeout_s)
        if status != 200:
            if status == 401:
                with self._token_lock:
                    self._access_token, self._token_expires_at = None, 0.0
            raise TtsProviderError(f"http_{status}", f"Vertex TTS HTTP {status}: {raw.decode('utf-8', 'replace')[:240]}", provider=self.name, http_status=status)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise TtsProviderError("bad_payload", f"Vertex TTS response is not valid JSON: {e}", provider=self.name) from e

    def synthesize_pcm(
        self, text: str, *, voice: str | None = None, speed: float | None = None,
        bypass_cache: bool = False, byok_api_key: str | None = None, byok_base_url: str | None = None,
    ) -> TtsResult:
        eff_speed = resolve_tts_speed(speed, self.tts_speed)
        if not (clean_text := (text or "").strip()):
            raise TtsProviderError("empty_text", "cannot synthesize empty text", provider=self.name)
        clean_byok_key, eff_byok_base = (byok_api_key or "").strip(), (byok_base_url or "").strip().rstrip("/")
        if clean_byok_key:
            key_scope = f"byok:{hashlib.sha256(clean_byok_key.encode('utf-8')).hexdigest()[:16]}:{eff_byok_base}"
            engine_label = f"gemini_ai_studio:{self.model}"
        elif self.transport == "vertex_oauth":
            key_scope, engine_label = f"oauth:{self.project}:{self.location}", f"vertex_gemini:{self.model}"
        else:
            key_scope, engine_label = "host", f"vertex_gemini:{self.model}"
        eff_voice = (voice or self.voice).strip() or DEFAULT_VERTEX_VOICE
        cache_key = (self.name, self.model, eff_voice, clean_text, f"{eff_speed:.3f}", key_scope)
        can_cache = self.cache_enabled and not bypass_cache and self.cache_max_entries > 0 and len(clean_text) <= self.cache_max_chars
        meta_base = {"voice": eff_voice, "tts_speed": eff_speed, "project": "" if clean_byok_key else self.project, "location": "ai_studio" if clean_byok_key else self.location, "tts_mode": "byok_gemini_ai_studio" if clean_byok_key else "host_default"}
        if can_cache:
            with self._cache_lock:
                if (hit := self._pcm_cache.get(cache_key)) is not None:
                    self._pcm_cache.move_to_end(cache_key)
                    return TtsResult(ok=True, pcm_s16le_16k=hit[0], source_format=hit[1], latency_ms=0.0, engine=engine_label, cached=True, meta=dict(meta_base))

        t0 = time.monotonic()
        req_obj = {
            "contents": [{"role": "user", "parts": [{"text": _build_tts_prompt(clean_text)}]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": eff_voice}}}},
        }
        payload = self._call_tts_backend(req_obj, clean_byok_key, eff_byok_base)
        raw_pcm, src_rate, mime = parse_vertex_tts_response(payload)
        pcm_16k = resample_pcm_s16le(raw_pcm, src_rate, SAMPLE_RATE, pad_to_frame=FRAME_SAMPLES)
        if not (len(pcm_16k) // 2):
            raise TtsProviderError("bad_payload", "resampled PCM is empty", provider=self.name)
        pcm_arr = array.array("h")
        pcm_arr.frombytes(pcm_16k)
        if max(abs(x) for x in pcm_arr) == 0:
            raise TtsProviderError("bad_payload", "Vertex TTS returned all-zero silent PCM", provider=self.name)
        pcm_16k, trim_meta = trim_excessive_silence_pcm(pcm_16k, sample_rate=SAMPLE_RATE, pad_to_frame=FRAME_SAMPLES)
        pcm_16k, tempo_engine = adjust_pcm_tempo(pcm_16k, eff_speed, sample_rate=SAMPLE_RATE, ffmpeg_bin=self.ffmpeg_bin, pad_to_frame=FRAME_SAMPLES)
        pcm_arr = array.array("h")
        pcm_arr.frombytes(pcm_16k)
        src_fmt = "pcm24k" if src_rate == 24000 else ("pcm16k" if src_rate == 16000 else f"pcm{src_rate}")
        dt_ms = (time.monotonic() - t0) * 1000.0
        if can_cache:
            with self._cache_lock:
                self._pcm_cache[cache_key] = (pcm_16k, src_fmt)
                self._pcm_cache.move_to_end(cache_key)
                while len(self._pcm_cache) > self.cache_max_entries:
                    self._pcm_cache.popitem(last=False)
        rms = math.sqrt(sum(x * x for x in pcm_arr) / len(pcm_arr))
        return TtsResult(ok=True, pcm_s16le_16k=pcm_16k, source_format=src_fmt, latency_ms=dt_ms, engine=engine_label, cached=False, meta={**meta_base, "src_rate": src_rate, "src_mime": mime, "pcm_samples": len(pcm_arr), "pcm_rms": round(rms, 1), "tempo_engine": tempo_engine, "trimmed_ms": trim_meta["trimmed_ms"]})


VertexGeminiTtsAdapter = VertexGeminiTtsProvider

__all__ = [
    "ALLOWED_TTS_TRANSPORTS", "DEFAULT_GCP_SA_FILE", "DEFAULT_TOKEN_URI", "DEFAULT_TTS_TRANSPORT",
    "DEFAULT_VERTEX_LOCATION", "DEFAULT_VERTEX_MODEL", "DEFAULT_VERTEX_PROJECT", "DEFAULT_VERTEX_VOICE",
    "OAUTH_SCOPE", "VertexGeminiTtsAdapter", "VertexGeminiTtsProvider", "parse_vertex_tts_response", "resample_pcm_s16le",
]
