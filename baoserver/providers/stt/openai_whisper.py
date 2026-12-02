"""OpenAI-compatible STT provider targeting rainpc :8201 (Breeze-ASR-25).

Stdlib-only multipart/form-data client with Bearer token auth loaded via
`check_secret_file`, typed `SttProviderError` handling (strict no-fallback per
D-4/D-7), and injectable `http_request` for 100% offline unit testing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timezone
import email.utils
import http.client
import io
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
import wave

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:8201"
DEFAULT_TOKEN_FILE = "/etc/baoserver/rainpc-stt.token"
DEFAULT_MODEL = "MediaTek-Research/Breeze-ASR-25"
DEFAULT_LANGUAGE = "zh"
DEFAULT_RESPONSE_FORMAT = "verbose_json"
DEFAULT_TEMPERATURE = 0.0
DEFAULT_TIMEOUT_S = 15.0
DEFAULT_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_SAMPWIDTH = 2

ALLOWED_RESPONSE_FORMATS: tuple[str, ...] = ("verbose_json", "json", "text")
_HEADER_SAFE_RX = re.compile(r"[\r\n\"]")
_BEARER_REDACT_RX = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)

HttpRequestFn = Callable[
    [str, str, bytes | None, dict[str, str], float, int],
    tuple[int, bytes] | tuple[int, bytes, dict[str, str]],
]


class SttProviderError(RuntimeError):
    """Raised when a configured STT provider fails (strict no-fallback per D-4/D-7)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        provider: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after
        self.provider = provider

    def __str__(self) -> str:
        parts = [self.provider] if self.provider else []
        parts.append(self.code)
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        if self.retry_after is not None:
            parts.append(f"retry_after={self.retry_after}")
        return f"[{':'.join(parts)}] {self.message}"


@dataclass
class SttResult:
    """Normalized STT transcription result."""

    text: str
    language: str = DEFAULT_LANGUAGE
    audio_ms: int = 0
    stt_ms: float = 0.0
    processing_s: float | None = None
    provider: str = "openai_whisper"
    model: str = DEFAULT_MODEL
    segments: list[dict[str, Any]] | None = None
    ok: bool = True
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def transcript_len(self) -> int:
        return len(self.text)


class BaseSttProvider:
    """Common STT provider interface."""

    name: str = "base"
    sample_rate: int = DEFAULT_SAMPLE_RATE

    def transcribe_pcm(
        self,
        pcm_s16le: bytes,
        *,
        language: str | None = None,
        prompt: str | None = None,
        response_format: str | None = None,
        temperature: float | None = None,
    ) -> SttResult:
        raise NotImplementedError

    def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "utterance.wav",
        content_type: str = "audio/wav",
        audio_ms: int | None = None,
        language: str | None = None,
        prompt: str | None = None,
        response_format: str | None = None,
        temperature: float | None = None,
    ) -> SttResult:
        raise NotImplementedError

    def probe(self) -> tuple[bool, str | None]:
        raise NotImplementedError

    def close(self) -> None:
        return None


def _redact_secret(text: str, secret: str | None = None) -> str:
    out = text or ""
    if secret:
        out = out.replace(secret, "<REDACTED>")
    return _BEARER_REDACT_RX.sub(r"\1<REDACTED>", out)


def _headers_to_dict(hdrs: Any) -> dict[str, str]:
    if not hdrs:
        return {}
    if isinstance(hdrs, dict):
        return {str(k): str(v) for k, v in hdrs.items()}
    if hasattr(hdrs, "items"):
        return {str(k): str(v) for k, v in hdrs.items()}
    return {}


def _unpack_http_response(
    res: Any,
    *,
    provider: str = "openai_whisper",
) -> tuple[int, bytes, dict[str, str]]:
    if isinstance(res, tuple) and len(res) == 3:
        status, raw, resp_headers = res
        return int(status), bytes(raw), _headers_to_dict(resp_headers)
    if isinstance(res, tuple) and len(res) == 2:
        status, raw = res
        return int(status), bytes(raw), {}
    raise SttProviderError(
        "bad_payload",
        f"unexpected http_request return type: {type(res).__name__}",
        provider=provider,
    )


def _parse_retry_after(headers: dict[str, str] | None, *, now_epoch: float | None = None) -> float | None:
    if not headers:
        return None
    raw = ""
    for k, v in headers.items():
        if str(k).strip().lower() == "retry-after":
            raw = str(v).strip()
            break
    if not raw:
        return None
    try:
        secs = float(raw)
        if secs >= 0 and secs != float("inf"):
            return secs
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            now = time.time() if now_epoch is None else float(now_epoch)
            return max(0.0, round(dt.timestamp() - now, 3))
    except Exception:
        pass
    return None


def _read_bounded_stream(stream: Any, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    chunk_size = min(65536, max_bytes + 1)
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise SttProviderError(
                "response_too_large",
                f"STT response exceeded max_response_bytes ({max_bytes} bytes)",
                provider="openai_whisper",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _default_http_request(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
    timeout_s: float,
    max_response_bytes: int,
) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    auth_hdr = headers.get("Authorization") or ""
    secret = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            cl_hdr = resp.headers.get("Content-Length") if resp.headers else None
            if cl_hdr is not None:
                try:
                    if int(cl_hdr) > max_response_bytes:
                        raise SttProviderError(
                            "response_too_large",
                            f"STT Content-Length {cl_hdr} exceeds cap {max_response_bytes}",
                            provider="openai_whisper",
                        )
                except ValueError:
                    pass
            return (
                int(resp.status),
                _read_bounded_stream(resp, max_response_bytes),
                _headers_to_dict(resp.headers),
            )
    except SttProviderError:
        raise
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = _read_bounded_stream(e, min(max_response_bytes, 65536))
        except SttProviderError:
            err_body = b"<error body exceeded cap>"
        except Exception:
            pass
        return int(e.code), err_body, _headers_to_dict(getattr(e, "headers", None))
    except (TimeoutError, socket.timeout) as e:
        raise SttProviderError(
            "timeout",
            _redact_secret(f"STT HTTP request timed out after {timeout_s}s: {e}", secret),
            provider="openai_whisper",
        ) from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise SttProviderError(
                "timeout",
                _redact_secret(f"STT HTTP request timed out after {timeout_s}s: {reason}", secret),
                provider="openai_whisper",
            ) from e
        code = "connection_refused" if isinstance(reason, ConnectionRefusedError) else "network_error"
        raise SttProviderError(
            code,
            _redact_secret(f"STT HTTP request failed: {reason}", secret),
            provider="openai_whisper",
        ) from e
    except (http.client.HTTPException, OSError) as e:
        raise SttProviderError(
            "network_error",
            _redact_secret(f"STT HTTP connection failed: {type(e).__name__}: {e}", secret),
            provider="openai_whisper",
        ) from e


def _validate_base_url(base_url: str) -> str:
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        raise SttProviderError("invalid_config", "base_url must not be empty", provider="openai_whisper")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SttProviderError(
            "invalid_config",
            f"base_url must be a valid http(s) URL, got {base_url!r}",
            provider="openai_whisper",
        )
    return cleaned


def pcm16_to_wav_bytes(
    pcm_s16le: bytes,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = DEFAULT_CHANNELS,
    sampwidth: int = DEFAULT_SAMPWIDTH,
) -> bytes:
    """Wrap raw s16le PCM bytes into an in-memory RIFF/WAV container using stdlib `wave`."""
    if not isinstance(pcm_s16le, (bytes, bytearray, memoryview)):
        raise SttProviderError(
            "invalid_audio",
            f"pcm_s16le must be bytes-like, got {type(pcm_s16le).__name__}",
            provider="openai_whisper",
        )
    raw = bytes(pcm_s16le)
    if not raw:
        raise SttProviderError("empty_audio", "cannot transcribe empty PCM audio", provider="openai_whisper")
    frame_bytes = channels * sampwidth
    if sample_rate <= 0 or channels <= 0 or sampwidth <= 0:
        raise SttProviderError("invalid_audio", "invalid WAV audio format parameters", provider="openai_whisper")
    if len(raw) % frame_bytes != 0:
        raise SttProviderError(
            "invalid_audio",
            f"PCM byte length {len(raw)} is not a multiple of frame size {frame_bytes}",
            provider="openai_whisper",
        )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(raw)
    return buf.getvalue()


def _sanitize_header_param(value: str, fallback: str) -> str:
    cleaned = _HEADER_SAFE_RX.sub("_", (value or "").strip())
    return cleaned or fallback


def _encode_multipart_form_data(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, str, bytes]],
    *,
    boundary: str | None = None,
) -> tuple[bytes, str]:
    """Encode multipart/form-data body using stdlib only."""
    bnd = boundary or f"----BaoSttBoundary{secrets.token_hex(12)}"
    parts: list[bytes] = []
    for name, val in fields:
        safe_name = _sanitize_header_param(name, "field")
        parts.append(
            (
                f"--{bnd}\r\n"
                f'Content-Disposition: form-data; name="{safe_name}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")
        )
    for field_name, filename, content_type, data in files:
        safe_field = _sanitize_header_param(field_name, "file")
        safe_fname = _sanitize_header_param(os.path.basename(filename or "utterance.wav"), "utterance.wav")
        safe_ct = _sanitize_header_param(content_type or "application/octet-stream", "application/octet-stream")
        parts.append(
            (
                f"--{bnd}\r\n"
                f'Content-Disposition: form-data; name="{safe_field}"; filename="{safe_fname}"\r\n'
                f"Content-Type: {safe_ct}\r\n\r\n"
            ).encode("utf-8")
        )
        parts.append(data)
        parts.append(b"\r\n")
    parts.append(f"--{bnd}--\r\n".encode("ascii"))
    return b"".join(parts), f"multipart/form-data; boundary={bnd}"


def _parse_audio_ms_from_wav(wav_bytes: bytes) -> int:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
            if rate > 0 and frames >= 0:
                return int(round((frames / float(rate)) * 1000.0))
    except Exception:
        pass
    return 0


class OpenAiWhisperSttProvider(BaseSttProvider):
    """OpenAI-compatible `/v1/audio/transcriptions` STT client for rainpc :8201."""

    name = "openai_whisper"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        token_file: str = DEFAULT_TOKEN_FILE,
        model: str = DEFAULT_MODEL,
        language: str = DEFAULT_LANGUAGE,
        response_format: str = DEFAULT_RESPONSE_FORMAT,
        prompt: str = "",
        temperature: float = DEFAULT_TEMPERATURE,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        http_request: HttpRequestFn | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.base_url = _validate_base_url(base_url)
        self.token_file = (token_file or "").strip() or DEFAULT_TOKEN_FILE
        eff_model = (model or "").strip()
        if not eff_model:
            raise SttProviderError("invalid_config", "model must not be empty", provider=self.name)
        self.model = eff_model

        eff_lang = (language or "").strip()
        if not eff_lang:
            raise SttProviderError("invalid_config", "language must not be empty", provider=self.name)
        self.language = eff_lang

        eff_fmt = (response_format or "").strip()
        if eff_fmt not in ALLOWED_RESPONSE_FORMATS:
            raise SttProviderError(
                "invalid_config",
                f"unsupported response_format {response_format!r}; expected one of {ALLOWED_RESPONSE_FORMATS}",
                provider=self.name,
            )
        self.response_format = eff_fmt
        self.prompt = str(prompt or "")
        self.temperature = float(temperature)
        if float(timeout_s) <= 0:
            raise SttProviderError("invalid_config", f"timeout_s must be > 0, got {timeout_s}", provider=self.name)
        self.timeout_s = float(timeout_s)
        cap = int(max_response_bytes)
        if cap <= 0:
            raise SttProviderError(
                "invalid_config",
                f"max_response_bytes must be > 0, got {max_response_bytes}",
                provider=self.name,
            )
        self.max_response_bytes = cap
        self.sample_rate = int(sample_rate)
        if self.sample_rate <= 0:
            raise SttProviderError("invalid_config", f"sample_rate must be > 0, got {sample_rate}", provider=self.name)

        self._http_request = http_request or _default_http_request
        self._clock = clock or time.time

        self._token_lock = threading.Lock()
        self._cached_token: str | None = None
        self._cached_token_stat: tuple[int, int] | None = None

    def transcriptions_url(self) -> str:
        return f"{self.base_url}/v1/audio/transcriptions"

    def health_url(self) -> str:
        return f"{self.base_url}/healthz"

    def _load_token(self) -> str:
        with self._token_lock:
            try:
                check_secret_file(self.token_file, required=True)
            except SecretPermissionError as e:
                self._cached_token = None
                self._cached_token_stat = None
                raise SttProviderError("token_permission", str(e), provider=self.name) from e
            except ConfigError as e:
                self._cached_token = None
                self._cached_token_stat = None
                raise SttProviderError("token_missing", str(e), provider=self.name) from e

            try:
                st = os.stat(self.token_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_token is not None and self._cached_token_stat == sig:
                    return self._cached_token
                with open(self.token_file, encoding="utf-8") as f:
                    token = f.read().strip()
            except OSError as e:
                self._cached_token = None
                self._cached_token_stat = None
                raise SttProviderError(
                    "token_read_error",
                    f"failed to read STT token file {self.token_file}: {e}",
                    provider=self.name,
                ) from e

            if not token or any(ch in token for ch in ("\r", "\n")):
                self._cached_token = None
                self._cached_token_stat = None
                raise SttProviderError(
                    "token_invalid",
                    f"STT token file is empty or multi-line: {self.token_file}",
                    provider=self.name,
                )

            self._cached_token = token
            self._cached_token_stat = sig
            return token

    def _error_from_http(
        self,
        status: int,
        raw: bytes,
        resp_headers: dict[str, str],
        token: str,
        *,
        context: str = "STT request",
    ) -> SttProviderError:
        detail = _redact_secret(raw.decode("utf-8", "replace")[:240], token)
        retry_after = _parse_retry_after(_headers_to_dict(resp_headers), now_epoch=self._clock())
        err_code = f"http_{status}"
        try:
            err_json = json.loads(raw.decode("utf-8"))
            if isinstance(err_json, dict):
                inner = err_json.get("error")
                if isinstance(inner, dict) and inner.get("code"):
                    err_code = str(inner["code"]).strip() or err_code
                elif isinstance(err_json.get("code"), str) and err_json.get("code"):
                    err_code = str(err_json["code"]).strip()
        except Exception:
            pass
        if status == 401 and err_code == "http_401":
            err_code = "unauthorized"
        elif status == 415 and err_code == "http_415":
            err_code = "unsupported_audio"
        elif status == 503 and err_code == "http_503":
            err_code = "vram_insufficient"
        return SttProviderError(
            err_code,
            f"{context} failed HTTP {status}: {detail}",
            http_status=status,
            retry_after=retry_after,
            provider=self.name,
        )

    def probe(self) -> tuple[bool, str | None]:
        """Check readiness via GET {base_url}/healthz with Bearer auth."""
        try:
            token = self._load_token()
        except SttProviderError as e:
            return False, str(e)

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        try:
            res = self._http_request(
                "GET",
                self.health_url(),
                None,
                headers,
                self.timeout_s,
                self.max_response_bytes,
            )
            status, raw, resp_headers = _unpack_http_response(res, provider=self.name)
        except SttProviderError as e:
            return False, _redact_secret(str(e), token)
        except Exception as e:
            return False, _redact_secret(f"{type(e).__name__}: {e}", token)

        if status != 200:
            err = self._error_from_http(status, raw, resp_headers, token, context="STT healthz")
            return False, str(err)

        if raw:
            try:
                body_obj = json.loads(raw.decode("utf-8"))
                if isinstance(body_obj, dict) and body_obj.get("ok") is False:
                    return False, f"STT healthz reported ok=false: {str(body_obj)[:160]}"
            except Exception:
                pass
        return True, None

    def transcribe_pcm(
        self,
        pcm_s16le: bytes,
        *,
        language: str | None = None,
        prompt: str | None = None,
        response_format: str | None = None,
        temperature: float | None = None,
    ) -> SttResult:
        wav_bytes = pcm16_to_wav_bytes(
            pcm_s16le,
            sample_rate=self.sample_rate,
            channels=DEFAULT_CHANNELS,
            sampwidth=DEFAULT_SAMPWIDTH,
        )
        frame_bytes = DEFAULT_CHANNELS * DEFAULT_SAMPWIDTH
        n_frames = len(pcm_s16le) // frame_bytes
        audio_ms = int(round((n_frames / float(self.sample_rate)) * 1000.0))
        return self.transcribe_audio(
            wav_bytes,
            filename="utterance.wav",
            content_type="audio/wav",
            audio_ms=audio_ms,
            language=language,
            prompt=prompt,
            response_format=response_format,
            temperature=temperature,
        )

    def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "utterance.wav",
        content_type: str = "audio/wav",
        audio_ms: int | None = None,
        language: str | None = None,
        prompt: str | None = None,
        response_format: str | None = None,
        temperature: float | None = None,
    ) -> SttResult:
        if not isinstance(audio_bytes, (bytes, bytearray, memoryview)):
            raise SttProviderError(
                "invalid_audio",
                f"audio_bytes must be bytes-like, got {type(audio_bytes).__name__}",
                provider=self.name,
            )
        raw_audio = bytes(audio_bytes)
        if not raw_audio:
            raise SttProviderError("empty_audio", "cannot transcribe empty audio", provider=self.name)

        eff_lang = (language if language is not None else self.language).strip()
        if not eff_lang:
            raise SttProviderError("invalid_config", "language must not be empty", provider=self.name)
        eff_fmt = (response_format if response_format is not None else self.response_format).strip()
        if eff_fmt not in ALLOWED_RESPONSE_FORMATS:
            raise SttProviderError(
                "invalid_config",
                f"unsupported response_format {eff_fmt!r}; expected one of {ALLOWED_RESPONSE_FORMATS}",
                provider=self.name,
            )
        eff_prompt = self.prompt if prompt is None else str(prompt)
        eff_temp = self.temperature if temperature is None else float(temperature)

        token = self._load_token()

        fields: list[tuple[str, str]] = [
            ("model", self.model),
            ("language", eff_lang),
            ("response_format", eff_fmt),
            ("temperature", str(eff_temp)),
        ]
        if eff_prompt:
            fields.append(("prompt", eff_prompt))

        body, multipart_ct = _encode_multipart_form_data(
            fields,
            [("file", filename, content_type, raw_audio)],
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": multipart_ct,
            "Accept": "application/json" if eff_fmt != "text" else "text/plain, application/json",
        }

        t0 = time.monotonic()
        try:
            res = self._http_request(
                "POST",
                self.transcriptions_url(),
                body,
                headers,
                self.timeout_s,
                self.max_response_bytes,
            )
            status, raw, resp_headers = _unpack_http_response(res, provider=self.name)
        except SttProviderError as e:
            if token and token in e.message:
                e.message = _redact_secret(e.message, token)
            raise
        except Exception as e:
            raise SttProviderError(
                "network_error",
                _redact_secret(f"STT request failed: {type(e).__name__}: {e}", token),
                provider=self.name,
            ) from e
        stt_ms = round((time.monotonic() - t0) * 1000.0, 1)

        if len(raw) > self.max_response_bytes:
            raise SttProviderError(
                "response_too_large",
                f"STT response exceeded max_response_bytes ({self.max_response_bytes} bytes)",
                http_status=status,
                provider=self.name,
            )

        if status != 200:
            raise self._error_from_http(status, raw, resp_headers, token)

        eff_audio_ms = audio_ms if audio_ms is not None else _parse_audio_ms_from_wav(raw_audio)

        if eff_fmt == "text":
            text = raw.decode("utf-8", "replace").strip()
            result = SttResult(
                text=text,
                language=eff_lang,
                audio_ms=eff_audio_ms,
                stt_ms=stt_ms,
                processing_s=None,
                provider=self.name,
                model=self.model,
            )
            logger.info(
                "stt_done provider=%s model=%s stt_ms=%.1f audio_ms=%d transcript_len=%d",
                self.name,
                self.model,
                result.stt_ms,
                result.audio_ms,
                result.transcript_len,
            )
            return result

        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise SttProviderError(
                "bad_payload",
                f"STT response is not valid JSON: {e}",
                http_status=status,
                provider=self.name,
            ) from e
        if not isinstance(decoded, dict) or "text" not in decoded:
            raise SttProviderError(
                "bad_payload",
                "STT JSON response missing 'text' field",
                http_status=status,
                provider=self.name,
            )

        text = str(decoded.get("text") or "").strip()
        resp_lang = str(decoded.get("language") or eff_lang).strip() or eff_lang
        proc_s_raw = decoded.get("processing_s")
        proc_s = float(proc_s_raw) if isinstance(proc_s_raw, (int, float)) else None
        if eff_audio_ms == 0 and isinstance(decoded.get("duration"), (int, float)):
            eff_audio_ms = int(round(float(decoded["duration"]) * 1000.0))
        segments = decoded.get("segments")
        if segments is not None and not isinstance(segments, list):
            segments = None

        result = SttResult(
            text=text,
            language=resp_lang,
            audio_ms=eff_audio_ms,
            stt_ms=stt_ms,
            processing_s=proc_s,
            provider=self.name,
            model=self.model,
            segments=segments,
        )
        logger.info(
            "stt_done provider=%s model=%s stt_ms=%.1f audio_ms=%d processing_s=%s transcript_len=%d",
            self.name,
            self.model,
            result.stt_ms,
            result.audio_ms,
            result.processing_s,
            result.transcript_len,
        )
        return result


__all__ = [
    "ALLOWED_RESPONSE_FORMATS",
    "BaseSttProvider",
    "DEFAULT_BASE_URL",
    "DEFAULT_LANGUAGE",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_MODEL",
    "DEFAULT_RESPONSE_FORMAT",
    "DEFAULT_SAMPLE_RATE",
    "DEFAULT_TEMPERATURE",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_TOKEN_FILE",
    "OpenAiWhisperSttProvider",
    "SttProviderError",
    "SttResult",
    "pcm16_to_wav_bytes",
]
