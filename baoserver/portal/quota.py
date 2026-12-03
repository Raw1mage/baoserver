"""Fail-closed D-13 QuotaGuard preventing non-host tenants from hitting host cmsgw quota (A3)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from baoserver.core.config import BaoConfig
from baoserver.portal.crypto import CredentialStore, DecryptedCredential, mask_api_key
from baoserver.portal.db import PortalQuotaError
from baoserver.portal.devices import DeviceRegistry
from baoserver.portal.settings import normalize_tts_provider

BYOK_REQUIRED_TTS = "請先到管理後台設定您的 API 金鑰後再開始對話。"
UNBOUND_DEVICE_TTS = "此音箱尚未綁定帳號，請對我說「配對」取得六位數配對碼，再到網頁完成綁定。"
QuotaError = PortalQuotaError


@dataclass(frozen=True)
class LlmExecutionTarget:
    mode: str  # "host_default" | "byok_gemini_ai_studio" | "byok_openai"
    owner_user_id: str | None
    host_quota_entitled: bool
    provider_id: str
    api_key: str = ""
    base_url: str = ""
    default_model: str = ""
    credential_label: str = ""
    key_masked: str = ""

    def __repr__(self) -> str:
        return (
            f"LlmExecutionTarget(mode={self.mode!r}, owner_user_id={self.owner_user_id!r}, "
            f"host_quota_entitled={self.host_quota_entitled!r}, provider_id={self.provider_id!r}, "
            f"default_model={self.default_model!r}, base_url={self.base_url!r}, "
            f"api_key={'<REDACTED>' if self.api_key else ''!r})"
        )


@dataclass(frozen=True)
class TtsExecutionTarget:
    mode: str  # "host_default" | "byok_gemini_ai_studio"
    owner_user_id: str | None
    host_quota_entitled: bool
    provider_id: str
    api_key: str = ""
    base_url: str = ""
    credential_label: str = ""
    key_masked: str = ""

    def __repr__(self) -> str:
        return (
            f"TtsExecutionTarget(mode={self.mode!r}, owner_user_id={self.owner_user_id!r}, "
            f"host_quota_entitled={self.host_quota_entitled!r}, provider_id={self.provider_id!r}, "
            f"base_url={self.base_url!r}, api_key={'<REDACTED>' if self.api_key else ''!r})"
        )


def _target_from_credential(cred: DecryptedCredential, *, host_quota_entitled: bool) -> LlmExecutionTarget:
    mode = "byok_gemini_ai_studio" if cred.provider_id == "gemini_ai_studio" else "byok_openai"
    return LlmExecutionTarget(
        mode=mode,
        owner_user_id=cred.user_id,
        host_quota_entitled=host_quota_entitled,
        provider_id=cred.provider_id,
        api_key=cred.api_key,
        base_url=cred.base_url,
        default_model=cred.default_model,
        credential_label=cred.label,
        key_masked=mask_api_key(cred.api_key),
    )


class QuotaGuard:
    """Strictly enforces D-13: only host_quota_entitled owners may reach host cmsgw quota."""

    def __init__(
        self,
        registry: DeviceRegistry,
        credentials: CredentialStore,
        cfg: BaoConfig,
        *,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.registry = registry
        self.credentials = credentials
        self.cfg = cfg
        self._log_fn = log_fn

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def resolve_llm_execution(
        self,
        device_id: str,
        *,
        preferred_provider_id: str | None = None,
    ) -> LlmExecutionTarget:
        """Resolve LLM execution credential/target or FAIL CLOSED with PortalQuotaError."""
        owner = self.registry.get_owner(device_id)
        if owner is None:
            if self.cfg.portal.legacy_single_device and self.registry.owner_count() == 0:
                host_pid = "host_vertex" if (self.cfg.llm_direct.api or "vertex").lower() == "vertex" else "host_openai"
                return LlmExecutionTarget(
                    mode="host_default",
                    owner_user_id=None,
                    host_quota_entitled=True,
                    provider_id=host_pid,
                )
            self._emit(
                {
                    "kind": "portal.quota.denied",
                    "code": "QUOTA_DEVICE_UNBOUND",
                    "devid": device_id,
                }
            )
            raise PortalQuotaError(
                "QUOTA_DEVICE_UNBOUND",
                UNBOUND_DEVICE_TTS,
                http_status=403,
            )

        pref = (preferred_provider_id or "").strip().lower()
        if not owner.host_quota_entitled:
            # Fail closed for non-host tenants: NEVER fall back to host cmsgw quota.
            byok_pref = pref if pref in ("gemini_ai_studio", "openai", "openai_compat") else None
            cred = self.credentials.resolve_decrypted_credential(
                user_id=owner.user_id,
                preferred_provider_id=byok_pref,
            )
            if cred is None and byok_pref is not None:
                # If preferred BYOK provider has no key, require an explicitly saved key rather than falling back to host.
                cred = None
            if cred is None:
                self._emit(
                    {
                        "kind": "portal.quota.denied",
                        "code": "QUOTA_BYOK_REQUIRED",
                        "devid": device_id,
                        "user_id": owner.user_id,
                    }
                )
                raise PortalQuotaError(
                    "QUOTA_BYOK_REQUIRED",
                    BYOK_REQUIRED_TTS,
                    http_status=402,
                )
            return _target_from_credential(cred, host_quota_entitled=False)

        # Host-entitled owner: may explicitly use saved BYOK provider, else host default cmsgw/llm.
        if pref in ("gemini_ai_studio", "openai", "openai_compat"):
            cred = self.credentials.resolve_decrypted_credential(
                user_id=owner.user_id,
                preferred_provider_id=pref,
            )
            if cred is None:
                raise PortalQuotaError(
                    "QUOTA_BYOK_REQUIRED",
                    BYOK_REQUIRED_TTS,
                    http_status=402,
                )
            return _target_from_credential(cred, host_quota_entitled=True)

        host_pid = "host_vertex" if (self.cfg.llm_direct.api or "vertex").lower() == "vertex" else "host_openai"
        return LlmExecutionTarget(
            mode="host_default",
            owner_user_id=owner.user_id,
            host_quota_entitled=True,
            provider_id=host_pid,
        )

    def _host_tts_provider_id(self) -> str:
        raw_p = (self.cfg.tts.provider or "sherpa_vits").strip().lower()
        if raw_p == "vertex_gemini":
            if (self.cfg.tts.transport or "cmsgw_relay").strip().lower() == "cmsgw_relay":
                return "vertex_cmsgw"
            return "vertex_sa"
        return raw_p

    def resolve_tts_target_for_user(
        self,
        *,
        user_id: str,
        host_quota_entitled: bool,
        requested_provider: str | None = None,
        devid: str = "",
    ) -> TtsExecutionTarget:
        """Resolve TTS target for an authenticated user (strict D-13 fail-closed)."""
        req = normalize_tts_provider(requested_provider, strict=True)
        host_pid = self._host_tts_provider_id()
        if not host_quota_entitled:
            if req == "vertex_cmsgw":
                self._emit(
                    {
                        "kind": "portal.quota.denied",
                        "code": "QUOTA_BYOK_REQUIRED",
                        "scope": "tts",
                        "devid": devid,
                        "user_id": user_id,
                    }
                )
                raise PortalQuotaError(
                    "QUOTA_BYOK_REQUIRED",
                    "非主機配額帳號無法使用主機 Vertex cmsgw TTS，請設定 gemini_ai_studio BYOK 金鑰。",
                    http_status=402,
                )
            cred = self.credentials.resolve_decrypted_credential(
                user_id=user_id,
                preferred_provider_id="gemini_ai_studio",
            )
            if cred is None:
                self._emit(
                    {
                        "kind": "portal.quota.denied",
                        "code": "QUOTA_BYOK_REQUIRED",
                        "scope": "tts",
                        "devid": devid,
                        "user_id": user_id,
                    }
                )
                raise PortalQuotaError(
                    "QUOTA_BYOK_REQUIRED",
                    "非主機配額帳號需先設定 gemini_ai_studio BYOK 金鑰才能使用 TTS。",
                    http_status=402,
                )
            return TtsExecutionTarget(
                mode="byok_gemini_ai_studio",
                owner_user_id=user_id,
                host_quota_entitled=False,
                provider_id="gemini_ai_studio",
                api_key=cred.api_key,
                base_url=cred.base_url,
                credential_label=cred.label,
                key_masked=mask_api_key(cred.api_key),
            )

        if req == "gemini_ai_studio":
            cred = self.credentials.resolve_decrypted_credential(
                user_id=user_id,
                preferred_provider_id="gemini_ai_studio",
            )
            if cred is None:
                raise PortalQuotaError(
                    "QUOTA_BYOK_REQUIRED",
                    "已選擇 gemini_ai_studio TTS，但尚未設定 gemini_ai_studio BYOK 金鑰。",
                    http_status=402,
                )
            return TtsExecutionTarget(
                mode="byok_gemini_ai_studio",
                owner_user_id=user_id,
                host_quota_entitled=True,
                provider_id="gemini_ai_studio",
                api_key=cred.api_key,
                base_url=cred.base_url,
                credential_label=cred.label,
                key_masked=mask_api_key(cred.api_key),
            )

        return TtsExecutionTarget(
            mode="host_default",
            owner_user_id=user_id,
            host_quota_entitled=True,
            provider_id=host_pid,
        )

    def resolve_tts_target(
        self,
        devid: str,
        *,
        requested_provider: str | None = None,
    ) -> TtsExecutionTarget:
        """Resolve TTS execution target for a device or FAIL CLOSED with PortalQuotaError."""
        owner = self.registry.get_owner(devid)
        if owner is None:
            if self.cfg.portal.legacy_single_device and self.registry.owner_count() == 0:
                return TtsExecutionTarget(
                    mode="host_default",
                    owner_user_id=None,
                    host_quota_entitled=True,
                    provider_id=self._host_tts_provider_id(),
                )
            self._emit(
                {
                    "kind": "portal.quota.denied",
                    "code": "QUOTA_DEVICE_UNBOUND",
                    "scope": "tts",
                    "devid": devid,
                }
            )
            raise PortalQuotaError(
                "QUOTA_DEVICE_UNBOUND",
                UNBOUND_DEVICE_TTS,
                http_status=403,
            )
        return self.resolve_tts_target_for_user(
            user_id=owner.user_id,
            host_quota_entitled=owner.host_quota_entitled,
            requested_provider=requested_provider,
            devid=devid,
        )
