"""Coordinated portal runtime linking SQLite stores with live voice pipeline hooks."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import AuthService
from baoserver.portal.crypto import ByokCrypto, CredentialStore
from baoserver.portal.db import PortalDatabase
from baoserver.portal.devices import DeviceRegistry
from baoserver.portal.history import HistoryStore
from baoserver.portal.pairing import PairingService
from baoserver.portal.quota import LlmExecutionTarget, QuotaGuard
from baoserver.portal.sessions import SessionStore
from baoserver.portal.settings import EffectiveDevicePolicy, SettingsStore
from baoserver.portal.telemetry import DeviceTelemetry

_SESSION_POLICY_TTL_S = 180.0


class PortalRuntime:
    """In-process facade coordinating DB, auth, pairing, BYOK, quota, settings, history, and telemetry."""

    def __init__(
        self,
        cfg: BaoConfig,
        *,
        db_path: str | None = None,
        master_key: bytes | None = None,
        crypto: ByokCrypto | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = PortalDatabase(db_path or cfg.portal.db_path)
        self.auth = AuthService(self.db, log_fn=log_fn)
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
        self.history = HistoryStore(self.db, log_fn=log_fn)
        self.telemetry = DeviceTelemetry(self.db, log_fn=log_fn)
        self._lock = threading.Lock()
        self._sid_to_devid: dict[str, tuple[str, float]] = {}
        self._last_active_devid: str | None = None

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
        """Resolve fail-closed D-13 LLM execution target for device_id."""
        pref = None
        if policy is not None and policy.llm_provider in ("gemini_ai_studio", "openai", "openai_compat"):
            pref = policy.llm_provider
        return self.quota.resolve_llm_execution(device_id, preferred_provider_id=pref)

    def resolve_policy_for_device(self, device_id: str) -> EffectiveDevicePolicy:
        return self.settings.resolve_effective(device_id, ensure_device_row=False)

    def resolve_tts_overrides(self, *, form: dict[str, Any] | None = None) -> tuple[str | None, float | None]:
        """Resolve live (tts_voice, tts_speed) override for h2tts /text2audio requests."""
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
        policy = self.settings.resolve_effective(devid, ensure_device_row=False)
        return policy.tts_voice, policy.tts_speed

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

    def close(self) -> None:
        self.db.close()
