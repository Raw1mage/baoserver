"""Effective per-box LLM/TTS routing summary builder for PortalRuntime (A53)."""
from __future__ import annotations

from typing import Any

from baoserver.portal.crypto import default_vendor_base_url
from baoserver.portal.db import PortalQuotaError


def _build_llm_route(rt: Any, devid: str, policy: Any) -> dict[str, Any]:
    try:
        llm_target = rt.resolve_llm_execution(devid, policy=policy)
        if llm_target.mode == "none":
            return {
                "source": "zero_ai", "provider_id": "none", "slot_id": "none", "model": "",
                "account_label": "Zero-AI 純本機模式（停用雲端 LLM，保留本機指令）",
                "endpoint_hint": "local", "credential_label": "", "key_masked": "",
            }
        if llm_target.mode == "host_default":
            if (rt.cfg.llm_direct.api or "vertex").lower() == "vertex":
                ep = rt.cfg.cmsgw.base_url or "Vertex AI (cmsgw)"
                acc = f"Host cmsgw（client_id={rt.cfg.cmsgw.client_id}｜GCP project={rt.cfg.gcp.project}｜{rt.cfg.cmsgw.base_url or '未設定 URL'}）"
            else:
                ep = rt.cfg.llm_direct.openai_base_url or "https://api.openai.com/v1"
                acc = f"Host OpenAI（{ep}）"
            return {
                "source": "host_cmsgw", "provider_id": llm_target.provider_id, "slot_id": policy.llm_slot_id,
                "model": policy.llm_model, "account_label": acc, "endpoint_hint": ep,
                "credential_label": "", "key_masked": "",
            }
        ep = llm_target.base_url or default_vendor_base_url(llm_target.provider_id)
        eff_model = (
            policy.llm_model if (policy.llm_model and policy.llm_model_explicit)
            else (llm_target.default_model or policy.llm_model)
        )
        lbl_prefix = f"{llm_target.credential_label} · " if llm_target.credential_label else ""
        return {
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
        return {
            "source": "blocked_byok_required",
            "provider_id": policy.llm_provider,
            "slot_id": policy.llm_slot_id,
            "model": policy.llm_model,
            "account_label": f"已阻斷（{qexc.code}：請於憑證庫建立帳號金鑰）",
            "endpoint_hint": "",
            "credential_label": "",
            "key_masked": "",
        }


def _build_tts_route(rt: Any, devid: str, policy: Any) -> dict[str, Any]:
    try:
        tts_target = rt.quota.resolve_tts_target(
            devid, requested_provider=policy.tts_provider, tts_slot_id=policy.tts_slot_id
        )
        if tts_target.mode in ("sherpa_local", "host_default") and policy.tts_provider == "sherpa_local":
            return {
                "source": "sherpa_local", "provider_id": "sherpa_local", "slot_id": "none",
                "model": "vits-icefall-zh-aishell3", "voice": policy.tts_voice, "speed": policy.tts_speed,
                "account_label": "Host 本地 Sherpa VITS 離線語音（零雲端費用）",
                "endpoint_hint": "local", "credential_label": "", "key_masked": "",
            }
        if tts_target.mode == "host_default":
            raw_tts = (rt.cfg.tts.provider or "sherpa_vits").strip().lower()
            return {
                "source": "sherpa_local" if raw_tts in ("sherpa_vits", "sherpa_local") else "host_cmsgw",
                "provider_id": tts_target.provider_id, "slot_id": policy.tts_slot_id, "model": raw_tts,
                "voice": policy.tts_voice, "speed": policy.tts_speed,
                "account_label": f"Host 本地語音（{raw_tts}）", "endpoint_hint": "local",
                "credential_label": "", "key_masked": "",
            }
        ep = tts_target.base_url or default_vendor_base_url(tts_target.provider_id)
        lbl_prefix = f"{tts_target.credential_label} · " if tts_target.credential_label else ""
        return {
            "source": "byok_gemini_ai_studio" if tts_target.provider_id == "gemini_ai_studio" else "slot",
            "provider_id": tts_target.provider_id,
            "slot_id": getattr(tts_target, "slot_id", policy.tts_slot_id) or policy.tts_slot_id,
            "model": rt.cfg.tts.model, "voice": policy.tts_voice, "speed": policy.tts_speed,
            "account_label": f"Vault · {lbl_prefix}{tts_target.provider_id}（{tts_target.key_masked}｜{ep or '預設端點'}）",
            "endpoint_hint": ep, "credential_label": tts_target.credential_label, "key_masked": tts_target.key_masked,
        }
    except PortalQuotaError as qexc:
        return {
            "source": "blocked_byok_required", "provider_id": policy.tts_provider,
            "slot_id": policy.tts_slot_id, "model": rt.cfg.tts.model,
            "voice": policy.tts_voice, "speed": policy.tts_speed,
            "account_label": f"已阻斷（{qexc.code}：請綁定有效的 TTS 憑證或切換為 sherpa_local）",
            "endpoint_hint": "", "credential_label": "", "key_masked": "",
        }


def build_routing_summary(rt: Any, *, user_id: str, devid: str) -> dict[str, Any]:
    """Build authoritative non-secret LLM & TTS routing/source summary for UI/API."""
    policy = rt.settings.get_settings_for_user(user_id=user_id, devid=devid)
    return {
        "llm": _build_llm_route(rt, devid, policy),
        "tts": _build_tts_route(rt, devid, policy),
    }


__all__ = ["build_routing_summary"]
