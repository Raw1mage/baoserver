"""AES-256-GCM BYOK secret encryption and tenant-scoped CredentialStore (A3)."""
from __future__ import annotations

import base64
import json
import os
import secrets
from typing import Any, Callable
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.portal.db import (
    PortalDatabase,
    PortalError,
    PortalNotFoundError,
    PortalValidationError,
    utc_now_iso,
)
from baoserver.portal.vault_types import (
    ALLOWED_ACCOUNT_MODES,
    ALLOWED_BYOK_PROVIDERS,
    ALLOWED_PROVIDER_KINDS,
    DecryptedCredential,
    DecryptedSlot,
    MaskedCredential,
    MaskedSlot,
    _is_blocked_metadata_host,
    _validate_api_key,
    _validate_base_url,
    _validate_default_model,
    _validate_label,
    build_validated_slot_parts,
    default_vendor_base_url,
    mask_api_key,
    redact_secret,
    validate_provider_kind,
)

MASTER_KEY_BYTES = 32


class MasterKeyError(PortalError):
    """Raised when portal-master.key is missing, malformed, or unsafe permissions."""

    def __init__(self, code: str = "SECRET_MASTER_KEY_UNSAFE", message: str = "master key unsafe") -> None:
        super().__init__(code, message, http_status=500)


def check_master_key_file(path: str) -> str:
    """Validate portal master key path exists and has no world-accessible bits (0600/0640 allowed)."""
    clean = (path or "").strip()
    if not clean:
        raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", "portal.master_key_file is not configured")
    try:
        return check_secret_file(clean, required=True)
    except SecretPermissionError as exc:
        raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", str(exc)) from exc
    except ConfigError as exc:
        raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", str(exc)) from exc


def load_master_key_bytes(path: str) -> bytes:
    """Load 32-byte AES-256 master key after enforcing file permission checks."""
    verified = check_master_key_file(path)
    try:
        with open(verified, "rb") as f:
            raw = f.read()
    except OSError as exc:
        raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", f"failed reading master key: {exc}") from exc
    if len(raw) == MASTER_KEY_BYTES:
        return raw
    text = raw.decode("utf-8", errors="ignore").strip()
    if len(text) == MASTER_KEY_BYTES * 2:
        try:
            decoded = bytes.fromhex(text)
            if len(decoded) == MASTER_KEY_BYTES:
                return decoded
        except ValueError:
            pass
    if text:
        try:
            decoded_b64 = base64.b64decode(text.encode("ascii"), validate=True)
            if len(decoded_b64) == MASTER_KEY_BYTES:
                return decoded_b64
        except Exception:
            pass
    raise MasterKeyError(
        "SECRET_MASTER_KEY_UNSAFE",
        f"portal master key must be exactly {MASTER_KEY_BYTES} bytes (got {len(raw)} bytes)",
    )


def init_master_key_file(path: str) -> str:
    """Generate a 32-byte CSPRNG portal master key with strict 0600 permissions."""
    clean = os.path.abspath(os.path.expanduser((path or "").strip()))
    if not clean:
        raise ValueError("output path must not be empty")
    parent = os.path.dirname(clean)
    if parent:
        os.makedirs(parent, mode=0o750, exist_ok=True)
    raw = secrets.token_bytes(MASTER_KEY_BYTES)
    fd = os.open(clean, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, raw)
    finally:
        os.close(fd)
    os.chmod(clean, 0o600)
    return clean


class ByokCrypto:
    """Authenticated AES-256-GCM cipher binding BYOK secrets to AAD = user_id:provider_id."""

    def __init__(self, master_key: bytes) -> None:
        if not isinstance(master_key, (bytes, bytearray)) or len(master_key) != MASTER_KEY_BYTES:
            raise MasterKeyError(
                "SECRET_MASTER_KEY_UNSAFE",
                f"AES-256-GCM requires a {MASTER_KEY_BYTES}-byte master key",
            )
        self._master_key = bytes(master_key)
        self._aesgcm = AESGCM(self._master_key)

    @classmethod
    def from_key_file(cls, path: str) -> "ByokCrypto":
        return cls(load_master_key_bytes(path))

    @staticmethod
    def aad(user_id: str, provider_id: str) -> bytes:
        clean_uid = (user_id or "").strip()
        clean_pid = (provider_id or "").strip()
        if not clean_uid or not clean_pid:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "user_id and provider_id required for AEAD AAD")
        return f"{clean_uid}:{clean_pid}".encode("utf-8")

    def encrypt_secret(self, *, user_id: str, provider_id: str, plaintext: str) -> tuple[str, str]:
        nonce = secrets.token_bytes(12)
        aad_bytes = self.aad(user_id, provider_id)
        ct = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), aad_bytes)
        return (
            base64.b64encode(nonce).decode("ascii"),
            base64.b64encode(ct).decode("ascii"),
        )

    def decrypt_secret(
        self,
        *,
        user_id: str,
        provider_id: str,
        nonce_b64: str,
        ciphertext_b64: str,
    ) -> str:
        nonce = base64.b64decode(nonce_b64.encode("ascii"), validate=True)
        if len(nonce) != 12:
            raise ValueError("invalid AES-GCM nonce length")
        ct = base64.b64decode(ciphertext_b64.encode("ascii"), validate=True)
        aad_bytes = self.aad(user_id, provider_id)
        plain_bytes = self._aesgcm.decrypt(nonce, ct, aad_bytes)
        return plain_bytes.decode("utf-8")


class CredentialStore:
    """Tenant-isolated encrypted multi-slot credential vault (SQLite v7 user_credentials)."""

    def __init__(
        self,
        db: PortalDatabase,
        crypto: ByokCrypto | None = None,
        *,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.crypto = crypto
        self._log_fn = log_fn

    def _require_crypto(self) -> ByokCrypto:
        if self.crypto is None:
            raise MasterKeyError(
                "SECRET_MASTER_KEY_UNSAFE",
                "portal master key is not configured; BYOK credentials unavailable",
            )
        return self.crypto

    @staticmethod
    def _validate_provider_id(provider_id: str) -> str:
        return validate_provider_kind(provider_id)

    @staticmethod
    def _aad_scope(provider_kind: str, slot_id: str) -> str:
        return f"{provider_kind}:{slot_id}"

    def _decrypt_row_payload(self, *, user_id: str, row: dict[str, Any]) -> dict[str, Any]:
        crypto = self._require_crypto()
        slot_id = str(row["slot_id"])
        pkind = str(row["provider_kind"])
        nonce_b64 = str(row["nonce_b64"])
        ciphertext_b64 = str(row["ciphertext_b64"])
        plain = ""
        last_exc: Exception | None = None
        for scope in (self._aad_scope(pkind, slot_id), pkind):
            try:
                plain = crypto.decrypt_secret(
                    user_id=user_id,
                    provider_id=scope,
                    nonce_b64=nonce_b64,
                    ciphertext_b64=ciphertext_b64,
                )
                last_exc = None
                break
            except (InvalidTag, ValueError) as exc:
                last_exc = exc
        if last_exc is not None:
            raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", f"vault decryption failed: {type(last_exc).__name__}") from last_exc

        stripped = plain.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict) and (
                    "_v7" in parsed
                    or "ed25519_private_key_pem" in parsed
                    or "sa_json" in parsed
                    or "refresh_token" in parsed
                    or "api_key" in parsed
                    or "bearer_token" in parsed
                ):
                    return parsed
            except Exception:
                pass
        return {"api_key": plain}

    def create_slot(
        self,
        *,
        user_id: str,
        provider_kind: str,
        label: str,
        base_url: str = "",
        default_model: str = "",
        account_mode: str | None = None,
        api_key: str = "",
        client_id: str = "",
        auth_mode: str = "ed25519",
        ed25519_private_key_pem: str = "",
        bearer_token: str = "",
        pinned_account_id: str = "",
        gcp_project: str = "",
        gcp_location: str = "",
        sa_json: str = "",
    ) -> MaskedCredential:
        crypto = self._require_crypto()
        clean_label = _validate_label(label)
        if not clean_label:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "label is required for credential slot")
        built = build_validated_slot_parts(
            provider_kind=provider_kind,
            label=clean_label,
            base_url=base_url,
            default_model=default_model,
            account_mode=account_mode,
            api_key=api_key,
            client_id=client_id,
            auth_mode=auth_mode,
            ed25519_private_key_pem=ed25519_private_key_pem,
            bearer_token=bearer_token,
            pinned_account_id=pinned_account_id,
            gcp_project=gcp_project,
            gcp_location=gcp_location,
            sa_json=sa_json,
        )
        slot_id = str(uuid.uuid4())
        nonce_b64, ct_b64 = crypto.encrypt_secret(
            user_id=user_id,
            provider_id=self._aad_scope(built["provider_kind"], slot_id),
            plaintext=json.dumps(built["secret_payload"], ensure_ascii=False),
        )
        now_s = utc_now_iso()
        with self.db.transaction():
            dup = self.db.fetchone(
                "SELECT slot_id FROM user_credentials WHERE user_id = ? AND label = ?",
                (user_id, built["label"]),
            )
            if dup is not None:
                raise PortalValidationError(
                    "PORTAL_INVALID_INPUT",
                    f"duplicate credential slot label {built['label']!r}",
                )
            self.db.execute(
                """
                INSERT INTO user_credentials (
                    slot_id, user_id, provider_kind, label, account_mode,
                    base_url, default_model, key_masked, nonce_b64, ciphertext_b64,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slot_id,
                    user_id,
                    built["provider_kind"],
                    built["label"],
                    built["account_mode"],
                    built["base_url"],
                    built["default_model"],
                    built["key_masked"],
                    nonce_b64,
                    ct_b64,
                    now_s,
                    now_s,
                ),
            )
            row = self.db.fetchone("SELECT * FROM user_credentials WHERE slot_id = ?", (slot_id,))
        assert row is not None
        if self._log_fn is not None:
            try:
                self._log_fn(
                    {
                        "kind": "portal.byok.saved",
                        "user_id": user_id,
                        "slot_id": slot_id,
                        "provider_id": built["provider_kind"],
                        "key_masked": built["key_masked"],
                    }
                )
            except Exception:
                pass
        return self._masked_from_row(row, meta=built["secret_payload"])

    def update_slot(
        self,
        *,
        user_id: str,
        slot_id: str,
        label: str | None = None,
        base_url: str | None = None,
        default_model: str | None = None,
        account_mode: str | None = None,
        api_key: str | None = None,
        client_id: str | None = None,
        auth_mode: str | None = None,
        ed25519_private_key_pem: str | None = None,
        bearer_token: str | None = None,
        pinned_account_id: str | None = None,
        gcp_project: str | None = None,
        gcp_location: str | None = None,
        sa_json: str | None = None,
    ) -> MaskedCredential:
        crypto = self._require_crypto()
        clean_sid = (slot_id or "").strip()
        if not clean_sid:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "slot_id is required")
        with self.db.transaction():
            row = self.db.fetchone(
                "SELECT * FROM user_credentials WHERE slot_id = ? AND user_id = ?",
                (clean_sid, user_id),
            )
            if row is None:
                raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
            prev = self._decrypt_row_payload(user_id=user_id, row=row)
            eff_label = _validate_label(row["label"] if label is None else label)
            if not eff_label:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "label cannot be empty")
            dup = self.db.fetchone(
                "SELECT slot_id FROM user_credentials WHERE user_id = ? AND label = ? AND slot_id != ?",
                (user_id, eff_label, clean_sid),
            )
            if dup is not None:
                raise PortalValidationError("PORTAL_INVALID_INPUT", f"duplicate credential slot label {eff_label!r}")

            built = build_validated_slot_parts(
                provider_kind=row["provider_kind"],
                label=eff_label,
                base_url=row["base_url"] if base_url is None else base_url,
                default_model=row["default_model"] if default_model is None else default_model,
                account_mode=row["account_mode"] if account_mode is None else account_mode,
                api_key=str(prev.get("api_key") or "") if not (api_key or "").strip() else api_key,
                client_id=str(prev.get("client_id") or "") if client_id is None else client_id,
                auth_mode=str(prev.get("auth_mode") or "ed25519") if auth_mode is None else auth_mode,
                ed25519_private_key_pem=(
                    str(prev.get("ed25519_private_key_pem") or "")
                    if not (ed25519_private_key_pem or "").strip()
                    else ed25519_private_key_pem
                ),
                bearer_token=(
                    str(prev.get("bearer_token") or "")
                    if not (bearer_token or "").strip()
                    else bearer_token
                ),
                pinned_account_id=(
                    str(prev.get("pinned_account_id") or "")
                    if pinned_account_id is None
                    else pinned_account_id
                ),
                gcp_project=str(prev.get("gcp_project") or "") if gcp_project is None else gcp_project,
                gcp_location=str(prev.get("gcp_location") or "") if gcp_location is None else gcp_location,
                sa_json=str(prev.get("sa_json") or "") if not (sa_json or "").strip() else sa_json,
                refresh_token=str(prev.get("refresh_token") or ""),
                access_token=str(prev.get("access_token") or ""),
                access_token_expires_at=int(prev.get("access_token_expires_at") or 0),
                token_uri=str(prev.get("token_uri") or "https://oauth2.googleapis.com/token"),
                scopes=list(prev.get("scopes") or ()),
                google_email=str(prev.get("google_email") or ""),
                google_sub=str(prev.get("google_sub") or ""),
            )
            nonce_b64, ct_b64 = crypto.encrypt_secret(
                user_id=user_id,
                provider_id=self._aad_scope(built["provider_kind"], clean_sid),
                plaintext=json.dumps(built["secret_payload"], ensure_ascii=False),
            )
            now_s = utc_now_iso()
            self.db.execute(
                """
                UPDATE user_credentials
                SET label = ?, account_mode = ?, base_url = ?, default_model = ?,
                    key_masked = ?, nonce_b64 = ?, ciphertext_b64 = ?, updated_at = ?
                WHERE slot_id = ? AND user_id = ?
                """,
                (
                    built["label"],
                    built["account_mode"],
                    built["base_url"],
                    built["default_model"],
                    built["key_masked"],
                    nonce_b64,
                    ct_b64,
                    now_s,
                    clean_sid,
                    user_id,
                ),
            )
            updated = self.db.fetchone("SELECT * FROM user_credentials WHERE slot_id = ?", (clean_sid,))
        assert updated is not None
        if self._log_fn is not None:
            try:
                self._log_fn({"kind": "portal.byok.updated", "user_id": user_id, "slot_id": clean_sid, "provider_id": built["provider_kind"], "key_masked": built["key_masked"]})
            except Exception:
                pass
        return self._masked_from_row(updated, meta=built["secret_payload"])

    def create_oauth_slot(
        self, *, user_id: str, gcp_project: str, gcp_location: str = "us-central1", label: str = "",
        default_model: str = "", refresh_token: str = "", access_token: str = "", access_token_expires_at: int = 0,
        token_uri: str = "https://oauth2.googleapis.com/token", scopes: list[str] | tuple[str, ...] = (),
        google_email: str = "", google_sub: str = "", slot_id: str = "",
    ) -> MaskedCredential:
        """Create or relink an encrypted vertex_oauth slot inside CredentialStore."""
        crypto = self._require_crypto()
        clean_sid, now_s = (slot_id or "").strip(), utc_now_iso()
        with self.db.transaction():
            if clean_sid:
                row = self.db.fetchone("SELECT * FROM user_credentials WHERE slot_id = ? AND user_id = ?", (clean_sid, user_id))
                if row is None:
                    raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
                if row["provider_kind"] != "vertex_oauth":
                    raise PortalValidationError("PORTAL_INVALID_PROVIDER", "slot is not vertex_oauth")
                prev = self._decrypt_row_payload(user_id=user_id, row=row)
                eff_label = _validate_label(label) or str(row["label"])
                eff_model = _validate_default_model(default_model) or str(row.get("default_model") or "")
                built = build_validated_slot_parts(
                    provider_kind="vertex_oauth", label=eff_label, default_model=eff_model,
                    gcp_project=gcp_project or str(prev.get("gcp_project") or ""),
                    gcp_location=gcp_location or str(prev.get("gcp_location") or "us-central1"),
                    refresh_token=str(refresh_token or "").strip() or str(prev.get("refresh_token") or "").strip(),
                    access_token=access_token, access_token_expires_at=access_token_expires_at,
                    token_uri=token_uri or str(prev.get("token_uri") or "https://oauth2.googleapis.com/token"),
                    scopes=scopes or list(prev.get("scopes") or ()),
                    google_email=google_email or str(prev.get("google_email") or ""),
                    google_sub=google_sub or str(prev.get("google_sub") or ""),
                )
                nonce_b64, ct_b64 = crypto.encrypt_secret(user_id=user_id, provider_id=self._aad_scope("vertex_oauth", clean_sid), plaintext=json.dumps(built["secret_payload"], ensure_ascii=False))
                self.db.execute("UPDATE user_credentials SET label=?, default_model=?, key_masked=?, nonce_b64=?, ciphertext_b64=?, updated_at=? WHERE slot_id=? AND user_id=?", (built["label"], built["default_model"], built["key_masked"], nonce_b64, ct_b64, now_s, clean_sid, user_id))
                saved = self.db.fetchone("SELECT * FROM user_credentials WHERE slot_id = ?", (clean_sid,))
                assert saved is not None
                return self._masked_from_row(saved, meta=built["secret_payload"])

            base_lbl = _validate_label(label) or f"Vertex AI ({google_email or gcp_project or 'pending'})"
            eff_label, idx = base_lbl, 2
            while self.db.fetchone("SELECT slot_id FROM user_credentials WHERE user_id = ? AND label = ?", (user_id, eff_label)) is not None:
                eff_label = _validate_label(f"{base_lbl[:56]} #{idx}")
                idx += 1
            built = build_validated_slot_parts(
                provider_kind="vertex_oauth", label=eff_label, default_model=default_model,
                gcp_project=gcp_project, gcp_location=gcp_location, refresh_token=refresh_token,
                access_token=access_token, access_token_expires_at=access_token_expires_at,
                token_uri=token_uri, scopes=scopes, google_email=google_email, google_sub=google_sub,
            )
            new_sid = str(uuid.uuid4())
            nonce_b64, ct_b64 = crypto.encrypt_secret(user_id=user_id, provider_id=self._aad_scope("vertex_oauth", new_sid), plaintext=json.dumps(built["secret_payload"], ensure_ascii=False))
            self.db.execute(
                "INSERT INTO user_credentials (slot_id, user_id, provider_kind, label, account_mode, base_url, default_model, key_masked, nonce_b64, ciphertext_b64, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (new_sid, user_id, "vertex_oauth", built["label"], "n/a", "", built["default_model"], built["key_masked"], nonce_b64, ct_b64, now_s, now_s),
            )
            saved = self.db.fetchone("SELECT * FROM user_credentials WHERE slot_id = ?", (new_sid,))
            assert saved is not None
            return self._masked_from_row(saved, meta=built["secret_payload"])

    def update_oauth_tokens(
        self, *, user_id: str, slot_id: str, access_token: str, access_token_expires_at: int,
        refresh_token: str | None = None, google_email: str | None = None, google_sub: str | None = None,
    ) -> DecryptedCredential:
        """Persist rotated OAuth tokens for an existing vertex_oauth slot."""
        crypto, clean_sid = self._require_crypto(), (slot_id or "").strip()
        with self.db.transaction():
            row = self.db.fetchone("SELECT * FROM user_credentials WHERE slot_id = ? AND user_id = ?", (clean_sid, user_id))
            if row is None:
                raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
            payload = self._decrypt_row_payload(user_id=user_id, row=row)
            payload["access_token"], payload["access_token_expires_at"] = str(access_token or "").strip(), int(access_token_expires_at or 0)
            if refresh_token and str(refresh_token).strip():
                payload["refresh_token"] = str(refresh_token).strip()
            if google_email and str(google_email).strip():
                payload["google_email"] = str(google_email).strip()
            if google_sub and str(google_sub).strip():
                payload["google_sub"] = str(google_sub).strip()
            masked = mask_api_key(str(payload.get("google_email") or "")) if payload.get("google_email") else str(row["key_masked"])
            nonce_b64, ct_b64 = crypto.encrypt_secret(user_id=user_id, provider_id=self._aad_scope(str(row["provider_kind"]), clean_sid), plaintext=json.dumps(payload, ensure_ascii=False))
            self.db.execute("UPDATE user_credentials SET key_masked=?, nonce_b64=?, ciphertext_b64=?, updated_at=? WHERE slot_id=? AND user_id=?", (masked, nonce_b64, ct_b64, utc_now_iso(), clean_sid, user_id))
            updated = self.db.fetchone("SELECT * FROM user_credentials WHERE slot_id = ?", (clean_sid,))
            assert updated is not None
        return self._to_decrypted(updated, payload)

    def save_credential(
        self,
        *,
        user_id: str,
        provider_id: str,
        api_key: str,
        base_url: str = "",
        label: str = "",
        default_model: str = "",
    ) -> MaskedCredential:
        """Legacy per-provider upsert compatibility wrapper backed by user_credentials."""
        clean_pid = self._validate_provider_id(provider_id)
        existing = self.db.fetchone(
            "SELECT slot_id, label FROM user_credentials WHERE user_id = ? AND provider_kind = ? ORDER BY updated_at DESC LIMIT 1",
            (user_id, clean_pid),
        )
        if existing is not None:
            eff_label = label if (label or "").strip() else existing["label"]
            return self.update_slot(
                user_id=user_id,
                slot_id=existing["slot_id"],
                label=eff_label,
                base_url=base_url,
                default_model=default_model,
                api_key=api_key,
            )
        return self.create_slot(
            user_id=user_id,
            provider_kind=clean_pid,
            label=(label or "").strip() or clean_pid,
            base_url=base_url,
            default_model=default_model,
            api_key=api_key,
        )

    def _safe_meta_for_row(self, row: dict[str, Any]) -> dict[str, Any]:
        if self.crypto is None:
            return {}
        try:
            return self._decrypt_row_payload(user_id=str(row["user_id"]), row=row)
        except Exception:
            return {}

    def _masked_from_row(self, r: dict[str, Any], *, meta: dict[str, Any] | None = None) -> MaskedCredential:
        info = meta if meta is not None else self._safe_meta_for_row(r)
        return MaskedCredential(
            id=r["slot_id"],
            user_id=r["user_id"],
            provider_id=r["provider_kind"],
            label=r.get("label") or "",
            account_mode=r.get("account_mode") or "n/a",
            default_model=r.get("default_model") or "",
            base_url=r.get("base_url") or "",
            key_masked=r["key_masked"],
            client_id=str(info.get("client_id") or ""),
            auth_mode=str(info.get("auth_mode") or ""),
            pinned_account_id=str(info.get("pinned_account_id") or ""),
            gcp_project=str(info.get("gcp_project") or ""),
            gcp_location=str(info.get("gcp_location") or ""),
            google_email=str(info.get("google_email") or ""),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def list_slots(self, user_id: str) -> list[MaskedCredential]:
        rows = self.db.fetchall(
            """
            SELECT slot_id, user_id, provider_kind, label, account_mode, default_model,
                   base_url, key_masked, nonce_b64, ciphertext_b64, created_at, updated_at
            FROM user_credentials
            WHERE user_id = ?
            ORDER BY updated_at DESC, provider_kind ASC
            """,
            (user_id,),
        )
        return [self._masked_from_row(r) for r in rows]

    def list_masked_credentials(self, user_id: str) -> list[MaskedCredential]:
        return self.list_slots(user_id)

    def get_masked_slot(self, user_id: str, slot_id: str) -> MaskedCredential | None:
        clean_sid = (slot_id or "").strip()
        if not clean_sid:
            return None
        row = self.db.fetchone(
            """
            SELECT slot_id, user_id, provider_kind, label, account_mode, default_model,
                   base_url, key_masked, nonce_b64, ciphertext_b64, created_at, updated_at
            FROM user_credentials
            WHERE user_id = ? AND slot_id = ?
            """,
            (user_id, clean_sid),
        )
        return self._masked_from_row(row) if row is not None else None

    def get_masked_credential(self, user_id: str, provider_id: str) -> MaskedCredential | None:
        clean_pid = self._validate_provider_id(provider_id)
        row = self.db.fetchone(
            """
            SELECT slot_id, user_id, provider_kind, label, account_mode, default_model,
                   base_url, key_masked, nonce_b64, ciphertext_b64, created_at, updated_at
            FROM user_credentials
            WHERE user_id = ? AND provider_kind = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (user_id, clean_pid),
        )
        return self._masked_from_row(row) if row is not None else None

    def delete_slot(self, *, user_id: str, slot_id: str) -> bool:
        clean_sid = (slot_id or "").strip()
        if not clean_sid:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "slot_id is required")
        with self.db.transaction():
            cnt = self.db.execute(
                "DELETE FROM user_credentials WHERE user_id = ? AND slot_id = ?",
                (user_id, clean_sid),
            )
        if cnt <= 0:
            raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
        if self._log_fn is not None:
            try:
                self._log_fn(
                    {
                        "kind": "portal.byok.deleted",
                        "user_id": user_id,
                        "slot_id": clean_sid,
                    }
                )
            except Exception:
                pass
        return True

    def delete_credential(self, *, user_id: str, provider_id: str) -> bool:
        clean_pid = self._validate_provider_id(provider_id)
        with self.db.transaction():
            cnt = self.db.execute(
                "DELETE FROM user_credentials WHERE user_id = ? AND provider_kind = ?",
                (user_id, clean_pid),
            )
        if cnt <= 0:
            raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential not found")
        if self._log_fn is not None:
            try:
                self._log_fn(
                    {
                        "kind": "portal.byok.deleted",
                        "user_id": user_id,
                        "provider_id": clean_pid,
                    }
                )
            except Exception:
                pass
        return True

    def _to_decrypted(self, row: dict[str, Any], payload: dict[str, Any]) -> DecryptedCredential:
        pkind = str(row["provider_kind"])
        api_key = str(payload.get("api_key") or payload.get("bearer_token") or "")
        return DecryptedCredential(
            id=row["slot_id"],
            user_id=row["user_id"],
            provider_id=pkind,
            label=row.get("label") or "",
            default_model=row.get("default_model") or "",
            base_url=row.get("base_url") or "",
            api_key=api_key,
            account_mode=str(payload.get("account_mode") or row.get("account_mode") or "n/a"),
            client_id=str(payload.get("client_id") or ""),
            auth_mode=str(payload.get("auth_mode") or "ed25519"),
            ed25519_private_key_pem=str(payload.get("ed25519_private_key_pem") or ""),
            bearer_token=str(payload.get("bearer_token") or ""),
            pinned_account_id=str(payload.get("pinned_account_id") or ""),
            gcp_project=str(payload.get("gcp_project") or ""),
            gcp_location=str(payload.get("gcp_location") or ""),
            sa_json=str(payload.get("sa_json") or ""),
            refresh_token=str(payload.get("refresh_token") or ""),
            access_token=str(payload.get("access_token") or ""),
            access_token_expires_at=int(payload.get("access_token_expires_at") or 0),
            token_uri=str(payload.get("token_uri") or "https://oauth2.googleapis.com/token"),
            scopes=tuple(str(s) for s in (payload.get("scopes") or ()) if str(s or "").strip()),
            google_email=str(payload.get("google_email") or ""),
            google_sub=str(payload.get("google_sub") or ""),
        )

    def resolve_slot(self, *, user_id: str, slot_id: str) -> DecryptedCredential | None:
        clean_sid = (slot_id or "").strip()
        if not clean_sid:
            return None
        row = self.db.fetchone(
            """
            SELECT slot_id, user_id, provider_kind, label, account_mode, default_model,
                   base_url, nonce_b64, ciphertext_b64
            FROM user_credentials
            WHERE user_id = ? AND slot_id = ?
            """,
            (user_id, clean_sid),
        )
        if row is None:
            return None
        payload = self._decrypt_row_payload(user_id=user_id, row=row)
        return self._to_decrypted(row, payload)

    def resolve_decrypted_credential(
        self,
        *,
        user_id: str,
        preferred_provider_id: str | None = None,
        slot_id: str | None = None,
    ) -> DecryptedCredential | None:
        if slot_id:
            return self.resolve_slot(user_id=user_id, slot_id=slot_id)
        if preferred_provider_id:
            clean_pid = self._validate_provider_id(preferred_provider_id)
            row = self.db.fetchone(
                """
                SELECT slot_id, user_id, provider_kind, label, account_mode, default_model,
                       base_url, nonce_b64, ciphertext_b64
                FROM user_credentials
                WHERE user_id = ? AND provider_kind = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id, clean_pid),
            )
        else:
            row = self.db.fetchone(
                """
                SELECT slot_id, user_id, provider_kind, label, account_mode, default_model,
                       base_url, nonce_b64, ciphertext_b64
                FROM user_credentials
                WHERE user_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            )
        if row is None:
            return None
        payload = self._decrypt_row_payload(user_id=user_id, row=row)
        return self._to_decrypted(row, payload)
