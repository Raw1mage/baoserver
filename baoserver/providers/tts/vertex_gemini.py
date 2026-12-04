"""Vertex AI Gemini TTS provider (design §6, D-4/D-7 strict no fallback).

Calls Vertex AI `generateContent` with `responseModalities=["AUDIO"]` using a dedicated
GCP Service Account JSON file minted into an OAuth2 access token via RS256 JWT.
Output 24 kHz s16le mono PCM is resampled cleanly to 16 kHz mono s16le PCM.
"""
from __future__ import annotations

import array
import base64
from collections import OrderedDict
import hashlib
import json
import math
import os
import re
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
ALLOWED_TTS_TRANSPORTS: tuple[str, ...] = ("cmsgw_relay", "vertex_sa")
OAUTH_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"

_RATE_RX = re.compile(r"rate=(\d+)", re.IGNORECASE)
_CH_RX = re.compile(r"channels=(\d+)", re.IGNORECASE)

try:
    import numpy as _np  # type: ignore
except ImportError:
    _np = None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_rs256(signing_input: bytes, private_key_pem: str) -> bytes:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as e:
        raise TtsProviderError(
            "auth_dependency_missing",
            "cryptography package is required for RS256 service-account JWT signing",
            provider="vertex_gemini",
        ) from e
    try:
        key_obj = serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"),
            password=None,
        )
        return key_obj.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception as e:
        raise TtsProviderError(
            "auth_sign_error",
            f"failed to sign service-account JWT: {type(e).__name__}: {e}",
            provider="vertex_gemini",
        ) from e


def _build_sinc_kernel(frac: float, half_width: int, cutoff: float) -> tuple[float, ...]:
    taps = []
    n_taps = 2 * half_width + 1
    for k in range(-half_width, half_width + 1):
        x = k - frac
        if abs(x) < 1e-12:
            sinc_v = 2.0 * cutoff
        else:
            sinc_v = math.sin(2.0 * math.pi * cutoff * x) / (math.pi * x)
        # Blackman window over [-half_width, +half_width]
        w_pos = (k + half_width) / float(n_taps - 1)
        win = 0.42 - 0.5 * math.cos(2.0 * math.pi * w_pos) + 0.08 * math.cos(4.0 * math.pi * w_pos)
        taps.append(sinc_v * win)
    total = sum(taps)
    if total == 0.0:
        total = 1.0
    return tuple(t / total for t in taps)


_RESAMPLE_HALF_WIDTH = 16
_KERNEL_24_TO_16_P0 = _build_sinc_kernel(0.0, _RESAMPLE_HALF_WIDTH, 0.30)
_KERNEL_24_TO_16_P1 = _build_sinc_kernel(0.5, _RESAMPLE_HALF_WIDTH, 0.30)


def resample_pcm_s16le(
    pcm_bytes: bytes,
    src_rate: int,
    dst_rate: int = SAMPLE_RATE,
    *,
    pad_to_frame: int = FRAME_SAMPLES,
) -> bytes:
    """Resample mono s16le PCM from `src_rate` to `dst_rate` using windowed-sinc FIR."""
    if not pcm_bytes or len(pcm_bytes) % 2 != 0:
        raise TtsProviderError(
            "bad_payload",
            f"invalid s16le PCM length: {len(pcm_bytes)}",
            provider="vertex_gemini",
        )
    if src_rate <= 0 or dst_rate <= 0:
        raise TtsProviderError(
            "bad_payload",
            f"invalid sample rates: {src_rate} -> {dst_rate}",
            provider="vertex_gemini",
        )

    if src_rate == dst_rate:
        n_samples = len(pcm_bytes) // 2
        if pad_to_frame:
            rem = (-n_samples) % pad_to_frame
            if rem:
                return pcm_bytes + (b"\x00\x00" * rem)
        return pcm_bytes

    n_in = len(pcm_bytes) // 2
    n_out = max(1, int(round(n_in * dst_rate / float(src_rate))))
    hw = _RESAMPLE_HALF_WIDTH

    if _np is not None and src_rate == 24000 and dst_rate == 16000:
        src = _np.frombuffer(pcm_bytes, dtype="<i2").astype(_np.float64)
        padded = _np.pad(src, (hw, hw + 2), mode="constant")
        k0 = _np.array(_KERNEL_24_TO_16_P0, dtype=_np.float64)
        k1 = _np.array(_KERNEL_24_TO_16_P1, dtype=_np.float64)
        n_even = (n_out + 1) // 2
        n_odd = n_out // 2
        out_f = _np.empty(n_out, dtype=_np.float64)
        if n_even:
            idx_even = _np.arange(n_even) * 3
            win_even = padded[idx_even[:, None] + _np.arange(2 * hw + 1)[None, :]]
            out_f[0::2] = win_even @ k0
        if n_odd:
            idx_odd = _np.arange(n_odd) * 3 + 1
            win_odd = padded[idx_odd[:, None] + _np.arange(2 * hw + 1)[None, :]]
            out_f[1::2] = win_odd @ k1
        out_i = _np.clip(_np.rint(out_f), -32768, 32767).astype("<i2")
        if pad_to_frame:
            rem = (-len(out_i)) % pad_to_frame
            if rem:
                out_i = _np.concatenate([out_i, _np.zeros(rem, dtype="<i2")])
        return out_i.tobytes()

    src_arr = array.array("h")
    src_arr.frombytes(pcm_bytes)
    out_arr = array.array("h")

    if src_rate == 24000 and dst_rate == 16000:
        for j in range(n_out):
            if (j & 1) == 0:
                center = (j >> 1) * 3
                kern = _KERNEL_24_TO_16_P0
            else:
                center = (j >> 1) * 3 + 1
                kern = _KERNEL_24_TO_16_P1
            acc = 0.0
            for k_idx, w in enumerate(kern):
                si = center + k_idx - hw
                if 0 <= si < n_in:
                    acc += src_arr[si] * w
            iv = int(round(acc))
            if iv > 32767:
                iv = 32767
            elif iv < -32768:
                iv = -32768
            out_arr.append(iv)
    else:
        ratio = src_rate / float(dst_rate)
        cutoff = 0.45 * min(src_rate, dst_rate) / float(src_rate)
        for j in range(n_out):
            pos = j * ratio
            center = int(math.floor(pos))
            frac = pos - center
            kern = _build_sinc_kernel(frac, hw, cutoff)
            acc = 0.0
            for k_idx, w in enumerate(kern):
                si = center + k_idx - hw
                if 0 <= si < n_in:
                    acc += src_arr[si] * w
            iv = int(round(acc))
            if iv > 32767:
                iv = 32767
            elif iv < -32768:
                iv = -32768
            out_arr.append(iv)

    if pad_to_frame:
        rem = (-len(out_arr)) % pad_to_frame
        if rem:
            out_arr.extend([0] * rem)
    return out_arr.tobytes()


def parse_vertex_tts_response(payload: dict[str, Any]) -> tuple[bytes, int, str]:
    """Extract (raw_pcm_bytes, sample_rate, mime_type) from a Vertex generateContent payload."""
    if not isinstance(payload, dict):
        raise TtsProviderError("bad_payload", "Vertex response is not a JSON object", provider="vertex_gemini")
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        block = (payload.get("promptFeedback") or {}).get("blockReason")
        msg = f"Vertex response has no candidates (blockReason={block!r})" if block else "Vertex response has no candidates"
        raise TtsProviderError("bad_payload", msg, provider="vertex_gemini")

    for cand in candidates:
        content = (cand or {}).get("content") or {}
        parts = content.get("parts") or []
        for part in parts:
            if not isinstance(part, dict):
                continue
            inline = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inline, dict):
                continue
            b64_data = inline.get("data")
            mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
            if not b64_data:
                continue
            low_mime = mime.lower()
            if "audio/l16" not in low_mime and "audio/pcm" not in low_mime:
                raise TtsProviderError(
                    "bad_payload",
                    f"unsupported Vertex TTS mimeType: {mime!r}",
                    provider="vertex_gemini",
                )
            ch_m = _CH_RX.search(mime)
            if ch_m and int(ch_m.group(1)) != 1:
                raise TtsProviderError(
                    "bad_payload",
                    f"expected mono audio, got channels={ch_m.group(1)}",
                    provider="vertex_gemini",
                )
            rate_m = _RATE_RX.search(mime)
            rate = int(rate_m.group(1)) if rate_m else 24000
            try:
                raw_pcm = base64.b64decode(b64_data, validate=True)
            except Exception as e:
                raise TtsProviderError(
                    "bad_payload",
                    f"invalid base64 audio payload: {e}",
                    provider="vertex_gemini",
                ) from e
            if not raw_pcm or len(raw_pcm) % 2 != 0:
                raise TtsProviderError(
                    "bad_payload",
                    f"invalid PCM byte length: {len(raw_pcm)}",
                    provider="vertex_gemini",
                )
            return raw_pcm, rate, mime

    raise TtsProviderError(
        "bad_payload",
        "Vertex response contained no inline audio part",
        provider="vertex_gemini",
    )


def _default_http_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = e.read()
        except Exception:
            pass
        return int(e.code), err_body
    except (TimeoutError, socket.timeout) as e:
        raise TtsProviderError(
            "timeout",
            f"Vertex HTTP timeout after {timeout_s}s: {e}",
            provider="vertex_gemini",
        ) from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise TtsProviderError(
                "timeout",
                f"Vertex HTTP timeout after {timeout_s}s: {reason}",
                provider="vertex_gemini",
            ) from e
        raise TtsProviderError(
            "network_error",
            f"Vertex HTTP request failed: {reason}",
            provider="vertex_gemini",
        ) from e


class VertexGeminiTtsProvider(BaseTtsProvider):
    """Vertex AI Gemini TTS provider (`cmsgw_relay` Mode A or `vertex_sa` JWT) with bounded cache."""

    name = "vertex_gemini"
    supports_byok_gemini = True

    def __init__(
        self,
        *,
        transport: str | None = None,
        project: str = DEFAULT_VERTEX_PROJECT,
        location: str = DEFAULT_VERTEX_LOCATION,
        model: str = DEFAULT_VERTEX_MODEL,
        voice: str = DEFAULT_VERTEX_VOICE,
        timeout_s: float = 8.0,
        gcp_sa_file: str = DEFAULT_GCP_SA_FILE,
        gcp_sa_json: str = "",
        cmsgw_base_url: str = "",
        cmsgw_client_id: str = DEFAULT_CLIENT_ID,
        cmsgw_auth_mode: str = DEFAULT_AUTH_MODE,
        cmsgw_ed25519_key_file: str = DEFAULT_ED25519_KEY_FILE,
        cmsgw_ed25519_key_pem: str = "",
        cmsgw_token_file: str = DEFAULT_CMSGW_TOKEN_FILE,
        cmsgw_bearer_token: str = "",
        cmsgw_account_mode: str = "pinned",
        cmsgw_pinned_account_id: str = "",
        strict_project_pin: bool = False,
        cmsgw_endpoint_template: str = DEFAULT_ENDPOINT_TEMPLATE,
        cmsgw_max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        vertex_client: VertexGenerateContentClient | None = None,
        cache_enabled: bool = True,
        cache_max_entries: int = 128,
        cache_max_chars: int = 40,
        http_post: Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]] | None = None,
    ):
        if transport is None:
            eff_transport = "cmsgw_relay" if (vertex_client is not None or (cmsgw_base_url or "").strip()) else DEFAULT_TTS_TRANSPORT
        else:
            eff_transport = (transport or "").strip().lower()
        if eff_transport not in ALLOWED_TTS_TRANSPORTS:
            raise TtsProviderError(
                "invalid_config",
                f"unsupported tts.transport {transport!r}; expected one of {ALLOWED_TTS_TRANSPORTS}",
                provider=self.name,
            )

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
        self.cmsgw_ed25519_key_file = (cmsgw_ed25519_key_file or "").strip() or (
            "" if self.cmsgw_ed25519_key_pem else DEFAULT_ED25519_KEY_FILE
        )
        self.cmsgw_bearer_token = (cmsgw_bearer_token or "").strip()
        self.cmsgw_token_file = (cmsgw_token_file or "").strip() or (
            "" if self.cmsgw_bearer_token else DEFAULT_CMSGW_TOKEN_FILE
        )
        self.cmsgw_account_mode = (cmsgw_account_mode or "pinned").strip().lower() or "pinned"
        self.cmsgw_pinned_account_id = (cmsgw_pinned_account_id or "").strip()
        self.strict_project_pin = bool(strict_project_pin)
        self.cmsgw_endpoint_template = (cmsgw_endpoint_template or DEFAULT_ENDPOINT_TEMPLATE).strip()
        self.cmsgw_max_response_bytes = int(cmsgw_max_response_bytes)
        self._vertex_client = vertex_client
        self.cache_enabled = bool(cache_enabled)
        self.cache_max_entries = max(0, int(cache_max_entries))
        self.cache_max_chars = max(0, int(cache_max_chars))
        self._custom_http_post = http_post
        self._http_post = http_post or _default_http_post

        self._token_lock = threading.Lock()
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

        self._cache_lock = threading.Lock()
        self._pcm_cache: OrderedDict[tuple[str, str, str, str, str], tuple[bytes, str]] = OrderedDict()

    def _get_vertex_client(self) -> VertexGenerateContentClient:
        if self._vertex_client is not None:
            return self._vertex_client
        http_adapter = None
        if self._custom_http_post is not None:
            custom_fn = self._custom_http_post

            def _http_adapter(url: str, body: bytes, headers: dict[str, str], timeout_s: float, max_bytes: int):
                del max_bytes
                res = custom_fn(url, body, headers, timeout_s)
                if isinstance(res, tuple) and len(res) == 3:
                    return res
                st, raw_b = res
                return int(st), raw_b, {}

            http_adapter = _http_adapter
        try:
            client = VertexGenerateContentClient(
                mode="cmsgw_relay",
                base_url=self.cmsgw_base_url,
                endpoint_template=self.cmsgw_endpoint_template,
                client_id=self.cmsgw_client_id,
                auth_mode=self.cmsgw_auth_mode,
                ed25519_key_file=self.cmsgw_ed25519_key_file,
                ed25519_private_key_pem=self.cmsgw_ed25519_key_pem,
                token_file=self.cmsgw_token_file,
                bearer_token=self.cmsgw_bearer_token,
                account_mode=self.cmsgw_account_mode,
                pinned_account_id=self.cmsgw_pinned_account_id,
                strict_project_pin=self.strict_project_pin,
                project=self.project,
                location=self.location,
                model=self.model,
                timeout_s=self.timeout_s,
                max_response_bytes=self.cmsgw_max_response_bytes,
                http_post=http_adapter,
            )
        except VertexTransportError as e:
            raise TtsProviderError(
                e.code,
                str(e),
                provider=self.name,
                http_status=e.http_status,
            ) from e
        self._vertex_client = client
        return client

    def probe(self) -> tuple[bool, str | None]:
        """Verify local TTS provider configuration and auth key/SA readiness without network I/O."""
        try:
            if self.transport == "cmsgw_relay":
                return self._get_vertex_client().probe()
            self._load_service_account()
            return True, None
        except Exception as e:
            return False, str(e)

    def endpoint_url(self) -> str:
        eff_loc = resolve_vertex_location(self.model, self.location, default_location=DEFAULT_VERTEX_LOCATION)
        if self.transport == "cmsgw_relay":
            return self._get_vertex_client().endpoint_url(location=eff_loc, model=self.model)
        url, _ = build_vertex_generate_content_url(
            self.project,
            self.model,
            eff_loc,
            default_location=DEFAULT_VERTEX_LOCATION,
        )
        return url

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
            raise TtsProviderError(
                "sa_invalid",
                f"failed to parse service account JSON {self.gcp_sa_file}: {e}",
                provider=self.name,
            ) from e
        if not isinstance(sa, dict) or not sa.get("client_email") or not sa.get("private_key"):
            raise TtsProviderError(
                "sa_invalid",
                f"service account JSON missing client_email/private_key: {self.gcp_sa_file}",
                provider=self.name,
            )
        return sa

    def _get_access_token(self) -> str:
        now = time.time()
        with self._token_lock:
            if self._access_token and now < (self._token_expires_at - 120.0):
                return self._access_token

            sa = self._load_service_account()
            try:
                tok, exp_at = mint_gcp_sa_access_token(
                    sa,
                    http_post=self._http_post,
                    timeout_s=self.timeout_s,
                )
            except VertexTransportError as e:
                raise TtsProviderError(
                    e.code,
                    str(e),
                    provider=self.name,
                    http_status=e.http_status,
                ) from e
            self._access_token = tok
            self._token_expires_at = exp_at
            return tok

    def _ai_studio_endpoint_url(self, base_url: str = "") -> str:
        base = (base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise TtsProviderError(
                "invalid_config",
                f"invalid gemini base_url: {base!r}",
                provider=self.name,
            )
        return f"{base}/v1beta/models/{urllib.parse.quote(self.model, safe='')}:generateContent"

    def synthesize_pcm(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
        bypass_cache: bool = False,
        byok_api_key: str | None = None,
        byok_base_url: str | None = None,
    ) -> TtsResult:
        del speed  # Vertex Gemini TTS currently ignores local speed factor
        clean_text = (text or "").strip()
        if not clean_text:
            raise TtsProviderError("empty_text", "cannot synthesize empty text", provider=self.name)

        clean_byok_key = (byok_api_key or "").strip()
        eff_byok_base = (byok_base_url or "").strip().rstrip("/")
        if clean_byok_key:
            key_hash = hashlib.sha256(clean_byok_key.encode("utf-8")).hexdigest()[:16]
            key_scope = f"byok:{key_hash}:{eff_byok_base}"
            engine_label = f"gemini_ai_studio:{self.model}"
        else:
            key_scope = "host"
            engine_label = f"vertex_gemini:{self.model}"

        eff_voice = (voice or self.voice).strip() or DEFAULT_VERTEX_VOICE
        cache_key = (self.name, self.model, eff_voice, clean_text, key_scope)
        can_cache = (
            self.cache_enabled
            and not bypass_cache
            and self.cache_max_entries > 0
            and len(clean_text) <= self.cache_max_chars
        )
        if can_cache:
            with self._cache_lock:
                hit = self._pcm_cache.get(cache_key)
                if hit is not None:
                    self._pcm_cache.move_to_end(cache_key)
                    pcm_16k, src_fmt = hit
                    return TtsResult(
                        ok=True,
                        pcm_s16le_16k=pcm_16k,
                        source_format=src_fmt,
                        latency_ms=0.0,
                        engine=engine_label,
                        cached=True,
                        meta={
                            "voice": eff_voice,
                            "project": "" if clean_byok_key else self.project,
                            "location": "ai_studio" if clean_byok_key else self.location,
                            "tts_mode": "byok_gemini_ai_studio" if clean_byok_key else "host_default",
                        },
                    )

        t0 = time.monotonic()
        req_obj = {
            "contents": [{"role": "user", "parts": [{"text": clean_text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": eff_voice,
                        }
                    }
                },
            },
        }
        if clean_byok_key:
            url = self._ai_studio_endpoint_url(eff_byok_base)
            req_body = json.dumps(req_obj, ensure_ascii=False).encode("utf-8")
            try:
                status, raw = self._http_post(
                    url,
                    req_body,
                    {
                        "x-goog-api-key": clean_byok_key,
                        "Content-Type": "application/json; charset=utf-8",
                        "Accept": "application/json",
                    },
                    self.timeout_s,
                )
            except TtsProviderError as e:
                safe_msg = str(e.message or "").replace(clean_byok_key, "<REDACTED>")
                raise TtsProviderError(
                    e.code,
                    safe_msg,
                    provider=self.name,
                    http_status=e.http_status,
                ) from e
            if status != 200:
                detail = raw.decode("utf-8", "replace")[:240].replace(clean_byok_key, "<REDACTED>")
                raise TtsProviderError(
                    f"http_{status}",
                    f"Gemini AI Studio TTS HTTP {status}: {detail}",
                    provider=self.name,
                    http_status=status,
                )
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception as e:
                raise TtsProviderError(
                    "bad_payload",
                    f"Gemini AI Studio TTS response is not valid JSON: {e}",
                    provider=self.name,
                ) from e
        elif self.transport == "cmsgw_relay":
            client = self._get_vertex_client()
            eff_loc = resolve_vertex_location(self.model, self.location, default_location=DEFAULT_VERTEX_LOCATION)
            try:
                payload = client.generate_content(
                    req_obj,
                    location=eff_loc,
                    model=self.model,
                    timeout_s=self.timeout_s,
                )
            except VertexTransportError as e:
                raise TtsProviderError(
                    e.code,
                    str(e),
                    provider=self.name,
                    http_status=e.http_status,
                ) from e
        else:
            token = self._get_access_token()
            req_body = json.dumps(req_obj, ensure_ascii=False).encode("utf-8")
            status, raw = self._http_post(
                self.endpoint_url(),
                req_body,
                {
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
                self.timeout_s,
            )
            if status != 200:
                detail = raw.decode("utf-8", "replace")[:240]
                # Invalidate token on 401 so next request re-mints
                if status == 401:
                    with self._token_lock:
                        self._access_token = None
                        self._token_expires_at = 0.0
                raise TtsProviderError(
                    f"http_{status}",
                    f"Vertex TTS HTTP {status}: {detail}",
                    provider=self.name,
                    http_status=status,
                )

            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception as e:
                raise TtsProviderError(
                    "bad_payload",
                    f"Vertex TTS response is not valid JSON: {e}",
                    provider=self.name,
                ) from e

        raw_pcm, src_rate, mime = parse_vertex_tts_response(payload)
        pcm_16k = resample_pcm_s16le(raw_pcm, src_rate, SAMPLE_RATE, pad_to_frame=FRAME_SAMPLES)
        n_samp = len(pcm_16k) // 2
        if n_samp == 0:
            raise TtsProviderError("bad_payload", "resampled PCM is empty", provider=self.name)

        # Verify non-silent audio output
        pcm_arr = array.array("h")
        pcm_arr.frombytes(pcm_16k)
        pk = max(abs(x) for x in pcm_arr)
        if pk == 0:
            raise TtsProviderError("bad_payload", "Vertex TTS returned all-zero silent PCM", provider=self.name)

        src_fmt = "pcm24k" if src_rate == 24000 else ("pcm16k" if src_rate == 16000 else f"pcm{src_rate}")
        dt_ms = (time.monotonic() - t0) * 1000.0

        if can_cache:
            with self._cache_lock:
                self._pcm_cache[cache_key] = (pcm_16k, src_fmt)
                self._pcm_cache.move_to_end(cache_key)
                while len(self._pcm_cache) > self.cache_max_entries:
                    self._pcm_cache.popitem(last=False)

        rms = math.sqrt(sum(x * x for x in pcm_arr) / len(pcm_arr))
        return TtsResult(
            ok=True,
            pcm_s16le_16k=pcm_16k,
            source_format=src_fmt,
            latency_ms=dt_ms,
            engine=engine_label,
            cached=False,
            meta={
                "voice": eff_voice,
                "project": "" if clean_byok_key else self.project,
                "location": "ai_studio" if clean_byok_key else self.location,
                "tts_mode": "byok_gemini_ai_studio" if clean_byok_key else "host_default",
                "src_rate": src_rate,
                "src_mime": mime,
                "pcm_samples": len(pcm_arr),
                "pcm_rms": round(rms, 1),
            },
        )


VertexGeminiTtsAdapter = VertexGeminiTtsProvider
