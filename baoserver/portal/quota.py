"""Fail-closed per-box QuotaGuard resolving ONLY owner_user_id's own vault slots or sherpa_local (A3/A5)."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import Any, Callable

from baoserver.core.config import BaoConfig
from baoserver.portal.crypto import CredentialStore, DecryptedCredential, mask_api_key
from baoserver.portal.db import PortalQuotaError
from baoserver.portal.devices import DeviceRegistry
from baoserver.portal.settings import normalize_tts_provider

BYOK_REQUIRED_TTS = "請先到管理後台建立並綁定您的 AI 憑證槽位，或切換為純本機模式。"
UNBOUND_DEVICE_TTS = "此音箱尚未綁定帳號，請對我說「配對」取得六位數配對碼，再到網頁完成綁定。"
QuotaError = PortalQuotaError


@dataclass(frozen=True)
class LlmExecutionTarget:
    mode: str  # "none" | "slot_cmsgw_relay" | "slot_gcp_vertex" | "slot_vertex_oauth" | "byok_gemini_ai_studio" | "byok_openai"
    owner_user_id: str | None
    host_quota_entitled: bool
    provider_id: str
    api_key: str = ""
    base_url: str = ""
    default_model: str = ""
    credential_label: str = ""
    key_masked: str = ""
    slot_id: str = ""
    account_mode: str = "n/a"
    client_id: str = ""
    auth_mode: str = "ed25519"
    ed25519_private_key_pem: str = ""
    bearer_token: str = ""
    pinned_account_id: str = ""
    gcp_project: str = ""
    gcp_location: str = ""
    sa_json: str = ""
    refresh_token: str = ""
    access_token: str = ""
    access_token_expires_at: int = 0
    token_uri: str = "https://oauth2.googleapis.com/token"
    oauth_cred_hash: str = ""
    oauth_refresh_fn: Callable[[bool], str] | None = field(default=None, repr=False, compare=False)

    def __repr__(self) -> str:
        return (
            f"LlmExecutionTarget(mode={self.mode!r}, owner_user_id={self.owner_user_id!r}, "
            f"slot_id={self.slot_id!r}, provider_id={self.provider_id!r}, "
            f"default_model={self.default_model!r}, base_url={self.base_url!r}, secrets='<REDACTED>')"
        )


@dataclass(frozen=True)
class TtsExecutionTarget:
    mode: str  # "sherpa_local" | "slot_cmsgw_relay" | "slot_gcp_vertex" | "slot_vertex_oauth" | "byok_gemini_ai_studio"
    owner_user_id: str | None
    host_quota_entitled: bool
    provider_id: str
    api_key: str = ""
    base_url: str = ""
    credential_label: str = ""
    key_masked: str = ""
    slot_id: str = ""
    account_mode: str = "n/a"
    client_id: str = ""
    auth_mode: str = "ed25519"
    ed25519_private_key_pem: str = ""
    bearer_token: str = ""
    pinned_account_id: str = ""
    gcp_project: str = ""
    gcp_location: str = ""
    sa_json: str = ""
    refresh_token: str = ""
    access_token: str = ""
    access_token_expires_at: int = 0
    token_uri: str = "https://oauth2.googleapis.com/token"
    oauth_cred_hash: str = ""
    oauth_refresh_fn: Callable[[bool], str] | None = field(default=None, repr=False, compare=False)

    def __repr__(self) -> str:
        return (
            f"TtsExecutionTarget(mode={self.mode!r}, owner_user_id={self.owner_user_id!r}, "
            f"slot_id={self.slot_id!r}, provider_id={self.provider_id!r}, secrets='<REDACTED>')"
        )


def _oauth_cred_hash(cred: DecryptedCredential) -> str:
    if cred.provider_kind != "vertex_oauth":
        return ""
    raw = f"{cred.refresh_token}|{cred.google_sub}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _require_oauth_project(cred: DecryptedCredential) -> None:
    if cred.provider_kind == "vertex_oauth" and not str(cred.gcp_project or "").strip():
        raise PortalQuotaError(
            "OAUTH_PROJECT_REQUIRED",
            "Vertex AI 槽位尚未選定 GCP 專案，請到管理後台 AI 設定選擇專案。",
            http_status=409,
        )


def _target_from_credential(cred: DecryptedCredential) -> LlmExecutionTarget:
    _require_oauth_project(cred)
    pkind = cred.provider_kind
    if pkind == "cmsgw_relay":
        mode = "slot_cmsgw_relay"
    elif pkind == "gcp_vertex":
        mode = "slot_gcp_vertex"
    elif pkind == "vertex_oauth":
        mode = "slot_vertex_oauth"
    elif pkind == "gemini_ai_studio":
        mode = "byok_gemini_ai_studio"
    else:
        mode = "byok_openai"
    masked = mask_api_key(cred.google_email) if (pkind == "vertex_oauth" and cred.google_email) else mask_api_key(cred.api_key or cred.client_id or cred.gcp_project)
    return LlmExecutionTarget(
        mode=mode,
        owner_user_id=cred.user_id,
        host_quota_entitled=False,
        provider_id=pkind,
        api_key=cred.api_key,
        base_url=cred.base_url,
        default_model=cred.default_model,
        credential_label=cred.label,
        key_masked=masked,
        slot_id=cred.slot_id,
        account_mode=cred.account_mode,
        client_id=cred.client_id,
        auth_mode=cred.auth_mode,
        ed25519_private_key_pem=cred.ed25519_private_key_pem,
        bearer_token=cred.bearer_token,
        pinned_account_id=cred.pinned_account_id,
        gcp_project=cred.gcp_project,
        gcp_location=cred.gcp_location,
        sa_json=cred.sa_json,
        refresh_token=cred.refresh_token,
        access_token=cred.access_token,
        access_token_expires_at=cred.access_token_expires_at,
        token_uri=cred.token_uri,
        oauth_cred_hash=_oauth_cred_hash(cred),
    )


def _tts_target_from_credential(cred: DecryptedCredential) -> TtsExecutionTarget:
    _require_oauth_project(cred)
    pkind = cred.provider_kind
    if pkind == "cmsgw_relay":
        mode = "slot_cmsgw_relay"
    elif pkind == "gcp_vertex":
        mode = "slot_gcp_vertex"
    elif pkind == "vertex_oauth":
        mode = "slot_vertex_oauth"
    elif pkind == "gemini_ai_studio":
        mode = "byok_gemini_ai_studio"
    else:
        raise PortalQuotaError(
            "QUOTA_BYOK_REQUIRED",
            f"憑證類型 {pkind} 不支援 TTS 語音合成，請選擇 sherpa_local 或相容的 TTS 槽位。",
            http_status=402,
        )
    masked = mask_api_key(cred.google_email) if (pkind == "vertex_oauth" and cred.google_email) else mask_api_key(cred.api_key or cred.client_id or cred.gcp_project)
    return TtsExecutionTarget(
        mode=mode,
        owner_user_id=cred.user_id,
        host_quota_entitled=False,
        provider_id=pkind,
        api_key=cred.api_key,
        base_url=cred.base_url,
        credential_label=cred.label,
        key_masked=masked,
        slot_id=cred.slot_id,
        account_mode=cred.account_mode,
        client_id=cred.client_id,
        auth_mode=cred.auth_mode,
        ed25519_private_key_pem=cred.ed25519_private_key_pem,
        bearer_token=cred.bearer_token,
        pinned_account_id=cred.pinned_account_id,
        gcp_project=cred.gcp_project,
        gcp_location=cred.gcp_location,
        sa_json=cred.sa_json,
        refresh_token=cred.refresh_token,
        access_token=cred.access_token,
        access_token_expires_at=cred.access_token_expires_at,
        token_uri=cred.token_uri,
        oauth_cred_hash=_oauth_cred_hash(cred),
    )


class QuotaGuard:
    """Strictly fail-closed tenant resolver: zero host quota & zero cross-tenant fallback."""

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

    def resolve_box_execution(
        self,
        device_id: str,
        *,
        llm_slot_id: str | None = None,
        preferred_provider_id: str | None = None,
    ) -> LlmExecutionTarget:
        """Resolve execution target for a box strictly from owner_user_id's own vault (or 'none')."""
        owner = self.registry.get_owner(device_id)
        if owner is None:
            self._emit({"kind": "portal.quota.denied", "code": "QUOTA_DEVICE_UNBOUND", "devid": device_id})
            raise PortalQuotaError("QUOTA_DEVICE_UNBOUND", UNBOUND_DEVICE_TTS, http_status=403)

        slot_val = (llm_slot_id or "").strip()
        if not slot_val:
            ds_row = self.registry.db.fetchone(
                "SELECT llm_slot_id FROM device_settings WHERE devid = ?",
                (device_id,),
            )
            slot_val = str((ds_row or {}).get("llm_slot_id") or "").strip()

        if slot_val and slot_val.lower() != "none":
            cred = self.credentials.resolve_slot(user_id=owner.user_id, slot_id=slot_val)
            if cred is None:
                self._emit(
                    {
                        "kind": "portal.quota.denied",
                        "code": "QUOTA_BYOK_REQUIRED",
                        "devid": device_id,
                        "user_id": owner.user_id,
                    }
                )
                raise PortalQuotaError("QUOTA_BYOK_REQUIRED", BYOK_REQUIRED_TTS, http_status=402)
            return _target_from_credential(cred)

        pref = (preferred_provider_id or "").strip().lower()
        if pref in ("cmsgw_relay", "gcp_vertex", "vertex_oauth", "gemini_ai_studio", "openai", "openai_compat"):
            cred = self.credentials.resolve_decrypted_credential(
                user_id=owner.user_id,
                preferred_provider_id=pref,
            )
            if cred is None:
                self._emit(
                    {
                        "kind": "portal.quota.denied",
                        "code": "QUOTA_BYOK_REQUIRED",
                        "devid": device_id,
                        "user_id": owner.user_id,
                    }
                )
                raise PortalQuotaError("QUOTA_BYOK_REQUIRED", BYOK_REQUIRED_TTS, http_status=402)
            return _target_from_credential(cred)

        return LlmExecutionTarget(
            mode="none",
            owner_user_id=owner.user_id,
            host_quota_entitled=False,
            provider_id="none",
            slot_id="none",
        )

    def resolve_llm_execution(
        self,
        device_id: str,
        *,
        preferred_provider_id: str | None = None,
        llm_slot_id: str | None = None,
    ) -> LlmExecutionTarget:
        """Backward-compatible wrapper raising QUOTA_BYOK_REQUIRED when box has no AI slot."""
        target = self.resolve_box_execution(
            device_id,
            llm_slot_id=llm_slot_id,
            preferred_provider_id=preferred_provider_id,
        )
        if target.mode == "none":
            owner = self.registry.get_owner(device_id)
            if owner is not None and (llm_slot_id or "").strip().lower() != "none":
                ds_row = self.registry.db.fetchone(
                    "SELECT llm_slot_id FROM device_settings WHERE devid = ?",
                    (device_id,),
                )
                if ds_row is None or ds_row.get("llm_slot_id") is None:
                    cred = self.credentials.resolve_decrypted_credential(user_id=owner.user_id)
                    if cred is not None:
                        return _target_from_credential(cred)
            self._emit(
                {
                    "kind": "portal.quota.denied",
                    "code": "QUOTA_BYOK_REQUIRED",
                    "devid": device_id,
                    "user_id": target.owner_user_id,
                }
            )
            raise PortalQuotaError("QUOTA_BYOK_REQUIRED", BYOK_REQUIRED_TTS, http_status=402)
        return target

    def resolve_tts_target_for_user(
        self,
        *,
        user_id: str,
        host_quota_entitled: bool = False,
        requested_provider: str | None = None,
        tts_slot_id: str | None = None,
        devid: str = "",
    ) -> TtsExecutionTarget:
        """Resolve TTS target for an authenticated user: sherpa_local default or user's cloud slot."""
        del host_quota_entitled
        req = normalize_tts_provider(requested_provider, strict=True)
        slot_val = (tts_slot_id or "").strip()

        if req == "sherpa_local":
            return TtsExecutionTarget(
                mode="sherpa_local",
                owner_user_id=user_id,
                host_quota_entitled=False,
                provider_id="sherpa_local",
                slot_id="none",
            )

        if req == "slot":
            if not slot_val or slot_val.lower() == "none":
                self._emit({"kind": "portal.quota.denied", "code": "QUOTA_BYOK_REQUIRED", "scope": "tts", "devid": devid, "user_id": user_id})
                raise PortalQuotaError("QUOTA_BYOK_REQUIRED", "已選擇 slot TTS，但尚未綁定有效的憑證槽位。", http_status=402)
            cred = self.credentials.resolve_slot(user_id=user_id, slot_id=slot_val)
            if cred is None:
                self._emit({"kind": "portal.quota.denied", "code": "QUOTA_BYOK_REQUIRED", "scope": "tts", "devid": devid, "user_id": user_id})
                raise PortalQuotaError("QUOTA_BYOK_REQUIRED", "找不到此 TTS 憑證槽位或跨租戶存取被拒。", http_status=402)
            return _tts_target_from_credential(cred)

        if req == "gemini_ai_studio":
            cred = (
                self.credentials.resolve_slot(user_id=user_id, slot_id=slot_val)
                if (slot_val and slot_val.lower() != "none")
                else self.credentials.resolve_decrypted_credential(user_id=user_id, preferred_provider_id="gemini_ai_studio")
            )
            if cred is None:
                self._emit({"kind": "portal.quota.denied", "code": "QUOTA_BYOK_REQUIRED", "scope": "tts", "devid": devid, "user_id": user_id})
                raise PortalQuotaError("QUOTA_BYOK_REQUIRED", "尚未設定 gemini_ai_studio BYOK 金鑰。", http_status=402)
            return _tts_target_from_credential(cred)

        if req == "vertex_cmsgw":
            cred = (
                self.credentials.resolve_slot(user_id=user_id, slot_id=slot_val)
                if (slot_val and slot_val.lower() != "none")
                else self.credentials.resolve_decrypted_credential(user_id=user_id, preferred_provider_id="cmsgw_relay")
            )
            if cred is None:
                self._emit({"kind": "portal.quota.denied", "code": "QUOTA_BYOK_REQUIRED", "scope": "tts", "devid": devid, "user_id": user_id})
                raise PortalQuotaError("QUOTA_BYOK_REQUIRED", "尚未設定 cmsgw_relay 憑證槽位。", http_status=402)
            return _tts_target_from_credential(cred)

        return TtsExecutionTarget(
            mode="sherpa_local",
            owner_user_id=user_id,
            host_quota_entitled=False,
            provider_id="sherpa_local",
            slot_id="none",
        )

    def resolve_tts_target(
        self,
        devid: str,
        *,
        requested_provider: str | None = None,
        tts_slot_id: str | None = None,
    ) -> TtsExecutionTarget:
        """Resolve TTS execution target for a device or FAIL CLOSED with PortalQuotaError."""
        owner = self.registry.get_owner(devid)
        if owner is None:
            self._emit({"kind": "portal.quota.denied", "code": "QUOTA_DEVICE_UNBOUND", "scope": "tts", "devid": devid})
            raise PortalQuotaError("QUOTA_DEVICE_UNBOUND", UNBOUND_DEVICE_TTS, http_status=403)
        eff_slot = tts_slot_id
        if eff_slot is None:
            ds_row = self.registry.db.fetchone("SELECT tts_slot_id FROM device_settings WHERE devid = ?", (devid,))
            eff_slot = str((ds_row or {}).get("tts_slot_id") or "")
        return self.resolve_tts_target_for_user(
            user_id=owner.user_id,
            requested_provider=requested_provider,
            tts_slot_id=eff_slot,
            devid=devid,
        )
