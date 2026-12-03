"""Layered TOML + SQLite v5 settings store and AES-256-GCM token vault for ytlite (A2)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from typing import Any
import urllib.parse
import uuid

from baoserver.core.config import ConfigError, SecretPermissionError, YtliteConfig, check_secret_file
from baoserver.portal.crypto import (
    ByokCrypto,
    MasterKeyError,
    _is_blocked_metadata_host,
    mask_api_key,
    redact_secret,
)
from baoserver.portal.db import (
    PortalDatabase,
    PortalValidationError,
    utc_now_iso,
)

YTLITE_SETTINGS_KEY = "default"
YTLITE_TOKEN_SYSTEM_USER = "system"
YTLITE_TOKEN_PROVIDER_ID = "ytlite_token"

VALID_TOKEN_MODES: frozenset[str] = frozenset({"file", "portal_encrypted"})
VALID_ENGINE_MODES: frozenset[str] = frozenset({"standalone", "hybrid", "external_ytlite"})
VALID_MEMBER_ACCESS: frozenset[str] = frozenset({"owner_only", "all_users", "unified_membership"})
VALID_AUDIT_ACTIONS: frozenset[str] = frozenset(
    {
        "config_update",
        "config_reset",
        "token_set",
        "token_revert",
        "probe_run",
        "queue_clear_device",
        "queue_clear_all",
    }
)

OVERRIDABLE_FIELDS: tuple[str, ...] = (
    "enabled",
    "engine_mode",
    "base_url",
    "invidious_api_url",
    "public_base_url",
    "deno_bin",
    "ytdlp_cache_ttl_s",
    "rss_cache_ttl_s",
    "rss_timeout_s",
    "timeout_s",
    "search_limit",
    "queue_ttl_s",
    "skip_live",
    "min_duration_s",
    "max_duration_s",
    "auto_next_enabled",
    "announce_track_title",
    "member_access",
    "probe_rate_limit_rpm",
    "max_queue_devices",
    "max_queue_tokens",
)


def validate_ytlite_url(raw_url: Any, *, field_name: str = "base_url") -> str:
    """Validate LAN/HTTPS origin URL while blocking embedded credentials and cloud metadata SSRF hosts."""
    if not isinstance(raw_url, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field_name} must be a string")
    clean = raw_url.strip().rstrip("/")
    if not clean:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field_name} must not be empty")
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"{field_name} must be a valid http:// or https:// URL",
        )
    if parsed.username or parsed.password:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"{field_name} must not embed credentials",
        )
    if parsed.query or parsed.fragment:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"{field_name} must not contain query string or fragment",
        )
    if _is_blocked_metadata_host(parsed.hostname or ""):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"{field_name} targets a blocked metadata or invalid host",
        )
    return clean


def _validate_bearer_token(raw_token: Any) -> str:
    if not isinstance(raw_token, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "bearer_token must be a string")
    clean = raw_token.strip()
    if len(clean) < 8 or len(clean) > 512 or any(ch in clean for ch in ("\r", "\n")):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "bearer_token must be 8..512 single-line characters",
        )
    return clean


def _require_bool(val: Any, field_name: str) -> bool:
    if not isinstance(val, bool):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field_name} must be a boolean")
    return val


def _require_int_range(val: Any, field_name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field_name} must be an integer")
    if val < lo or val > hi:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"{field_name} must be between {lo} and {hi}",
        )
    return val


def _require_float_range(val: Any, field_name: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field_name} must be a number")
    fval = float(val)
    if fval < lo or fval > hi:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"{field_name} must be between {lo} and {hi}",
        )
    return fval


def scrub_payload(obj: Any, secrets_list: list[str]) -> Any:
    """Recursively redact active token strings inside diagnostic JSON payloads."""
    if not secrets_list:
        return obj
    if isinstance(obj, str):
        out = obj
        for sec in secrets_list:
            if sec:
                out = redact_secret(out, sec)
        return out
    if isinstance(obj, list):
        return [scrub_payload(item, secrets_list) for item in obj]
    if isinstance(obj, dict):
        return {k: scrub_payload(v, secrets_list) for k, v in obj.items()}
    return obj


@dataclass(frozen=True)
class EffectiveYtliteConfig:
    enabled: bool
    base_url: str
    public_base_url: str
    token_file: str
    token_mode: str
    timeout_s: float
    search_limit: int
    queue_ttl_s: int
    skip_live: bool
    min_duration_s: int
    max_duration_s: int
    auto_next_enabled: bool
    announce_track_title: bool
    member_access: str
    probe_rate_limit_rpm: int
    max_queue_devices: int
    max_queue_tokens: int
    engine_mode: str = "standalone"
    invidious_api_url: str = ""
    deno_bin: str = "/usr/local/bin/deno"
    ytdlp_cache_ttl_s: int = 600
    rss_cache_ttl_s: int = 300
    rss_timeout_s: float = 8.0
    overridden_fields: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "engine_mode": self.engine_mode,
            "base_url": self.base_url,
            "invidious_api_url": self.invidious_api_url,
            "public_base_url": self.public_base_url,
            "deno_bin": self.deno_bin,
            "ytdlp_cache_ttl_s": self.ytdlp_cache_ttl_s,
            "rss_cache_ttl_s": self.rss_cache_ttl_s,
            "rss_timeout_s": self.rss_timeout_s,
            "token_file": self.token_file,
            "token_mode": self.token_mode,
            "timeout_s": self.timeout_s,
            "search_limit": self.search_limit,
            "queue_ttl_s": self.queue_ttl_s,
            "skip_live": self.skip_live,
            "min_duration_s": self.min_duration_s,
            "max_duration_s": self.max_duration_s,
            "auto_next_enabled": self.auto_next_enabled,
            "announce_track_title": self.announce_track_title,
            "member_access": self.member_access,
            "probe_rate_limit_rpm": self.probe_rate_limit_rpm,
            "max_queue_devices": self.max_queue_devices,
            "max_queue_tokens": self.max_queue_tokens,
            "overridden_fields": list(self.overridden_fields),
        }


_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "ytdlp_cache_ttl_s": (60, 86400),
    "rss_cache_ttl_s": (30, 86400),
    "search_limit": (1, 20),
    "queue_ttl_s": (300, 86400),
    "min_duration_s": (0, 86400),
    "max_duration_s": (0, 86400),
    "probe_rate_limit_rpm": (1, 60),
    "max_queue_devices": (8, 1024),
    "max_queue_tokens": (64, 16384),
}
_BOOL_FIELDS: frozenset[str] = frozenset({"enabled", "skip_live", "auto_next_enabled", "announce_track_title"})
_URL_FIELDS: frozenset[str] = frozenset({"base_url", "public_base_url", "invidious_api_url"})


def _validate_deno_bin(raw_path: Any) -> str:
    if not isinstance(raw_path, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "deno_bin must be a string")
    clean = raw_path.strip()
    if len(clean) > 256 or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "deno_bin contains invalid control characters or exceeds length limit")
    if clean and not clean.startswith("/"):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "deno_bin must be an absolute path when set")
    return clean


def validate_ytlite_config(
    payload: dict[str, Any],
    *,
    baseline: YtliteConfig,
    existing_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate partial/full config override payload and return normalized overrides dict."""
    if not isinstance(payload, dict):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "config payload must be an object")

    merged = dict(existing_overrides or {})
    allowed_keys = set(OVERRIDABLE_FIELDS) | {"bearer_token", "token_mode", "revert_token_to_file", "reset_to_toml"}
    unknown = sorted(set(payload.keys()) - allowed_keys)
    if unknown:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported ytlite config field(s): {', '.join(unknown)}")

    if "engine_mode" in payload and payload["engine_mode"] is not None:
        raw_mode = payload["engine_mode"]
        if not isinstance(raw_mode, str):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "engine_mode must be a string")
        clean_mode = raw_mode.strip().lower()
        if clean_mode not in VALID_ENGINE_MODES:
            raise PortalValidationError(
                "PORTAL_INVALID_INPUT",
                "engine_mode must be 'standalone', 'hybrid', or 'external_ytlite'",
            )
        merged["engine_mode"] = clean_mode
    elif "engine_mode" in payload and payload["engine_mode"] is None:
        merged.pop("engine_mode", None)

    eff_mode = str(merged.get("engine_mode", getattr(baseline, "engine_mode", "standalone")) or "standalone").strip().lower()

    for key in OVERRIDABLE_FIELDS:
        if key == "engine_mode" or key not in payload:
            continue
        val = payload[key]
        if val is None:
            merged.pop(key, None)
            continue
        if key in _BOOL_FIELDS:
            merged[key] = _require_bool(val, key)
        elif key in _URL_FIELDS:
            if key == "invidious_api_url" and isinstance(val, str) and not val.strip():
                merged[key] = ""
            elif key == "base_url" and isinstance(val, str) and not val.strip() and eff_mode != "external_ytlite":
                merged[key] = ""
            else:
                merged[key] = validate_ytlite_url(val, field_name=key)
        elif key == "deno_bin":
            merged[key] = _validate_deno_bin(val)
        elif key == "timeout_s":
            merged[key] = _require_float_range(val, key, 2.0, 30.0)
        elif key == "rss_timeout_s":
            merged[key] = _require_float_range(val, key, 1.0, 30.0)
        elif key in _INT_BOUNDS:
            lo, hi = _INT_BOUNDS[key]
            merged[key] = _require_int_range(val, key, lo, hi)
        elif key == "member_access":
            if not isinstance(val, str):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "member_access must be a string")
            clean_ma = val.strip().lower()
            if clean_ma not in VALID_MEMBER_ACCESS:
                raise PortalValidationError(
                    "PORTAL_INVALID_INPUT",
                    "member_access must be 'owner_only', 'all_users', or 'unified_membership'",
                )
            merged[key] = clean_ma

    if eff_mode == "external_ytlite":
        eff_base = str(merged.get("base_url", baseline.base_url) or "").strip()
        if not eff_base:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "base_url is required when engine_mode is external_ytlite")

    eff_min = int(merged.get("min_duration_s", baseline.min_duration_s))
    eff_max = int(merged.get("max_duration_s", baseline.max_duration_s))
    if eff_max > 0 and eff_min > eff_max:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "min_duration_s must be <= max_duration_s when max_duration_s > 0")
    return merged


def _build_effective(
    baseline: YtliteConfig,
    overrides: dict[str, Any],
    token_mode: str,
) -> EffectiveYtliteConfig:
    overridden = tuple(k for k in OVERRIDABLE_FIELDS if k in overrides)
    raw_mode = str(overrides.get("engine_mode", getattr(baseline, "engine_mode", "standalone")) or "standalone").strip().lower()
    return EffectiveYtliteConfig(
        enabled=bool(overrides.get("enabled", baseline.enabled)),
        engine_mode=raw_mode if raw_mode in VALID_ENGINE_MODES else "standalone",
        base_url=str(overrides.get("base_url", baseline.base_url)).strip().rstrip("/"),
        invidious_api_url=str(overrides.get("invidious_api_url", getattr(baseline, "invidious_api_url", ""))).strip().rstrip("/"),
        public_base_url=str(overrides.get("public_base_url", baseline.public_base_url)).strip().rstrip("/"),
        deno_bin=str(overrides.get("deno_bin", getattr(baseline, "deno_bin", "/usr/local/bin/deno"))).strip(),
        ytdlp_cache_ttl_s=int(overrides.get("ytdlp_cache_ttl_s", getattr(baseline, "ytdlp_cache_ttl_s", 600))),
        rss_cache_ttl_s=int(overrides.get("rss_cache_ttl_s", getattr(baseline, "rss_cache_ttl_s", 300))),
        rss_timeout_s=float(overrides.get("rss_timeout_s", getattr(baseline, "rss_timeout_s", 8.0))),
        token_file=str(baseline.token_file or "").strip(),
        token_mode=token_mode if token_mode in VALID_TOKEN_MODES else "file",
        timeout_s=float(overrides.get("timeout_s", baseline.timeout_s)),
        search_limit=int(overrides.get("search_limit", baseline.search_limit)),
        queue_ttl_s=int(overrides.get("queue_ttl_s", baseline.queue_ttl_s)),
        skip_live=bool(overrides.get("skip_live", baseline.skip_live)),
        min_duration_s=int(overrides.get("min_duration_s", baseline.min_duration_s)),
        max_duration_s=int(overrides.get("max_duration_s", baseline.max_duration_s)),
        auto_next_enabled=bool(overrides.get("auto_next_enabled", baseline.auto_next_enabled)),
        announce_track_title=bool(overrides.get("announce_track_title", baseline.announce_track_title)),
        member_access=str(overrides.get("member_access", baseline.member_access)),
        probe_rate_limit_rpm=int(overrides.get("probe_rate_limit_rpm", baseline.probe_rate_limit_rpm)),
        max_queue_devices=int(overrides.get("max_queue_devices", baseline.max_queue_devices)),
        max_queue_tokens=int(overrides.get("max_queue_tokens", baseline.max_queue_tokens)),
        overridden_fields=overridden,
    )


class YtliteSettingsStore:
    """SQLite-backed admin store layering Portal overrides atop TOML baseline."""

    def __init__(
        self,
        db: PortalDatabase,
        baseline: YtliteConfig,
        *,
        master_key_file: str = "",
        master_key_bytes: bytes | None = None,
    ) -> None:
        self.db = db
        self.baseline = baseline
        self.master_key_file = (master_key_file or "").strip()
        self._master_key_bytes = master_key_bytes

    def _crypto(self) -> ByokCrypto:
        if self._master_key_bytes is not None:
            return ByokCrypto(self._master_key_bytes)
        if not self.master_key_file:
            raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", "portal.master_key_file is not configured")
        return ByokCrypto.from_key_file(self.master_key_file)

    def _load_row(self) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT settings_key, overrides_json, token_mode, token_masked,
                   nonce_b64, ciphertext_b64, updated_by_user_id, updated_at
            FROM ytlite_settings
            WHERE settings_key = ?
            """,
            (YTLITE_SETTINGS_KEY,),
        )
        return dict(row) if row is not None else None

    @staticmethod
    def _parse_overrides(row: dict[str, Any] | None) -> dict[str, Any]:
        if not row:
            return {}
        try:
            raw = json.loads(str(row.get("overrides_json") or "{}"))
            return dict(raw) if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def baseline_dict(self) -> dict[str, Any]:
        return _build_effective(self.baseline, {}, "file").to_dict()

    def resolve(self) -> EffectiveYtliteConfig:
        row = self._load_row()
        overrides = self._parse_overrides(row)
        token_mode = str((row or {}).get("token_mode") or "file")
        return _build_effective(self.baseline, overrides, token_mode)

    @staticmethod
    def _file_info(
        *,
        configured: bool,
        exists: bool,
        mode_ok: bool,
        error: str = "",
        masked: str = "",
        raw: str = "",
    ) -> dict[str, Any]:
        return {
            "file_configured": configured,
            "file_exists": exists,
            "file_mode_ok": mode_ok,
            "file_error": error,
            "file_token_masked": masked,
            "file_token_raw": raw,
        }

    def _inspect_file_token(self) -> dict[str, Any]:
        path = (self.baseline.token_file or "").strip()
        if not path:
            return self._file_info(configured=False, exists=False, mode_ok=False, error="missing_token_file")
        exists = os.path.isfile(path)
        if not exists:
            return self._file_info(configured=True, exists=False, mode_ok=False, error="token_file_not_found")
        try:
            resolved = check_secret_file(path, required=True)
            with open(resolved, "r", encoding="utf-8") as f:
                raw = f.read().strip()
            if not raw or "\n" in raw or "\r" in raw:
                return self._file_info(configured=True, exists=True, mode_ok=False, error="invalid_token_file_format")
            return self._file_info(configured=True, exists=True, mode_ok=True, masked=mask_api_key(raw), raw=raw)
        except (SecretPermissionError, ConfigError, OSError) as exc:
            return self._file_info(configured=True, exists=exists, mode_ok=False, error=str(exc))

    def get_token_status(self) -> dict[str, Any]:
        row = self._load_row()
        token_mode = str((row or {}).get("token_mode") or "file")
        file_info = self._inspect_file_token()
        stored_masked = str((row or {}).get("token_masked") or "")
        return {
            "token_mode": token_mode if token_mode in VALID_TOKEN_MODES else "file",
            "token_masked": stored_masked if token_mode == "portal_encrypted" else file_info["file_token_masked"],
            "has_encrypted_override": bool(row and row.get("ciphertext_b64")),
            "token_file": self.baseline.token_file,
            "file_configured": file_info["file_configured"],
            "file_exists": file_info["file_exists"],
            "file_mode_ok": file_info["file_mode_ok"],
            "file_error": file_info["file_error"],
            "updated_at": str((row or {}).get("updated_at") or ""),
        }

    def resolve_active_token(self) -> str:
        """Decrypt portal override token or read token_file depending on active token_mode."""
        row = self._load_row()
        token_mode = str((row or {}).get("token_mode") or "file")
        if token_mode == "portal_encrypted":
            nonce_b64 = str((row or {}).get("nonce_b64") or "")
            ct_b64 = str((row or {}).get("ciphertext_b64") or "")
            if not nonce_b64 or not ct_b64:
                raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", "encrypted ytlite token payload missing")
            crypto = self._crypto()
            return crypto.decrypt_secret(
                user_id=YTLITE_TOKEN_SYSTEM_USER,
                provider_id=YTLITE_TOKEN_PROVIDER_ID,
                nonce_b64=nonce_b64,
                ciphertext_b64=ct_b64,
            ).strip()
        file_info = self._inspect_file_token()
        if not file_info["file_mode_ok"] or not file_info["file_token_raw"]:
            raise ConfigError(f"ytlite token_file unavailable: {file_info['file_error']}")
        return str(file_info["file_token_raw"])

    def collect_active_secrets(self) -> list[str]:
        """Gather any currently readable secret strings for output/log redaction."""
        secrets_out: list[str] = []
        file_info = self._inspect_file_token()
        if file_info["file_token_raw"]:
            secrets_out.append(str(file_info["file_token_raw"]))
        row = self._load_row()
        if row and row.get("token_mode") == "portal_encrypted" and row.get("ciphertext_b64"):
            try:
                tok = self.resolve_active_token()
                if tok:
                    secrets_out.append(tok)
            except Exception:
                pass
        return [s for s in secrets_out if s]

    def update(self, *, actor_user_id: str, payload: dict[str, Any]) -> EffectiveYtliteConfig:
        if not isinstance(payload, dict):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "request body must be a JSON object")
        if payload.get("reset_to_toml") is True:
            return self.reset(actor_user_id=actor_user_id)

        row = self._load_row()
        cur_overrides = self._parse_overrides(row)
        new_overrides = validate_ytlite_config(payload, baseline=self.baseline, existing_overrides=cur_overrides)

        token_mode = str((row or {}).get("token_mode") or "file")
        token_masked = str((row or {}).get("token_masked") or "")
        nonce_b64 = str((row or {}).get("nonce_b64") or "")
        ciphertext_b64 = str((row or {}).get("ciphertext_b64") or "")
        token_action = ""

        req_revert = bool(payload.get("revert_token_to_file"))
        req_token_mode = payload.get("token_mode")
        req_bearer = payload.get("bearer_token")

        if req_token_mode is not None:
            if not isinstance(req_token_mode, str) or req_token_mode.strip() not in VALID_TOKEN_MODES:
                raise PortalValidationError(
                    "PORTAL_INVALID_INPUT",
                    "token_mode must be 'file' or 'portal_encrypted'",
                )
            req_token_mode = req_token_mode.strip()

        if req_revert or (req_token_mode == "file" and req_bearer in (None, "")):
            if token_mode == "portal_encrypted" or ciphertext_b64:
                token_action = "token_revert"
            token_mode = "file"
            token_masked = ""
            nonce_b64 = ""
            ciphertext_b64 = ""
        elif req_bearer not in (None, "") or req_token_mode == "portal_encrypted":
            if req_bearer not in (None, ""):
                clean_tok = _validate_bearer_token(req_bearer)
                crypto = self._crypto()
                nonce_b64, ciphertext_b64 = crypto.encrypt_secret(
                    user_id=YTLITE_TOKEN_SYSTEM_USER,
                    provider_id=YTLITE_TOKEN_PROVIDER_ID,
                    plaintext=clean_tok,
                )
                token_mode = "portal_encrypted"
                token_masked = mask_api_key(clean_tok)
                token_action = "token_set"
            else:
                if not ciphertext_b64 or not nonce_b64:
                    raise PortalValidationError(
                        "PORTAL_INVALID_INPUT",
                        "bearer_token is required when switching to portal_encrypted mode",
                    )
                self._crypto()
                token_mode = "portal_encrypted"

        eff_preview = _build_effective(self.baseline, new_overrides, token_mode)
        if eff_preview.enabled and eff_preview.engine_mode != "standalone" and token_mode == "file" and (self.baseline.token_file or "").strip():
            file_info = self._inspect_file_token()
            if file_info["file_exists"] and not file_info["file_mode_ok"]:
                raise PortalValidationError(
                    "PORTAL_INVALID_INPUT",
                    f"cannot enable file token mode with invalid token_file: {file_info['file_error']}",
                )

        changed_keys = sorted(
            k for k in OVERRIDABLE_FIELDS if new_overrides.get(k) != cur_overrides.get(k) or (k in new_overrides) != (k in cur_overrides)
        )
        now = utc_now_iso()
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO ytlite_settings (
                    settings_key, overrides_json, token_mode, token_masked,
                    nonce_b64, ciphertext_b64, updated_by_user_id, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(settings_key) DO UPDATE SET
                    overrides_json = excluded.overrides_json,
                    token_mode = excluded.token_mode,
                    token_masked = excluded.token_masked,
                    nonce_b64 = excluded.nonce_b64,
                    ciphertext_b64 = excluded.ciphertext_b64,
                    updated_by_user_id = excluded.updated_by_user_id,
                    updated_at = excluded.updated_at
                """,
                (
                    YTLITE_SETTINGS_KEY,
                    json.dumps(new_overrides, ensure_ascii=False, sort_keys=True),
                    token_mode,
                    token_masked,
                    nonce_b64,
                    ciphertext_b64,
                    actor_user_id,
                    now,
                ),
            )
            if changed_keys or not token_action:
                self._insert_audit(
                    actor_user_id=actor_user_id,
                    action="config_update",
                    summary={
                        "changed_keys": changed_keys,
                        "enabled": eff_preview.enabled,
                        "engine_mode": eff_preview.engine_mode,
                        "member_access": eff_preview.member_access,
                        "token_mode": token_mode,
                    },
                    created_at=now,
                )
            if token_action:
                self._insert_audit(
                    actor_user_id=actor_user_id,
                    action=token_action,
                    summary={
                        "token_mode": token_mode,
                        "token_masked": token_masked,
                    },
                    created_at=now,
                )
        return eff_preview

    def reset(self, *, actor_user_id: str) -> EffectiveYtliteConfig:
        now = utc_now_iso()
        with self.db.transaction():
            self.db.execute("DELETE FROM ytlite_settings WHERE settings_key = ?", (YTLITE_SETTINGS_KEY,))
            self._insert_audit(
                actor_user_id=actor_user_id,
                action="config_reset",
                summary={"reverted_to_toml": True},
                created_at=now,
            )
        return self.resolve()

    def _insert_audit(
        self,
        *,
        actor_user_id: str,
        action: str,
        summary: dict[str, Any],
        created_at: str,
    ) -> str:
        audit_id = str(uuid.uuid4())
        self.db.execute(
            """
            INSERT INTO ytlite_audit_log (audit_id, actor_user_id, action, summary_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                actor_user_id,
                action,
                json.dumps(summary, ensure_ascii=False, sort_keys=True),
                created_at,
            ),
        )
        return audit_id

    def record_audit(
        self,
        *,
        actor_user_id: str,
        action: str,
        summary: dict[str, Any],
        secrets_to_redact: list[str] | None = None,
    ) -> dict[str, Any]:
        if action not in VALID_AUDIT_ACTIONS:
            raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported audit action: {action}")
        sec_list = list(secrets_to_redact or []) + self.collect_active_secrets()
        clean_summary = scrub_payload(summary, sec_list)
        now = utc_now_iso()
        with self.db.transaction():
            audit_id = self._insert_audit(
                actor_user_id=actor_user_id,
                action=action,
                summary=clean_summary if isinstance(clean_summary, dict) else {"detail": str(clean_summary)},
                created_at=now,
            )
        return {
            "audit_id": audit_id,
            "actor_user_id": actor_user_id,
            "action": action,
            "summary": clean_summary,
            "created_at": now,
        }

    def list_audit(self, *, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        rows = self.db.fetchall(
            """
            SELECT l.audit_id, l.actor_user_id, COALESCE(u.username, '') AS actor_username,
                   l.action, l.summary_json, l.created_at
            FROM ytlite_audit_log l
            LEFT JOIN users u ON u.user_id = l.actor_user_id
            ORDER BY l.created_at DESC, l.rowid DESC
            LIMIT ?
            """,
            (safe_limit,),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                summary = json.loads(str(r["summary_json"] or "{}"))
            except Exception:
                summary = {}
            out.append(
                {
                    "audit_id": str(r["audit_id"]),
                    "actor_user_id": str(r["actor_user_id"]),
                    "actor_username": str(r["actor_username"] or ""),
                    "action": str(r["action"]),
                    "summary": summary,
                    "created_at": str(r["created_at"]),
                }
            )
        return out


__all__ = [
    "EffectiveYtliteConfig",
    "YtliteSettingsStore",
    "scrub_payload",
    "validate_ytlite_config",
    "validate_ytlite_url",
]
