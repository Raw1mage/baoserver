"""AES-256-GCM BYOK secret encryption and tenant-scoped CredentialStore (A3)."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import ipaddress
import os
import re
import secrets
from typing import Any, Callable
import urllib.parse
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

ALLOWED_BYOK_PROVIDERS: tuple[str, ...] = ("gemini_ai_studio", "openai", "openai_compat")
MASTER_KEY_BYTES = 32
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")
_CRED_MODEL_RX = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "169.254.169.254",
        "fd00:ec2::254",
        "metadata.google.internal",
        "metadata.goog",
    }
)


def default_vendor_base_url(provider_id: str) -> str:
    pid = (provider_id or "").strip().lower()
    if pid == "gemini_ai_studio":
        return "https://generativelanguage.googleapis.com"
    if pid == "openai":
        return "https://api.openai.com/v1"
    return ""


def redact_secret(text: str, secret: str) -> str:
    msg = str(text or "")
    sec = (secret or "").strip()
    if sec and sec in msg:
        msg = msg.replace(sec, "<REDACTED>")
    return msg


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


def mask_api_key(secret: str) -> str:
    """Return a non-reversible masked hint prefix/last-4 representation for UI display."""
    s = (secret or "").strip()
    if len(s) >= 10:
        return f"{s[:4]}...{s[-4:]}"
    if len(s) >= 5:
        return f"{s[:2]}...{s[-2:]}"
    return "****"


def _is_blocked_metadata_host(raw_host: str) -> bool:
    host = (raw_host or "").strip().lower().rstrip(".")
    if not host:
        return True
    if host in _BLOCKED_METADATA_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if str(ip).lower() in _BLOCKED_METADATA_HOSTS:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip.is_link_local:
        return True
    return False


def _validate_base_url(provider_id: str, raw_url: str) -> str:
    clean = (raw_url or "").strip().rstrip("/")
    if not clean:
        if provider_id == "openai_compat":
            raise PortalValidationError("PORTAL_INVALID_INPUT", "base_url is required for openai_compat")
        return ""
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "base_url must be a valid http:// or https:// URL")
    if parsed.username or parsed.password:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "base_url must not embed credentials")
    if _is_blocked_metadata_host(parsed.hostname or ""):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "base_url targets a blocked metadata or invalid host",
        )
    return clean


def _validate_label(raw_label: str) -> str:
    if raw_label is None:
        return ""
    if not isinstance(raw_label, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "label must be a string")
    clean = _CONTROL_CHARS_RX.sub("", raw_label).strip()
    if len(clean) > 64:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "label must be <= 64 characters")
    return clean


def _validate_default_model(raw_model: str) -> str:
    if raw_model is None:
        return ""
    if not isinstance(raw_model, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "default_model must be a string")
    clean = raw_model.strip()
    if not clean:
        return ""
    if not _CRED_MODEL_RX.match(clean):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "default_model must be <= 128 valid characters [A-Za-z0-9._:/-]",
        )
    return clean


def _validate_api_key(raw_key: str) -> str:
    if not isinstance(raw_key, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "api_key must be a string")
    clean = raw_key.strip()
    if len(clean) < 8 or len(clean) > 512 or any(ch in clean for ch in ("\r", "\n")):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "api_key must be 8..512 single-line characters")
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


@dataclass(frozen=True)
class MaskedCredential:
    id: str
    user_id: str
    provider_id: str
    base_url: str
    key_masked: str
    created_at: str
    updated_at: str
    label: str = ""
    default_model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "provider_id": self.provider_id,
            "label": self.label,
            "default_model": self.default_model,
            "base_url": self.base_url,
            "key_masked": self.key_masked,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class DecryptedCredential:
    id: str
    user_id: str
    provider_id: str
    base_url: str
    api_key: str = ""
    label: str = ""
    default_model: str = ""

    def __repr__(self) -> str:
        return (
            f"DecryptedCredential(id={self.id!r}, user_id={self.user_id!r}, "
            f"provider_id={self.provider_id!r}, label={self.label!r}, "
            f"default_model={self.default_model!r}, base_url={self.base_url!r}, api_key='<REDACTED>')"
        )


class CredentialStore:
    """Tenant-isolated encrypted BYOK credential repository (never returns/logs plaintext keys in APIs)."""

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
        clean = (provider_id or "").strip().lower()
        if clean not in ALLOWED_BYOK_PROVIDERS:
            raise PortalValidationError(
                "PORTAL_INVALID_PROVIDER",
                f"unsupported BYOK provider {provider_id!r}; allowed: {ALLOWED_BYOK_PROVIDERS}",
            )
        return clean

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
        crypto = self._require_crypto()
        clean_pid = self._validate_provider_id(provider_id)
        clean_key = _validate_api_key(api_key)
        clean_url = _validate_base_url(clean_pid, base_url)
        clean_label = _validate_label(label)
        clean_model = _validate_default_model(default_model)
        masked = mask_api_key(clean_key)
        nonce_b64, ct_b64 = crypto.encrypt_secret(
            user_id=user_id,
            provider_id=clean_pid,
            plaintext=clean_key,
        )
        now_s = utc_now_iso()
        with self.db.transaction():
            existing = self.db.fetchone(
                "SELECT id, created_at FROM provider_credentials WHERE user_id = ? AND provider_id = ?",
                (user_id, clean_pid),
            )
            if existing is None:
                cred_id = str(uuid.uuid4())
                created_s = now_s
                self.db.execute(
                    """
                    INSERT INTO provider_credentials (
                        id, user_id, provider_id, label, default_model, base_url,
                        key_masked, nonce_b64, ciphertext_b64, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cred_id,
                        user_id,
                        clean_pid,
                        clean_label,
                        clean_model,
                        clean_url,
                        masked,
                        nonce_b64,
                        ct_b64,
                        created_s,
                        now_s,
                    ),
                )
            else:
                cred_id = existing["id"]
                created_s = existing["created_at"]
                self.db.execute(
                    """
                    UPDATE provider_credentials
                    SET label = ?, default_model = ?, base_url = ?, key_masked = ?,
                        nonce_b64 = ?, ciphertext_b64 = ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        clean_label,
                        clean_model,
                        clean_url,
                        masked,
                        nonce_b64,
                        ct_b64,
                        now_s,
                        cred_id,
                        user_id,
                    ),
                )
        if self._log_fn is not None:
            try:
                self._log_fn(
                    {
                        "kind": "portal.byok.saved",
                        "user_id": user_id,
                        "provider_id": clean_pid,
                        "key_masked": masked,
                    }
                )
            except Exception:
                pass
        return MaskedCredential(
            id=cred_id,
            user_id=user_id,
            provider_id=clean_pid,
            label=clean_label,
            default_model=clean_model,
            base_url=clean_url,
            key_masked=masked,
            created_at=created_s,
            updated_at=now_s,
        )

    def _masked_from_row(self, r: dict[str, Any]) -> MaskedCredential:
        return MaskedCredential(
            id=r["id"],
            user_id=r["user_id"],
            provider_id=r["provider_id"],
            label=r.get("label") or "",
            default_model=r.get("default_model") or "",
            base_url=r.get("base_url") or "",
            key_masked=r["key_masked"],
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def list_masked_credentials(self, user_id: str) -> list[MaskedCredential]:
        rows = self.db.fetchall(
            """
            SELECT id, user_id, provider_id, label, default_model, base_url, key_masked, created_at, updated_at
            FROM provider_credentials
            WHERE user_id = ?
            ORDER BY provider_id ASC
            """,
            (user_id,),
        )
        return [self._masked_from_row(r) for r in rows]

    def get_masked_credential(self, user_id: str, provider_id: str) -> MaskedCredential | None:
        clean_pid = self._validate_provider_id(provider_id)
        row = self.db.fetchone(
            """
            SELECT id, user_id, provider_id, label, default_model, base_url, key_masked, created_at, updated_at
            FROM provider_credentials
            WHERE user_id = ? AND provider_id = ?
            """,
            (user_id, clean_pid),
        )
        return self._masked_from_row(row) if row is not None else None

    def delete_credential(self, *, user_id: str, provider_id: str) -> bool:
        clean_pid = self._validate_provider_id(provider_id)
        with self.db.transaction():
            cnt = self.db.execute(
                "DELETE FROM provider_credentials WHERE user_id = ? AND provider_id = ?",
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

    def resolve_decrypted_credential(
        self,
        *,
        user_id: str,
        preferred_provider_id: str | None = None,
    ) -> DecryptedCredential | None:
        if preferred_provider_id:
            clean_pid = self._validate_provider_id(preferred_provider_id)
            row = self.db.fetchone(
                """
                SELECT id, user_id, provider_id, label, default_model, base_url, nonce_b64, ciphertext_b64
                FROM provider_credentials
                WHERE user_id = ? AND provider_id = ?
                """,
                (user_id, clean_pid),
            )
        else:
            row = self.db.fetchone(
                """
                SELECT id, user_id, provider_id, label, default_model, base_url, nonce_b64, ciphertext_b64
                FROM provider_credentials
                WHERE user_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            )
        if row is None:
            return None
        crypto = self._require_crypto()
        try:
            plain = crypto.decrypt_secret(
                user_id=user_id,
                provider_id=row["provider_id"],
                nonce_b64=row["nonce_b64"],
                ciphertext_b64=row["ciphertext_b64"],
            )
        except (InvalidTag, ValueError) as exc:
            raise MasterKeyError("SECRET_MASTER_KEY_UNSAFE", f"BYOK decryption failed: {type(exc).__name__}") from exc
        return DecryptedCredential(
            id=row["id"],
            user_id=row["user_id"],
            provider_id=row["provider_id"],
            label=row.get("label") or "",
            default_model=row.get("default_model") or "",
            base_url=row.get("base_url") or "",
            api_key=plain,
        )
