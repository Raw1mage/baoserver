"""baoserver Web Portal package (Phase 1 LAN MVP + Phase 2 Multi-User/Pairing/BYOK)."""
from __future__ import annotations

from baoserver.portal.crypto import (
    ByokCrypto,
    CredentialStore,
    DecryptedCredential,
    MaskedCredential,
    MasterKeyError,
    init_master_key_file,
)
from baoserver.portal.db import (
    PortalAuthError,
    PortalConflictError,
    PortalCsrfError,
    PortalDatabase,
    PortalDbError,
    PortalError,
    PortalForbiddenError,
    PortalGoneError,
    PortalNotFoundError,
    PortalQuotaError,
    PortalRateLimitError,
    PortalValidationError,
    run_migrations,
)
from baoserver.portal.devices import DeviceRecord, DeviceRegistry
from baoserver.portal.pairing import PairingClaimResult, PairingIssueResult, PairingService, is_pairing_utterance
from baoserver.portal.quota import LlmExecutionTarget, QuotaError, QuotaGuard

__all__ = [
    "ByokCrypto",
    "CredentialStore",
    "DecryptedCredential",
    "DeviceRecord",
    "DeviceRegistry",
    "LlmExecutionTarget",
    "MaskedCredential",
    "MasterKeyError",
    "PairingClaimResult",
    "PairingIssueResult",
    "PairingService",
    "PortalAuthError",
    "PortalConflictError",
    "PortalCsrfError",
    "PortalDatabase",
    "PortalDbError",
    "PortalError",
    "PortalForbiddenError",
    "PortalGoneError",
    "PortalNotFoundError",
    "PortalQuotaError",
    "PortalRateLimitError",
    "PortalValidationError",
    "QuotaError",
    "QuotaGuard",
    "init_master_key_file",
    "is_pairing_utterance",
    "run_migrations",
]
