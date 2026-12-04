"""Coordinated portal runtime linking SQLite stores with live voice pipeline hooks."""
from __future__ import annotations

import io
import json
import re
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
import wave

from baoserver.codec.kratos_opus import SAMPLE_RATE
from baoserver.core.config import BaoConfig
from baoserver.core.media_queue import MediaQueueManager
from baoserver.portal.auth import AuthService
from baoserver.portal.box_controls import BoxControlsStore
from baoserver.portal.media_prefs import MediaPrefsStore
from baoserver.portal.ytlite_admin import YtliteSettingsStore
from baoserver.portal.ytlite_coordinator import YtliteRuntimeCoordinator
from baoserver.providers.media.standalone import MediaRouterClient
from baoserver.providers.media.ytlite import YtliteClient
from baoserver.portal.crypto import (
    ByokCrypto,
    CredentialStore,
    _validate_api_key,
    _validate_base_url,
    _validate_default_model,
    build_validated_slot_parts,
    default_vendor_base_url,
    redact_secret,
)
from baoserver.portal.db import (
    PortalDatabase,
    PortalError,
    PortalNotFoundError,
    PortalQuotaError,
    PortalValidationError,
)
from baoserver.portal.devices import DeviceRegistry
from baoserver.portal.history import HistoryStore
from baoserver.portal.mqtt_store import MqttDeviceStore
from baoserver.portal.pairing import PairingService
from baoserver.portal.quota import LlmExecutionTarget, QuotaGuard, TtsExecutionTarget
from baoserver.portal.sessions import SessionStore
from baoserver.portal.settings import (
    VOICE_RX,
    EffectiveDevicePolicy,
    SettingsStore,
    normalize_tts_provider,
)
from baoserver.portal.telemetry import DeviceTelemetry
from baoserver.providers.tts import TtsProviderError, VertexGeminiTtsProvider, build_tts_provider
from baoserver.providers.vertex_transport import resolve_vertex_location

from baoserver.portal.vault_types import probe_byok_http_endpoint

_SESSION_POLICY_TTL_S = 180.0
_PREVIEW_CONTROL_CHARS_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
DEFAULT_TTS_PREVIEW_TEXT = "你好，我是小豹，這是目前選擇的語音音色試聽。"


def pcm16_to_audio_response(audio_bytes: bytes, *, sample_rate: int = SAMPLE_RATE) -> tuple[bytes, str]:
    """Return playable (audio_bytes, content_type), wrapping raw s16le mono PCM in a RIFF WAV header."""
    if not audio_bytes:
        raise PortalError("TTS_PREVIEW_EMPTY", "empty TTS audio output", http_status=502)
    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return audio_bytes, "audio/wav"
    if audio_bytes[:3] == b"ID3" or (
        len(audio_bytes) >= 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0
    ):
        return audio_bytes, "audio/mpeg"
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate or SAMPLE_RATE))
        wf.writeframes(audio_bytes)
    return buf.getvalue(), "audio/wav"


def _default_byok_http(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout_s: float,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read(65536)
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read(65536)
        except Exception:
            pass
        return int(exc.code), raw
    except (TimeoutError, socket.timeout) as exc:
        raise RuntimeError(f"connection timeout after {timeout_s}s: {exc}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"connection failed: {getattr(exc, 'reason', exc)}") from exc


class PortalRuntime:
    """In-process facade coordinating DB, auth, pairing, BYOK, quota, settings, history, and telemetry."""

    def __init__(
        self,
        cfg: BaoConfig,
        *,
        db_path: str | None = None,
        master_key: bytes | None = None,
        crypto: ByokCrypto | None = None,
        tts_provider: Any = None,
        tts_http_post: Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]] | None = None,
        byok_http_fn: Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]] | None = None,
        ytlite_client: YtliteClient | None = None,
        media_queue: MediaQueueManager | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = PortalDatabase(db_path or cfg.portal.db_path)
        self.auth = AuthService(
            self.db,
            default_ytlite_entitled=getattr(cfg.portal, "default_ytlite_entitled", True),
            log_fn=log_fn,
        )
        self.media_prefs = MediaPrefsStore(self.db, log_fn=log_fn)
        self.sessions = SessionStore(
            self.db,
            ttl_s=cfg.portal.session_ttl_s,
            idle_s=cfg.portal.session_idle_s,
            allow_insecure_http_dev=cfg.portal.allow_insecure_http_dev,
        )
        eff_crypto = crypto
        if eff_crypto is None and master_key is not None:
            eff_crypto = ByokCrypto(master_key)
        elif eff_crypto is None and cfg.portal.master_key_file:
            eff_crypto = ByokCrypto.from_key_file(cfg.portal.master_key_file)
        self.crypto = eff_crypto
        self.registry = DeviceRegistry(self.db, cfg, log_fn=log_fn)
        self.credentials = CredentialStore(self.db, self.crypto, log_fn=log_fn)
        self.pairing = PairingService(
            self.db,
            self.registry,
            hmac_key=(self.crypto._master_key if self.crypto is not None else None),
            log_fn=log_fn,
        )
        self.quota = QuotaGuard(self.registry, self.credentials, cfg, log_fn=log_fn)
        self.settings = SettingsStore(self.db, cfg, registry=self.registry, log_fn=log_fn)
        self.box_controls = BoxControlsStore(self.db, log_fn=log_fn)
        self.mqtt_store = MqttDeviceStore(
            self.db,
            product_key=cfg.mqtt_broker.product_key,
            endpoint_host=cfg.mqtt_broker.endpoint_host,
            log_fn=log_fn,
        )
        self.mqtt_broker: Any = None
        self.history = HistoryStore(self.db, log_fn=log_fn)
        self.telemetry = DeviceTelemetry(self.db, log_fn=log_fn)
        self.tts_provider = tts_provider
        self._tts_http_post = tts_http_post
        self._byok_http_fn = byok_http_fn or _default_byok_http
        self._fallback_host_tts: Any = None
        self._byok_gemini_tts: VertexGeminiTtsProvider | None = None
        self._lock = threading.Lock()
        self._sid_to_devid: dict[str, tuple[str, float]] = {}
        self._last_active_devid: str | None = None
        eff_yt_client = ytlite_client or MediaRouterClient.from_config(cfg.ytlite, log_fn=log_fn)
        eff_media_queue = media_queue or MediaQueueManager(
            ttl_s=float(cfg.ytlite.queue_ttl_s),
            max_devices=cfg.ytlite.max_queue_devices,
            max_tokens=cfg.ytlite.max_queue_tokens,
        )
        self.ytlite_client = eff_yt_client
        self.media_queue = eff_media_queue
        self.ytlite_store = YtliteSettingsStore(
            self.db,
            cfg.ytlite,
            master_key_file=cfg.portal.master_key_file,
            master_key_bytes=(self.crypto._master_key if self.crypto is not None else None),
        )
        self.ytlite_coordinator = YtliteRuntimeCoordinator(
            store=self.ytlite_store,
            client=eff_yt_client,
            media_queue=eff_media_queue,
            owner_lookup_fn=self.resolve_device_owner_info,
            owner_context_fn=self.resolve_device_owner_media_context,
            prefs_lookup_fn=self.get_owner_media_prefs,
            log_fn=log_fn,
        )
        self.ytlite_coordinator.apply_reload()

    def resolve_device_owner_info(self, device_id: str) -> tuple[str | None, bool, str]:
        """Return (owner_role, legacy_mode, owner_username) for a speaker devid."""
        dev = (device_id or "").strip()
        if not dev:
            return None, False, ""
        row = self.db.fetchone(
            """
            SELECT d.legacy_mode, u.role AS owner_role, COALESCE(u.username, '') AS owner_username
            FROM devices d
            LEFT JOIN users u ON u.user_id = d.owner_user_id
            WHERE d.devid = ?
            """,
            (dev,),
        )
        if row is None:
            return None, False, ""
        return (
            str(row["owner_role"]) if row["owner_role"] else None,
            bool(row["legacy_mode"]),
            str(row["owner_username"] or ""),
        )

    def resolve_device_owner_media_context(self, device_id: str) -> dict[str, Any]:
        """Return device ownership, disabled state, and ytlite_entitled status for fail-closed policy (A4)."""
        dev = (device_id or "").strip()
        empty = {
            "devid": dev,
            "found": False,
            "legacy_mode": False,
            "owner_user_id": "",
            "owner_role": None,
            "owner_username": "",
            "owner_disabled_at": None,
            "owner_ytlite_entitled": False,
        }
        if not dev:
            return empty
        row = self.db.fetchone(
            """
            SELECT d.legacy_mode,
                   COALESCE(d.owner_user_id, '') AS owner_user_id,
                   u.role AS owner_role,
                   COALESCE(u.username, '') AS owner_username,
                   u.disabled_at AS owner_disabled_at,
                   COALESCE(u.ytlite_entitled, 1) AS owner_ytlite_entitled
            FROM devices d
            LEFT JOIN users u ON u.user_id = d.owner_user_id
            WHERE d.devid = ?
            """,
            (dev,),
        )
        if row is None:
            return empty
        uid = str(row["owner_user_id"] or "")
        return {
            "devid": dev,
            "found": True,
            "legacy_mode": bool(row["legacy_mode"]),
            "owner_user_id": uid,
            "owner_role": str(row["owner_role"]) if row["owner_role"] else None,
            "owner_username": str(row["owner_username"] or ""),
            "owner_disabled_at": row["owner_disabled_at"],
            "owner_ytlite_entitled": bool(int(row["owner_ytlite_entitled"])) if (uid and row["owner_role"]) else False,
        }

    def get_owner_media_prefs(self, user_id: str) -> dict[str, Any]:
        """Return cached favorite channels, topics, and blocklist snapshot for owner user_id."""
        return self.media_prefs.list_preferences(user_id)

    def resolve_ytlite_turn_policy(self, device_id: str, *, for_auto_next: bool = False) -> Any:
        return self.ytlite_coordinator.evaluate_device_policy(device_id, for_auto_next=for_auto_next)

    def resolve_llm_ytlite_policy(self, request: Any) -> Any:
        dev_id = str(getattr(getattr(request, "device", None), "id", "") or "")
        return self.ytlite_coordinator.evaluate_device_policy(dev_id, for_auto_next=False)

    def before_turn(self, *, device_id: str, sid: str = "") -> EffectiveDevicePolicy:
        """Ensure device registration (legacy Phase 1 or Phase 2 unbound) and resolve EffectiveDevicePolicy."""
        self.registry.register_or_touch(device_id, touch_turn=True)
        policy = self.settings.resolve_effective(device_id, ensure_device_row=False)
        now = time.monotonic()
        with self._lock:
            self._last_active_devid = policy.devid
            if sid:
                self._sid_to_devid[sid] = (policy.devid, now + _SESSION_POLICY_TTL_S)
            if len(self._sid_to_devid) > 256:
                expired = [k for k, (_, exp) in self._sid_to_devid.items() if exp <= now]
                for k in expired:
                    self._sid_to_devid.pop(k, None)
        return policy

    def resolve_llm_execution(
        self,
        device_id: str,
        *,
        policy: EffectiveDevicePolicy | None = None,
    ) -> LlmExecutionTarget:
        """Resolve fail-closed A5 execution target for device_id (returns mode='none' for Zero-AI)."""
        pref = None
        if policy is not None and policy.llm_provider in ("gemini_ai_studio", "openai", "openai_compat"):
            pref = policy.llm_provider
        llm_slot_id = getattr(policy, "llm_slot_id", None) if policy is not None else None
        return self.quota.resolve_box_execution(
            device_id,
            llm_slot_id=llm_slot_id,
            preferred_provider_id=pref,
        )

    def resolve_policy_for_device(self, device_id: str) -> EffectiveDevicePolicy:
        return self.settings.resolve_effective(device_id, ensure_device_row=False)

    def _resolve_devid_for_tts(self, *, form: dict[str, Any] | None = None) -> str:
        f = form or {}
        devid = str(f.get("deviceid") or f.get("devid") or "").strip()
        if not devid:
            sn = str(f.get("sn") or "").strip()
            now = time.monotonic()
            with self._lock:
                if sn and sn in self._sid_to_devid:
                    cand, exp = self._sid_to_devid[sn]
                    if exp > now:
                        devid = cand
                if not devid and self._last_active_devid:
                    devid = self._last_active_devid
        if not devid:
            devid = self.cfg.device.default_id
        return devid

    def resolve_tts_overrides(self, *, form: dict[str, Any] | None = None) -> tuple[str | None, float | None]:
        """Resolve live (tts_voice, tts_speed) override for h2tts /text2audio requests."""
        devid = self._resolve_devid_for_tts(form=form)
        policy = self.settings.resolve_effective(devid, ensure_device_row=False)
        return policy.tts_voice, policy.tts_speed

    def resolve_tts_execution(
        self,
        *,
        form: dict[str, Any] | None = None,
    ) -> tuple[EffectiveDevicePolicy, TtsExecutionTarget]:
        """Resolve live policy + fail-closed A5 TtsExecutionTarget for h2tts /text2audio."""
        devid = self._resolve_devid_for_tts(form=form)
        policy = self.settings.resolve_effective(devid, ensure_device_row=False)
        target = self.quota.resolve_tts_target(
            devid,
            requested_provider=policy.tts_provider,
            tts_slot_id=policy.tts_slot_id,
        )
        return policy, target

    def _get_byok_gemini_tts_provider(self) -> VertexGeminiTtsProvider:
        if self.tts_provider is not None and isinstance(self.tts_provider, VertexGeminiTtsProvider):
            return self.tts_provider
        with self._lock:
            if self._byok_gemini_tts is None:
                self._byok_gemini_tts = VertexGeminiTtsProvider(
                    transport="vertex_sa",
                    model=self.cfg.tts.model,
                    voice=self.cfg.tts.voice,
                    timeout_s=min(10.0, float(self.cfg.tts.timeout_s or 8.0)),
                    cache_enabled=self.cfg.tts.cache_enabled,
                    cache_max_entries=self.cfg.tts.cache_max_entries,
                    cache_max_chars=self.cfg.tts.cache_max_chars,
                    http_post=self._tts_http_post,
                )
            return self._byok_gemini_tts

    def _get_host_tts_provider(self) -> Any:
        if self.tts_provider is not None:
            return self.tts_provider
        with self._lock:
            if self._fallback_host_tts is None:
                prov = build_tts_provider(self.cfg)
                if isinstance(prov, VertexGeminiTtsProvider) and self._tts_http_post is not None:
                    prov._http_post = self._tts_http_post
                self._fallback_host_tts = prov
            return self._fallback_host_tts

    def synthesize_byok_gemini_tts(self, chunk_text: str, params: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        """Synthesize a single h2tts chunk through user vault TTS slot (AI Studio / cmsgw / Vertex SA)."""
        target = params.get("_tts_target")
        if target is not None and getattr(target, "mode", "") in ("slot_cmsgw_relay", "slot_gcp_vertex"):
            tts_loc = resolve_vertex_location(
                self.cfg.tts.model,
                target.gcp_location or "us-central1",
                default_location="us-central1",
            )
            if target.mode == "slot_gcp_vertex":
                prov = VertexGeminiTtsProvider(
                    transport="vertex_sa",
                    project=target.gcp_project or "vertex",
                    location=tts_loc,
                    model=self.cfg.tts.model,
                    voice=self.cfg.tts.voice,
                    timeout_s=min(10.0, float(self.cfg.tts.timeout_s or 8.0)),
                    gcp_sa_file="",
                    gcp_sa_json=target.sa_json,
                    strict_project_pin=False,
                    http_post=self._tts_http_post,
                )
            else:
                prov = VertexGeminiTtsProvider(
                    transport="cmsgw_relay",
                    project=target.gcp_project or "",
                    location=tts_loc,
                    model=self.cfg.tts.model,
                    voice=self.cfg.tts.voice,
                    timeout_s=min(10.0, float(self.cfg.tts.timeout_s or 8.0)),
                    cmsgw_base_url=target.base_url,
                    cmsgw_client_id=target.client_id,
                    cmsgw_auth_mode=target.auth_mode,
                    cmsgw_ed25519_key_file="",
                    cmsgw_ed25519_key_pem=target.ed25519_private_key_pem,
                    cmsgw_token_file="",
                    cmsgw_bearer_token=target.bearer_token,
                    cmsgw_account_mode=target.account_mode,
                    cmsgw_pinned_account_id=target.pinned_account_id,
                    strict_project_pin=False,
                    http_post=self._tts_http_post,
                )
            return prov.synthesize_tts(chunk_text, params)
        prov = self._get_byok_gemini_tts_provider()
        return prov.synthesize_tts(chunk_text, params)

    def synthesize_tts_preview(
        self,
        *,
        user_id: str,
        host_quota_entitled: bool,
        devid: str = "",
        voice: str = "",
        speed: Any = None,
        tts_provider: str = "",
        tts_slot_id: str = "",
        text: str = "",
    ) -> tuple[bytes, str, dict[str, Any]]:
        """Validate inputs, enforce A5 quota isolation, and synthesize playable preview audio."""
        clean_devid = (devid or "").strip()
        policy: EffectiveDevicePolicy | None = None
        if clean_devid:
            policy = self.settings.get_settings_for_user(user_id=user_id, devid=clean_devid)

        raw_text = _PREVIEW_CONTROL_CHARS_RX.sub("", str(text or "")).strip()
        if not raw_text:
            raw_text = DEFAULT_TTS_PREVIEW_TEXT
        if len(raw_text) > 80:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "preview text must be <= 80 characters")

        eff_voice = (voice or "").strip() or (policy.tts_voice if policy else self.cfg.tts.voice) or "Kore"
        if not VOICE_RX.match(eff_voice):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "voice must match [A-Za-z0-9_-]{1,64}")

        if speed is None or speed == "":
            eff_speed = policy.tts_speed if policy and policy.tts_speed is not None else (self.cfg.tts.speed or 1.0)
        elif isinstance(speed, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "speed must be a number")
        else:
            try:
                eff_speed = float(speed)
            except (TypeError, ValueError) as exc:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "speed must be a number") from exc
            if not (0.5 <= eff_speed <= 2.0):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "speed must be within 0.5..2.0")

        req_prov_raw = (tts_provider or "").strip()
        eff_req_prov = normalize_tts_provider(
            req_prov_raw if req_prov_raw else (policy.tts_provider if policy else "sherpa_local"),
            strict=True,
        )
        eff_slot_id = (tts_slot_id or "").strip() or (policy.tts_slot_id if policy else "none")

        if clean_devid:
            target = self.quota.resolve_tts_target(
                clean_devid,
                requested_provider=eff_req_prov,
                tts_slot_id=eff_slot_id,
            )
        else:
            target = self.quota.resolve_tts_target_for_user(
                user_id=user_id,
                host_quota_entitled=host_quota_entitled,
                requested_provider=eff_req_prov,
                tts_slot_id=eff_slot_id,
            )

        try:
            if target.mode == "byok_gemini_ai_studio":
                prov = self._get_byok_gemini_tts_provider()
                res = prov.synthesize_pcm(
                    raw_text,
                    voice=eff_voice,
                    speed=eff_speed,
                    byok_api_key=target.api_key,
                    byok_base_url=target.base_url,
                )
            elif target.mode in ("slot_cmsgw_relay", "slot_gcp_vertex"):
                audio_bytes, meta = self.synthesize_byok_gemini_tts(
                    raw_text,
                    {"_voice": eff_voice, "_speed": eff_speed, "_tts_target": target},
                )
                wav_bytes, ctype = pcm16_to_audio_response(audio_bytes, sample_rate=SAMPLE_RATE)
                return wav_bytes, ctype, {
                    "mode": target.mode,
                    "voice": eff_voice,
                    "provider_id": target.provider_id,
                    "engine": meta.get("tts_engine", "vertex_gemini"),
                }
            else:
                prov = self._get_host_tts_provider()
                res = prov.synthesize_pcm(
                    raw_text,
                    voice=eff_voice,
                    speed=eff_speed,
                )
        except TtsProviderError as exc:
            safe_msg = redact_secret(exc.message, target.api_key)
            raise PortalError(
                f"TTS_PREVIEW_{exc.code.upper()}",
                f"語音試聽合成失敗：{safe_msg}",
                http_status=502,
            ) from exc

        audio_bytes, ctype = pcm16_to_audio_response(res.pcm_s16le_16k, sample_rate=getattr(prov, "sample_rate", SAMPLE_RATE))
        return audio_bytes, ctype, {
            "mode": target.mode,
            "voice": eff_voice,
            "provider_id": target.provider_id,
            "engine": res.engine,
        }

    def get_routing_summary(self, *, user_id: str, devid: str) -> dict[str, Any]:
        """Build authoritative non-secret LLM & TTS routing/source summary for UI/API."""
        policy = self.settings.get_settings_for_user(user_id=user_id, devid=devid)

        # LLM route
        llm_info: dict[str, Any]
        try:
            llm_target = self.resolve_llm_execution(devid, policy=policy)
            if llm_target.mode == "none":
                llm_info = {
                    "source": "zero_ai",
                    "provider_id": "none",
                    "slot_id": "none",
                    "model": "",
                    "account_label": "Zero-AI 純本機模式（停用雲端 LLM，保留本機指令）",
                    "endpoint_hint": "local",
                    "credential_label": "",
                    "key_masked": "",
                }
            elif llm_target.mode == "host_default":
                if (self.cfg.llm_direct.api or "vertex").lower() == "vertex":
                    ep = self.cfg.cmsgw.base_url or "Vertex AI (cmsgw)"
                    acc = (
                        f"Host cmsgw（client_id={self.cfg.cmsgw.client_id}｜"
                        f"GCP project={self.cfg.gcp.project}｜{self.cfg.cmsgw.base_url or '未設定 URL'}）"
                    )
                else:
                    ep = self.cfg.llm_direct.openai_base_url or "https://api.openai.com/v1"
                    acc = f"Host OpenAI（{ep}）"
                llm_info = {
                    "source": "host_cmsgw",
                    "provider_id": llm_target.provider_id,
                    "slot_id": policy.llm_slot_id,
                    "model": policy.llm_model,
                    "account_label": acc,
                    "endpoint_hint": ep,
                    "credential_label": "",
                    "key_masked": "",
                }
            else:
                ep = llm_target.base_url or default_vendor_base_url(llm_target.provider_id)
                eff_model = (
                    policy.llm_model
                    if (policy.llm_model and policy.llm_model_explicit)
                    else (llm_target.default_model or policy.llm_model)
                )
                lbl_prefix = f"{llm_target.credential_label} · " if llm_target.credential_label else ""
                llm_info = {
                    "source": "byok",
                    "provider_id": llm_target.provider_id,
                    "slot_id": getattr(llm_target, "slot_id", policy.llm_slot_id) or policy.llm_slot_id,
                    "model": eff_model,
                    "account_label": f"Vault · {lbl_prefix}{llm_target.provider_id}（{llm_target.key_masked}｜{ep or '預設端點'}）",
                    "endpoint_hint": ep,
                    "credential_label": llm_target.credential_label,
                    "key_masked": llm_target.key_masked,
                }
        except PortalQuotaError as qexc:
            llm_info = {
                "source": "blocked_byok_required",
                "provider_id": policy.llm_provider,
                "slot_id": policy.llm_slot_id,
                "model": policy.llm_model,
                "account_label": f"已阻斷（{qexc.code}：請於憑證庫建立帳號金鑰）",
                "endpoint_hint": "",
                "credential_label": "",
                "key_masked": "",
            }

        # TTS route
        tts_info: dict[str, Any]
        try:
            tts_target = self.quota.resolve_tts_target(
                devid,
                requested_provider=policy.tts_provider,
                tts_slot_id=policy.tts_slot_id,
            )
            if tts_target.mode in ("sherpa_local", "host_default") and policy.tts_provider == "sherpa_local":
                tts_info = {
                    "source": "sherpa_local",
                    "provider_id": "sherpa_local",
                    "slot_id": "none",
                    "model": "vits-icefall-zh-aishell3",
                    "voice": policy.tts_voice,
                    "speed": policy.tts_speed,
                    "account_label": "Host 本地 Sherpa VITS 離線語音（零雲端費用）",
                    "endpoint_hint": "local",
                    "credential_label": "",
                    "key_masked": "",
                }
            elif tts_target.mode == "host_default":
                raw_tts = (self.cfg.tts.provider or "sherpa_vits").strip().lower()
                ep = "local"
                acc = f"Host 本地語音（{raw_tts}）"
                tts_model = raw_tts
                tts_info = {
                    "source": "sherpa_local" if raw_tts in ("sherpa_vits", "sherpa_local") else "host_cmsgw",
                    "provider_id": tts_target.provider_id,
                    "slot_id": policy.tts_slot_id,
                    "model": tts_model,
                    "voice": policy.tts_voice,
                    "speed": policy.tts_speed,
                    "account_label": acc,
                    "endpoint_hint": ep,
                    "credential_label": "",
                    "key_masked": "",
                }
            else:
                ep = tts_target.base_url or default_vendor_base_url(tts_target.provider_id)
                lbl_prefix = f"{tts_target.credential_label} · " if tts_target.credential_label else ""
                tts_info = {
                    "source": "byok_gemini_ai_studio" if tts_target.provider_id == "gemini_ai_studio" else "slot",
                    "provider_id": tts_target.provider_id,
                    "slot_id": getattr(tts_target, "slot_id", policy.tts_slot_id) or policy.tts_slot_id,
                    "model": self.cfg.tts.model,
                    "voice": policy.tts_voice,
                    "speed": policy.tts_speed,
                    "account_label": f"Vault · {lbl_prefix}{tts_target.provider_id}（{tts_target.key_masked}｜{ep or '預設端點'}）",
                    "endpoint_hint": ep,
                    "credential_label": tts_target.credential_label,
                    "key_masked": tts_target.key_masked,
                }
        except PortalQuotaError as qexc:
            tts_info = {
                "source": "blocked_byok_required",
                "provider_id": policy.tts_provider,
                "slot_id": policy.tts_slot_id,
                "model": self.cfg.tts.model,
                "voice": policy.tts_voice,
                "speed": policy.tts_speed,
                "account_label": f"已阻斷（{qexc.code}：請綁定有效的 TTS 憑證或切換為 sherpa_local）",
                "endpoint_hint": "",
                "credential_label": "",
                "key_masked": "",
            }

        return {"llm": llm_info, "tts": tts_info}

    def test_byok_credential(
        self,
        *,
        user_id: str,
        provider_id: str,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        slot_id: str = "",
        client_id: str = "",
        account_mode: str | None = None,
        auth_mode: str = "ed25519",
        ed25519_private_key_pem: str = "",
        bearer_token: str = "",
        pinned_account_id: str = "",
        gcp_project: str = "",
        gcp_location: str = "",
        sa_json: str = "",
        inline_only: bool = False,
    ) -> dict[str, Any]:
        """Run a lightweight, secret-redacted connectivity probe (<= 10s) for a saved or unsaved slot."""
        raw_slot_id = str(slot_id or "").strip()
        raw_key = str(api_key or "").strip()
        raw_url = str(base_url or "").strip()
        raw_pem = str(ed25519_private_key_pem or "").strip()
        raw_bearer = str(bearer_token or "").strip()
        raw_sa = str(sa_json or "").strip()
        raw_cid = str(client_id or "").strip()
        raw_pinned = str(pinned_account_id or "").strip()
        raw_proj = str(gcp_project or "").strip()
        raw_loc = str(gcp_location or "").strip()
        clean_model = _validate_default_model(str(model or ""))
        has_inline_secret = bool(raw_key or raw_pem or raw_bearer or raw_sa)
        has_inline_meta = bool(raw_url or raw_cid or raw_pinned or raw_proj)

        if raw_slot_id and not has_inline_secret and not inline_only:
            cred = self.credentials.resolve_slot(user_id=user_id, slot_id=raw_slot_id)
            if cred is None:
                raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
            clean_pid = cred.provider_kind
            eff_key = cred.api_key
            eff_url = _validate_base_url(clean_pid, raw_url) if raw_url else cred.base_url
            eff_model = clean_model or cred.default_model
            if clean_pid in ("cmsgw_relay", "gcp_vertex"):
                eff_loc = resolve_vertex_location(
                    eff_model,
                    raw_loc or cred.gcp_location,
                    default_location="us-central1",
                )
                return {
                    "ok": True,
                    "provider_id": clean_pid,
                    "slot_id": cred.slot_id,
                    "endpoint": eff_url or "vertex-sa",
                    "model": eff_model,
                    "location": eff_loc,
                    "latency_ms": 0,
                    "status_code": 200,
                    "message": f"憑證槽位 {cred.label}（{cred.provider_kind} / {cred.account_mode}）格式與解密驗證通過。",
                }
        else:
            clean_pid = self.credentials._validate_provider_id(provider_id)
            if clean_pid in ("cmsgw_relay", "gcp_vertex"):
                if not inline_only and not has_inline_secret and not has_inline_meta:
                    cred = self.credentials.resolve_decrypted_credential(
                        user_id=user_id,
                        preferred_provider_id=clean_pid,
                    )
                    if cred is not None:
                        eff_url = _validate_base_url(clean_pid, raw_url) if raw_url else cred.base_url
                        eff_model = clean_model or cred.default_model
                        eff_loc = resolve_vertex_location(
                            eff_model,
                            raw_loc or cred.gcp_location,
                            default_location="us-central1",
                        )
                        return {
                            "ok": True,
                            "provider_id": clean_pid,
                            "slot_id": cred.slot_id,
                            "endpoint": eff_url or "vertex-sa",
                            "model": eff_model,
                            "location": eff_loc,
                            "latency_ms": 0,
                            "status_code": 200,
                            "message": f"憑證槽位 {cred.label} 解密驗證通過。",
                        }
                built = build_validated_slot_parts(
                    provider_kind=clean_pid,
                    label=clean_pid,
                    base_url=raw_url,
                    default_model=clean_model,
                    account_mode=account_mode,
                    api_key=raw_key,
                    client_id=raw_cid,
                    auth_mode=auth_mode,
                    ed25519_private_key_pem=raw_pem,
                    bearer_token=raw_bearer,
                    pinned_account_id=raw_pinned,
                    gcp_project=raw_proj,
                    gcp_location=raw_loc,
                    sa_json=raw_sa,
                )
                eff_loc = resolve_vertex_location(
                    built["default_model"],
                    str(built["secret_payload"].get("gcp_location") or ""),
                    default_location="us-central1",
                )
                return {
                    "ok": True,
                    "provider_id": clean_pid,
                    "endpoint": built["base_url"] or "vertex-sa",
                    "model": built["default_model"],
                    "location": eff_loc,
                    "latency_ms": 0,
                    "status_code": 200,
                    "message": f"{clean_pid} 憑證與設定格式驗證通過。",
                }
            if raw_key or inline_only:
                eff_key = _validate_api_key(raw_key)
                eff_url = _validate_base_url(clean_pid, raw_url)
                eff_model = clean_model
            else:
                cred = self.credentials.resolve_decrypted_credential(
                    user_id=user_id,
                    preferred_provider_id=clean_pid,
                )
                if cred is None:
                    raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential not found")
                eff_key = cred.api_key
                eff_url = _validate_base_url(clean_pid, raw_url) if raw_url else cred.base_url
                eff_model = clean_model or cred.default_model

        return probe_byok_http_endpoint(
            provider_id=clean_pid,
            api_key=eff_key,
            base_url=eff_url,
            model=eff_model,
            http_fn=self._byok_http_fn,
            timeout_s=10.0,
        )

    def record_business_heartbeat(self, *, device_id: str) -> None:
        self.registry.register_or_touch(device_id, touch_turn=False)
        self.telemetry.record_heartbeat(devid=device_id)

    def record_turn_result(
        self,
        *,
        policy: EffectiveDevicePolicy,
        turn_id: str | None,
        sid: str,
        transcript: str,
        reply_text: str,
        domain: str = "",
        intent: str = "",
        tool_calls: list[Any] | None = None,
        stt_ms: int = 0,
        llm_ms: int = 0,
        tts_ms: int = 0,
        total_ms: int = 0,
        is_error: bool = False,
        error_code: str | None = None,
    ) -> None:
        """Update per-device telemetry and save conversation turn if save_history is enabled."""
        self.telemetry.record_turn_event(
            devid=policy.devid,
            total_ms=total_ms,
            is_error=is_error,
            error_code=error_code,
        )
        if not is_error and transcript:
            self.history.record_turn(
                turn_id=turn_id,
                user_id=policy.owner_user_id,
                owner_user_id=policy.owner_user_id,
                devid=policy.devid,
                sid=sid,
                transcript=transcript,
                reply_text=reply_text,
                domain=domain,
                intent=intent,
                tool_calls=tool_calls,
                stt_ms=stt_ms,
                llm_ms=llm_ms,
                tts_ms=tts_ms,
                total_ms=total_ms,
                save_history=policy.save_history,
            )

    def set_mqtt_broker(self, broker: Any) -> None:
        self.mqtt_broker = broker

    def close(self) -> None:
        if self.mqtt_broker is not None:
            try:
                self.mqtt_broker.close()
            except Exception:
                pass
        self.db.close()
