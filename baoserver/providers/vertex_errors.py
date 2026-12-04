"""Shared Vertex transport error type and constants."""
from __future__ import annotations

PINNED_GCP_PROJECT = "project-79748e66-c07c-48d1-b0b"
DEFAULT_CLIENT_ID = "baoserver"
DEFAULT_AUTH_MODE = "ed25519"
DEFAULT_ED25519_KEY_FILE = "/etc/baoserver/cmsgw-ed25519.key"


class VertexTransportError(RuntimeError):
    """Typed error raised on Vertex transport, config, auth, or API failures (D-7)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        mode: str = "",
        project: str = PINNED_GCP_PROJECT,
        location: str = "",
        model: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after
        self.mode = mode
        self.project = project
        self.location = location
        self.model = model

    def __str__(self) -> str:
        parts = [self.code]
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        if self.retry_after is not None:
            parts.append(f"retry_after={self.retry_after}")
        return f"[vertex_transport:{':'.join(parts)}] {self.message}"
