"""Secret file permission checks and companion env/file validation helpers."""
from __future__ import annotations

import os
import stat
from typing import Any

_SECRET_FILE_KEYS = {
    "token_file",
    "key_file",
    "tls_key_file",
    "master_key_file",
    "ed25519_key_file",
    "sa_file",
    "gcp_sa_file",
    "credentials_file",
    "secret_file",
    "client_secret_file",
    "api_key_file",
    "openai_api_key_file",
}


class ConfigError(RuntimeError):
    """Raised on invalid configuration or missing required files."""


class SecretPermissionError(ConfigError):
    """Raised when a secret file has unsafe (world-accessible) permissions."""


def resolve_config_path(base_dir: str, raw: str) -> str:
    """Resolve user/relative TOML path against base_dir."""
    if not raw:
        return ""
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return os.path.normpath(expanded)
    return os.path.normpath(os.path.join(base_dir, expanded))


def walk_secret_files(obj: Any, section: str = "") -> list[tuple[str, str]]:
    """Collect (dotted_key, raw_path) pairs for all configured secret file paths."""
    found: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            full_k = f"{section}.{k}" if section else k
            if isinstance(v, dict):
                found.extend(walk_secret_files(v, full_k))
            elif isinstance(v, str) and v.strip():
                if k in _SECRET_FILE_KEYS or (section == "tls" and k == "key_file"):
                    found.append((full_k, v.strip()))
    return found


def check_secret_file(path: str, *, required: bool = True) -> str:
    """Verify a secret file exists (if required) and is NOT world-readable/writable/executable."""
    if not path:
        if required:
            raise ConfigError("secret file path is empty")
        return ""
    if not os.path.exists(path):
        if required:
            raise ConfigError(f"secret file not found: {path}")
        return path
    if not os.path.isfile(path):
        raise ConfigError(f"secret path is not a regular file: {path}")
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode & (stat.S_IROTH | stat.S_IWOTH | stat.S_IXOTH):
        raise SecretPermissionError(
            f"refusing secret file with world-accessible mode {oct(mode)}: {path}"
        )
    return path


def load_secrets_env(path: str, *, required: bool = False) -> dict[str, str]:
    """Parse KEY=VALUE pairs from secrets.env after verifying permissions."""
    if not path or not os.path.exists(path):
        if required:
            raise ConfigError(f"secrets.env not found: {path}")
        return {}
    check_secret_file(path, required=True)
    out: dict[str, str] = {}
    with open(path, encoding="utf-8") as f:
        for lineno, raw in enumerate(f, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                raise ConfigError(f"invalid line {lineno} in {path}")
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
                v = v[1:-1]
            if not k:
                raise ConfigError(f"empty key on line {lineno} in {path}")
            out[k] = v
    return out


def validate_runtime_secrets(cfg: Any, data: dict[str, Any], base_dir: str) -> None:
    """Load secrets.env and permission-check all configured secret *_file paths."""
    sec_cfg = data.get("secrets") or {}
    explicit_env = sec_cfg.get("env_file")
    if explicit_env:
        cfg.secrets = load_secrets_env(resolve_config_path(base_dir, str(explicit_env)), required=True)
    else:
        default_env = os.path.join(base_dir, "secrets.env")
        if os.path.exists(default_env):
            cfg.secrets = load_secrets_env(default_env, required=True)

    for key_name, raw_val in walk_secret_files(data):
        resolved = resolve_config_path(base_dir, raw_val)
        required_here = (
            key_name == "tls.key_file"
            or (key_name == "portal.tls_key_file" and cfg.portal.enabled)
            or (key_name == "portal.master_key_file" and bool(cfg.portal.master_key_file))
            or (key_name == "portal.google_oauth.client_secret_file" and cfg.portal.google_oauth.enabled)
            or (key_name == "mqtt_broker.tls_key_file" and cfg.mqtt_broker.enabled)
            or (
                key_name == "ytlite.token_file"
                and cfg.ytlite.enabled
                and cfg.ytlite.engine_mode == "external_ytlite"
            )
            or key_name.startswith(f"agent.{cfg.agent.adapter}.")
        )
        check_secret_file(resolved, required=required_here)
        if os.path.exists(resolved):
            cfg.secret_files[key_name] = resolved

    if cfg.ytlite.enabled and cfg.ytlite.engine_mode == "external_ytlite":
        cfg.secret_files["ytlite.token_file"] = check_secret_file(cfg.ytlite.token_file, required=True)
    elif cfg.ytlite.enabled and cfg.ytlite.token_file and os.path.exists(cfg.ytlite.token_file):
        cfg.secret_files["ytlite.token_file"] = check_secret_file(cfg.ytlite.token_file, required=True)

    if cfg.portal.google_oauth.enabled:
        cfg.secret_files["portal.google_oauth.client_secret_file"] = check_secret_file(
            cfg.portal.google_oauth.client_secret_file, required=True
        )
