"""Ed25519 request signer (file + inline PEM) and GCP SA OAuth2 JWT token minting."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.parse

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.providers.vertex_errors import (
    DEFAULT_ED25519_KEY_FILE,
    VertexTransportError,
)

OAUTH_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
_SAFE_SEGMENT_RX = re.compile(r"^[A-Za-z0-9._-]+$")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _validate_client_id(client_id: str) -> str:
    cid = (client_id or "").strip()
    if not cid or not _SAFE_SEGMENT_RX.match(cid):
        raise VertexTransportError("invalid_config", f"invalid client_id: {client_id!r}")
    return cid


def build_ed25519_signing_string(
    method: str,
    url_path: str,
    ts: str,
    nonce: str,
    raw_body: bytes,
) -> bytes:
    """Build exact Wave 1A/1B canonical UTF-8 payload: METHOD\\nPATH\\nTS\\nNONCE\\nSHA256_HEX."""
    body_hash = hashlib.sha256(raw_body).hexdigest().lower()
    return f"{method.upper()}\n{url_path}\n{ts}\n{nonce}\n{body_hash}".encode("utf-8")


class Ed25519KeySigner:
    """Assume-Breach Ed25519 request signer supporting disk key_file and inline PEM."""

    def __init__(
        self,
        key_file: str = "",
        *,
        mode: str = "cmsgw_relay",
        inline_pem: str = "",
    ):
        self.inline_pem = (inline_pem or "").strip()
        self.key_file = (key_file or "").strip() or ("" if self.inline_pem else DEFAULT_ED25519_KEY_FILE)
        self.mode = mode
        self._lock = threading.Lock()
        self._inline_key: Any = None
        self._cached_key: Any = None
        self._cached_stat: tuple[int, int] | None = None
        self._cached_openssl_stat: tuple[int, int] | None = None

    def _load_inline_key_locked(self) -> Any:
        if self._inline_key is not None:
            return self._inline_key
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError as e:
            raise VertexTransportError(
                "auth_dependency_missing",
                "cryptography package is required for inline Ed25519 signing",
                mode=self.mode,
            ) from e
        try:
            key_obj = serialization.load_pem_private_key(self.inline_pem.encode("utf-8"), password=None)
        except Exception as e:
            raise VertexTransportError(
                "key_invalid",
                f"failed to parse inline Ed25519 PEM private key: {type(e).__name__}",
                mode=self.mode,
            ) from e
        if not isinstance(key_obj, Ed25519PrivateKey):
            raise VertexTransportError(
                "key_invalid",
                f"inline key is {type(key_obj).__name__}, expected Ed25519PrivateKey",
                mode=self.mode,
            )
        self._inline_key = key_obj
        return key_obj

    def _validate_key_file_locked(self) -> tuple[int, int]:
        try:
            check_secret_file(self.key_file, required=True)
        except SecretPermissionError as e:
            self._cached_key = None
            self._cached_stat = None
            self._cached_openssl_stat = None
            raise VertexTransportError("key_permission", str(e), mode=self.mode) from e
        except ConfigError as e:
            self._cached_key = None
            self._cached_stat = None
            self._cached_openssl_stat = None
            raise VertexTransportError("key_missing", str(e), mode=self.mode) from e

        try:
            st = os.stat(self.key_file)
        except OSError as e:
            self._cached_key = None
            self._cached_stat = None
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_read_error",
                f"failed to stat Ed25519 key file {self.key_file}: {e}",
                mode=self.mode,
            ) from e
        return (int(st.st_mtime_ns), int(st.st_size))

    def _load_cryptography_key_locked(self, sig_stat: tuple[int, int]) -> Any | None:
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError:
            return None

        if self._cached_key is not None and self._cached_stat == sig_stat:
            return self._cached_key

        try:
            with open(self.key_file, "rb") as f:
                pem_bytes = f.read()
        except OSError as e:
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_read_error",
                f"failed to read Ed25519 key file {self.key_file}: {e}",
                mode=self.mode,
            ) from e

        if not pem_bytes.strip():
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"Ed25519 key file is empty: {self.key_file}",
                mode=self.mode,
            )

        try:
            key_obj = serialization.load_pem_private_key(pem_bytes, password=None)
        except Exception as e:
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"failed to parse Ed25519 PEM private key {self.key_file}: {type(e).__name__}",
                mode=self.mode,
            ) from e

        if not isinstance(key_obj, Ed25519PrivateKey):
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"private key {self.key_file} is {type(key_obj).__name__}, expected Ed25519PrivateKey",
                mode=self.mode,
            )

        self._cached_key = key_obj
        self._cached_stat = sig_stat
        return key_obj

    def _validate_openssl_key_locked(self, sig_stat: tuple[int, int]) -> None:
        if self._cached_openssl_stat == sig_stat:
            return
        try:
            with open(self.key_file, "rb") as f:
                pem_bytes = f.read()
        except OSError as e:
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_read_error",
                f"failed to read Ed25519 key file {self.key_file}: {e}",
                mode=self.mode,
            ) from e
        if not pem_bytes.strip():
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"Ed25519 key file is empty: {self.key_file}",
                mode=self.mode,
            )

        try:
            proc = subprocess.run(
                ["openssl", "pkey", "-in", self.key_file, "-noout", "-text"],
                capture_output=True,
                check=False,
            )
        except FileNotFoundError as e:
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "auth_dependency_missing",
                "neither cryptography package nor openssl binary is available for Ed25519 signing",
                mode=self.mode,
            ) from e
        except OSError as e:
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "auth_sign_error",
                f"openssl key validation failed: {e}",
                mode=self.mode,
            ) from e

        if proc.returncode != 0 or b"ED25519" not in proc.stdout.upper():
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"private key {self.key_file} is not a valid Ed25519 PEM key",
                mode=self.mode,
            )
        self._cached_openssl_stat = sig_stat

    def _sign_with_openssl_locked(self, signing_bytes: bytes) -> bytes:
        if not hasattr(os, "memfd_create"):
            raise VertexTransportError(
                "auth_dependency_missing",
                "os.memfd_create is required for zero-tempfile openssl Ed25519 signing",
                mode=self.mode,
            )
        try:
            fd = os.memfd_create("baoserver-ed25519")
        except OSError as e:
            raise VertexTransportError(
                "auth_sign_error",
                f"failed to create memfd for openssl Ed25519 signing: {e}",
                mode=self.mode,
            ) from e
        try:
            view = memoryview(signing_bytes)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                proc = subprocess.run(
                    [
                        "openssl",
                        "pkeyutl",
                        "-sign",
                        "-rawin",
                        "-inkey",
                        self.key_file,
                        "-in",
                        f"/proc/self/fd/{fd}",
                    ],
                    pass_fds=(fd,),
                    capture_output=True,
                    check=False,
                )
            except FileNotFoundError as e:
                raise VertexTransportError(
                    "auth_dependency_missing",
                    "openssl binary not found for Ed25519 signing",
                    mode=self.mode,
                ) from e
            except OSError as e:
                raise VertexTransportError(
                    "auth_sign_error",
                    f"openssl pkeyutl execution failed: {e}",
                    mode=self.mode,
                ) from e
        finally:
            os.close(fd)

        if proc.returncode != 0 or len(proc.stdout) != 64:
            err = proc.stderr.decode("utf-8", "replace").strip()[:160]
            raise VertexTransportError(
                "auth_sign_error",
                f"openssl Ed25519 signing failed (rc={proc.returncode}, sig_len={len(proc.stdout)}): {err}",
                mode=self.mode,
            )
        return proc.stdout

    def validate_ready(self) -> None:
        with self._lock:
            if self.inline_pem:
                self._load_inline_key_locked()
                return
            sig_stat = self._validate_key_file_locked()
            key_obj = self._load_cryptography_key_locked(sig_stat)
            if key_obj is None:
                self._validate_openssl_key_locked(sig_stat)

    def sign_bytes(self, signing_bytes: bytes) -> bytes:
        with self._lock:
            if self.inline_pem:
                key_obj = self._load_inline_key_locked()
            else:
                sig_stat = self._validate_key_file_locked()
                key_obj = self._load_cryptography_key_locked(sig_stat)
            if key_obj is not None:
                try:
                    sig = key_obj.sign(signing_bytes)
                except Exception as e:
                    raise VertexTransportError(
                        "auth_sign_error",
                        f"cryptography Ed25519 signing failed: {type(e).__name__}",
                        mode=self.mode,
                    ) from e
                if len(sig) != 64:
                    raise VertexTransportError(
                        "auth_sign_error",
                        f"unexpected Ed25519 signature length: {len(sig)}",
                        mode=self.mode,
                    )
                return sig

            self._validate_openssl_key_locked(sig_stat)
            return self._sign_with_openssl_locked(signing_bytes)


def sign_ext_ed25519_headers(
    *,
    client_id: str,
    method: str,
    url: str,
    raw_body: bytes = b"",
    key_file: str = DEFAULT_ED25519_KEY_FILE,
    ts: str | int | None = None,
    nonce: str | None = None,
    signer: Ed25519KeySigner | None = None,
) -> dict[str, str]:
    """Return Wave 1A/1B Assume-Breach Ed25519 headers for a single HTTP request."""
    cid = _validate_client_id(client_id)
    ts_str = str(int(time.time())) if ts is None else str(ts).strip()
    nonce_str = (secrets.token_urlsafe(18) if nonce is None else str(nonce)).strip()
    if not nonce_str or any(ch in nonce_str for ch in ("\r", "\n")):
        raise VertexTransportError("auth_sign_error", "generated nonce is invalid")
    url_path = urllib.parse.urlsplit(url).path or "/"
    canonical = build_ed25519_signing_string(method, url_path, ts_str, nonce_str, raw_body)
    eff_signer = signer if signer is not None else Ed25519KeySigner(key_file)
    sig_bytes = eff_signer.sign_bytes(canonical)
    return {
        "X-Ext-Client": cid,
        "X-Ext-Ts": ts_str,
        "X-Ext-Nonce": nonce_str,
        "X-Ext-Sig": _b64url(sig_bytes),
    }


def sign_rs256_jwt_assertion(sa: dict[str, Any], *, now_epoch: float | None = None) -> tuple[str, str]:
    """Mint signed RS256 OAuth2 JWT assertion for a parsed GCP service account JSON."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as e:
        raise VertexTransportError(
            "auth_dependency_missing",
            "cryptography package is required for RS256 service-account JWT signing",
        ) from e
    token_uri = str(sa.get("token_uri") or DEFAULT_TOKEN_URI).strip()
    iat = int(now_epoch if now_epoch is not None else time.time())
    exp = iat + 3600
    header: dict[str, Any] = {"alg": "RS256", "typ": "JWT"}
    if sa.get("private_key_id"):
        header["kid"] = sa["private_key_id"]
    claims = {
        "iss": sa["client_email"],
        "scope": OAUTH_SCOPE,
        "aud": token_uri,
        "iat": iat,
        "exp": exp,
    }
    h_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    c_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{c_b64}".encode("ascii")
    try:
        key_obj = serialization.load_pem_private_key(str(sa["private_key"]).encode("utf-8"), password=None)
        sig = key_obj.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception as e:
        raise VertexTransportError(
            "auth_sign_error",
            f"failed to sign service-account JWT: {type(e).__name__}: {e}",
        ) from e
    return token_uri, f"{h_b64}.{c_b64}.{_b64url(sig)}"


def mint_gcp_sa_access_token(
    sa: dict[str, Any],
    *,
    http_post: Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]],
    timeout_s: float = 8.0,
) -> tuple[str, float]:
    """Exchange a GCP SA dict for `(access_token, expires_at_epoch)`."""
    token_uri, jwt_assertion = sign_rs256_jwt_assertion(sa)
    form_bytes = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": jwt_assertion,
        }
    ).encode("ascii")
    status, raw = http_post(
        token_uri,
        form_bytes,
        {"Content-Type": "application/x-www-form-urlencoded"},
        timeout_s,
    )
    if status != 200:
        detail = raw.decode("utf-8", "replace")[:200]
        raise VertexTransportError(
            "auth_http_error",
            f"OAuth2 token exchange failed HTTP {status}: {detail}",
            http_status=status,
        )
    try:
        tok_obj = json.loads(raw.decode("utf-8"))
        tok = str(tok_obj["access_token"])
        expires_in = int(tok_obj.get("expires_in", 3600))
    except Exception as e:
        raise VertexTransportError("auth_bad_payload", f"invalid OAuth2 token payload: {e}") from e
    return tok, time.time() + max(60, expires_in)
