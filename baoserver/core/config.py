"""Configuration and secret loader for baoserver (design §12).

Loads /etc/baoserver/baoserver.toml (or --config <path>) and companion secrets.env / *_file secrets.
Startup refuses to run if any secret file is world-readable (or world-writable/executable).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import os
import stat
import tomllib
from typing import Any


DEFAULT_CONFIG_PATH = "/etc/baoserver/baoserver.toml"
PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.dirname(PACKAGE_DIR)
DEFAULT_RULES_PATH = os.path.join(PACKAGE_DIR, "config", "rules.json")
DEFAULT_PORTS_PATH = os.path.join(PACKAGE_DIR, "config", "ports.json")
DEFAULT_MEDIA_DIR = os.path.join(REPO_ROOT, "work", "replica", "media")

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
    "api_key_file",
    "openai_api_key_file",
}


class ConfigError(RuntimeError):
    """Raised on invalid configuration or missing required files."""


class SecretPermissionError(ConfigError):
    """Raised when a secret file has unsafe (world-accessible) permissions."""


def parse_host_port(spec: str, default_host: str = "0.0.0.0") -> tuple[str, int]:
    s = (spec or "").strip()
    if not s:
        raise ConfigError("empty host:port spec")
    if ":" not in s:
        return default_host, int(s)
    host, _, port_s = s.rpartition(":")
    host = host.strip("[]") or default_host
    try:
        port = int(port_s)
    except ValueError as e:
        raise ConfigError(f"invalid port in {spec!r}") from e
    if not (0 <= port <= 65535):
        raise ConfigError(f"port out of range in {spec!r}")
    return host, port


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


def _resolve_path(base_dir: str, raw: str) -> str:
    if not raw:
        return ""
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return os.path.normpath(expanded)
    return os.path.normpath(os.path.join(base_dir, expanded))


def _walk_secret_files(obj: Any, section: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            full_k = f"{section}.{k}" if section else k
            if isinstance(v, dict):
                found.extend(_walk_secret_files(v, full_k))
            elif isinstance(v, str) and v.strip():
                if k in _SECRET_FILE_KEYS or (section == "tls" and k == "key_file"):
                    found.append((full_k, v.strip()))
    return found


@dataclass
class ListenConfig:
    mode: str = "mux"  # "mux" | "direct" | "roles"
    mux: str = "0.0.0.0:8120"
    direct: list[str] = field(
        default_factory=lambda: ["0.0.0.0:443", "0.0.0.0:80", "0.0.0.0:8888", "0.0.0.0:8003"]
    )
    base_port: int = 18120
    bind: str = "127.0.0.1"
    h2_sni: list[str] = field(default_factory=lambda: ["jp-h2asr.ainirobot.com"])


@dataclass
class TlsConfig:
    cert_file: str = ""
    key_file: str = ""


@dataclass
class MediaConfig:
    host: str = "192.168.50.10"
    dir: str = DEFAULT_MEDIA_DIR


@dataclass
class DeviceConfig:
    default_id: str = "bao-01"
    locale: str = "zh-TW"
    final_time_out_ms: int = 12000
    send_margin_ms: int = 1200
    late_ttl_s: float = 600.0
    late_capture_timeout_s: float = 30.0
    max_history_turns: int = 6


@dataclass
class CmsgwConfig:
    base_url: str = ""
    client_id: str = ""
    auth_mode: str = "ed25519"  # "ed25519" | "bearer"
    ed25519_key_file: str = ""
    token_file: str = ""
    endpoint_template: str = "{base_url}/api/v2/ext/{client_id}/model/generateContent"
    pinned_account_id: str = ""
    timeout_s: float = 60.0
    max_response_bytes: int = 16 * 1024 * 1024


@dataclass
class WeatherConfig:
    api_key_file: str = "/etc/baoserver/weather.key"
    cache_ttl_s: float = 900.0
    timeout_s: float = 8.0


@dataclass
class LlmDirectConfig:
    api: str = "vertex"
    model: str = "gemini-3-flash-preview"
    location: str = "global"
    system_prompt: str = ""
    max_tool_rounds: int = 1
    timeout_s: float = 30.0
    fast_path_rules: bool = False
    thinking_level: str = ""
    thinking_budget: int | None = None
    openai_base_url: str = ""
    openai_api_key_file: str = "/etc/baoserver/llm.key"
    openai_model: str = ""


@dataclass
class SttConfig:
    provider: str = "sensevoice_local"
    canned_fallback: bool = False
    model_dir: str = ""
    python_bin: str = ""


@dataclass
class GcpConfig:
    sa_file: str = ""
    project: str = ""
    location: str = "us-central1"


@dataclass
class TtsConfig:
    provider: str = "sherpa_vits"
    transport: str = "cmsgw_relay"  # "cmsgw_relay" | "vertex_sa"
    speed: float | None = None
    model_dir: str = ""
    python_bin: str = ""
    project: str = ""
    location: str = ""
    model: str = "gemini-2.5-flash-preview-tts"
    voice: str = "Kore"
    timeout_s: float = 8.0
    gcp_sa_file: str = ""
    cache_enabled: bool = True
    cache_max_entries: int = 128
    cache_max_chars: int = 40
    header_per_chunk: bool = True
    chunk_max_chars: int = 60
    first_chunk_max_chars: int = 28
    single_chunk_max_chars: int = 35
    chunk_late_s: float = 8.0
    session_ttl_s: float = 120.0


@dataclass
class AgentConfig:
    adapter: str = "rules"
    rules_file: str = DEFAULT_RULES_PATH
    hook_url: str = ""
    echo_prefix: str = ""
    deadline_ms: int = 4500
    session_idle_s: int = 120
    turn_ttl_s: float = 600.0
    turn_max_entries: int = 1024


@dataclass
class LogConfig:
    dir: str = "/var/log/baoserver"
    file: str = ""
    scrub: bool = True
    transcripts: bool = False
    raw_dir: str = ""


@dataclass
class HealthConfig:
    enabled: bool = True
    bind: str = "127.0.0.1"
    port: int = 8121
    probe_interval_s: int = 300
    probe_max_age_s: int = 600
    cert_warn_days: int = 30


@dataclass
class PortalConfig:
    enabled: bool = False
    bind: str = "127.0.0.1"
    port: int = 8443
    db_path: str = "/var/lib/baoserver/portal.db"
    session_ttl_s: int = 7 * 86400
    session_idle_s: int = 86400
    allow_insecure_http_dev: bool = False
    legacy_single_device: bool = True
    public_base_url: str = ""
    tls_cert_file: str = ""
    tls_key_file: str = ""
    master_key_file: str = ""
    trusted_proxy_ips: list[str] = field(default_factory=lambda: ["192.168.50.89"])
    public_origin: str = ""
    default_ytlite_entitled: bool = True
    strict_multi_tenant: bool = False


@dataclass
class MqttBrokerConfig:
    enabled: bool = False
    bind: str = "0.0.0.0"
    port: int = 1883
    product_key: str = "a1baoserver"
    endpoint_host: str = ""
    tls_cert_file: str = ""
    tls_key_file: str = ""
    keepalive_s: int = 60


@dataclass
class YtliteConfig:
    enabled: bool = False
    engine_mode: str = "standalone"  # "standalone" | "hybrid" | "external_ytlite"
    base_url: str = "http://192.168.50.41:1214"
    invidious_api_url: str = ""
    token_file: str = ""
    public_base_url: str = "http://192.168.50.12"
    deno_bin: str = "/usr/local/bin/deno"
    ytdlp_cache_ttl_s: int = 600
    rss_cache_ttl_s: int = 300
    rss_timeout_s: float = 8.0
    timeout_s: float = 10.0
    search_limit: int = 5
    queue_ttl_s: int = 7200
    skip_live: bool = True
    min_duration_s: int = 0
    max_duration_s: int = 0
    auto_next_enabled: bool = True
    announce_track_title: bool = False
    member_access: str = "owner_only"
    probe_rate_limit_rpm: int = 10
    max_queue_devices: int = 256
    max_queue_tokens: int = 4096


@dataclass
class BaoConfig:
    config_path: str = ""
    listen: ListenConfig = field(default_factory=ListenConfig)
    tls: TlsConfig = field(default_factory=TlsConfig)
    media: MediaConfig = field(default_factory=MediaConfig)
    device: DeviceConfig = field(default_factory=DeviceConfig)
    cmsgw: CmsgwConfig = field(default_factory=CmsgwConfig)
    weather: WeatherConfig = field(default_factory=WeatherConfig)
    gcp: GcpConfig = field(default_factory=GcpConfig)
    stt: SttConfig = field(default_factory=SttConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    llm_direct: LlmDirectConfig = field(default_factory=LlmDirectConfig)
    log: LogConfig = field(default_factory=LogConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    portal: PortalConfig = field(default_factory=PortalConfig)
    ytlite: YtliteConfig = field(default_factory=YtliteConfig)
    mqtt_broker: MqttBrokerConfig = field(default_factory=MqttBrokerConfig)
    strict_multi_tenant: bool = False
    secrets: dict[str, str] = field(default_factory=dict, repr=False)
    secret_files: dict[str, str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


def _find_forbidden_host_tenant_keys(data: dict[str, Any]) -> list[str]:
    """Return dotted host config keys containing tenant/box credentials."""
    bad: list[str] = []
    csec = data.get("cmsgw")
    if isinstance(csec, dict):
        for k in ("base_url", "client_id", "ed25519_key_file", "token_file", "pinned_account_id"):
            val = csec.get(k)
            if val is not None and str(val).strip():
                bad.append(f"cmsgw.{k}")
    gsec = data.get("gcp")
    if isinstance(gsec, dict):
        for k in ("sa_file", "project"):
            val = gsec.get(k)
            if val is not None and str(val).strip():
                bad.append(f"gcp.{k}")
    ttssec = data.get("tts")
    if isinstance(ttssec, dict):
        for k in ("gcp_sa_file", "project"):
            val = ttssec.get(k)
            if val is not None and str(val).strip():
                bad.append(f"tts.{k}")
    return bad


def extract_legacy_host_slot(
    config_path: str | None = None,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read legacy host [cmsgw]/[gcp]/[tts] sections for one-shot vault migration only."""
    if data is None:
        path = config_path or os.environ.get("BAOSERVER_CONFIG") or DEFAULT_CONFIG_PATH
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.exists(path):
            raise ConfigError(f"config file not found: {path}")
        with open(path, "rb") as f:
            parsed = tomllib.load(f)
        base_dir = os.path.dirname(path)
    else:
        parsed = data
        base_dir = os.path.dirname(os.path.abspath(config_path)) if config_path else os.getcwd()

    csec = dict(parsed.get("cmsgw") or {})
    gsec = dict(parsed.get("gcp") or {})
    tsec = dict(parsed.get("tts") or {})
    if csec.get("ed25519_key_file"):
        csec["ed25519_key_file"] = _resolve_path(base_dir, str(csec["ed25519_key_file"]))
    if csec.get("token_file"):
        csec["token_file"] = _resolve_path(base_dir, str(csec["token_file"]))
    if gsec.get("sa_file"):
        gsec["sa_file"] = _resolve_path(base_dir, str(gsec["sa_file"]))
    if tsec.get("gcp_sa_file"):
        tsec["gcp_sa_file"] = _resolve_path(base_dir, str(tsec["gcp_sa_file"]))
    return {"cmsgw": csec, "gcp": gsec, "tts": tsec}


def load_config(
    config_path: str | None = None,
    *,
    require_config: bool = True,
    strict_multi_tenant: bool | None = None,
) -> BaoConfig:
    """Load TOML config and validate/load companion secrets."""
    path = config_path or os.environ.get("BAOSERVER_CONFIG") or DEFAULT_CONFIG_PATH
    path = os.path.abspath(os.path.expanduser(path))
    data: dict[str, Any] = {}
    if os.path.exists(path):
        with open(path, "rb") as f:
            data = tomllib.load(f)
        base_dir = os.path.dirname(path)
    else:
        if require_config:
            raise ConfigError(f"config file not found: {path}")
        base_dir = os.getcwd()

    cfg = BaoConfig(config_path=path if os.path.exists(path) else "", raw=data)
    psec_early = data.get("portal") or {}
    msec_early = data.get("multi_tenant") or {}
    if strict_multi_tenant is not None:
        strict_mt = bool(strict_multi_tenant)
    elif "strict_multi_tenant" in psec_early and psec_early["strict_multi_tenant"] is not None:
        strict_mt = bool(psec_early["strict_multi_tenant"])
    elif "strict" in msec_early and msec_early["strict"] is not None:
        strict_mt = bool(msec_early["strict"])
    else:
        strict_mt = False
    cfg.strict_multi_tenant = strict_mt
    cfg.portal.strict_multi_tenant = strict_mt
    if strict_mt:
        bad_keys = _find_forbidden_host_tenant_keys(data)
        if bad_keys:
            raise ConfigError(
                "HOST_TENANT_KEY_FORBIDDEN: host TOML contains tenant/box keys "
                f"({', '.join(bad_keys)}); run 'baoserver-portal migrate-host-slot' and remove them"
            )

    lsec = data.get("listen") or {}
    if "mode" in lsec:
        cfg.listen.mode = str(lsec["mode"]).strip()
    if cfg.listen.mode not in ("mux", "direct", "roles"):
        raise ConfigError(f"invalid listen.mode: {cfg.listen.mode!r}")
    if "mux" in lsec:
        cfg.listen.mux = str(lsec["mux"]).strip()
    if "direct" in lsec:
        cfg.listen.direct = [str(x).strip() for x in lsec["direct"]]
    if "base_port" in lsec:
        cfg.listen.base_port = int(lsec["base_port"])
    if "bind" in lsec:
        cfg.listen.bind = str(lsec["bind"]).strip()
    if "h2_sni" in lsec:
        cfg.listen.h2_sni = [str(x).strip().lower() for x in lsec["h2_sni"]]

    tsec = data.get("tls") or {}
    if tsec.get("cert_file"):
        cfg.tls.cert_file = _resolve_path(base_dir, str(tsec["cert_file"]))
    if tsec.get("key_file"):
        cfg.tls.key_file = _resolve_path(base_dir, str(tsec["key_file"]))

    msec = data.get("media") or {}
    if msec.get("host"):
        cfg.media.host = str(msec["host"]).strip()
    if msec.get("dir"):
        cfg.media.dir = _resolve_path(base_dir, str(msec["dir"]))

    dsec = data.get("device") or {}
    if dsec.get("default_id"):
        cfg.device.default_id = str(dsec["default_id"]).strip()
    if dsec.get("locale"):
        cfg.device.locale = str(dsec["locale"]).strip()
    if "final_time_out_ms" in dsec and dsec["final_time_out_ms"] is not None:
        cfg.device.final_time_out_ms = int(dsec["final_time_out_ms"])
    if "send_margin_ms" in dsec and dsec["send_margin_ms"] is not None:
        cfg.device.send_margin_ms = int(dsec["send_margin_ms"])
    if "late_ttl_s" in dsec and dsec["late_ttl_s"] is not None:
        cfg.device.late_ttl_s = float(dsec["late_ttl_s"])
    if "late_capture_timeout_s" in dsec and dsec["late_capture_timeout_s"] is not None:
        cfg.device.late_capture_timeout_s = float(dsec["late_capture_timeout_s"])
    if "max_history_turns" in dsec and dsec["max_history_turns"] is not None:
        cfg.device.max_history_turns = int(dsec["max_history_turns"])

    csec = data.get("cmsgw") or {}
    if csec.get("base_url") is not None:
        cfg.cmsgw.base_url = str(csec["base_url"]).strip()
    if csec.get("client_id"):
        cfg.cmsgw.client_id = str(csec["client_id"]).strip()
    if csec.get("auth_mode"):
        cfg.cmsgw.auth_mode = str(csec["auth_mode"]).strip().lower()
    if cfg.cmsgw.auth_mode not in ("ed25519", "bearer"):
        raise ConfigError(f"invalid cmsgw.auth_mode: {cfg.cmsgw.auth_mode!r}")
    if csec.get("ed25519_key_file"):
        cfg.cmsgw.ed25519_key_file = _resolve_path(base_dir, str(csec["ed25519_key_file"]))
    if csec.get("token_file"):
        cfg.cmsgw.token_file = _resolve_path(base_dir, str(csec["token_file"]))
    if csec.get("endpoint_template"):
        cfg.cmsgw.endpoint_template = str(csec["endpoint_template"]).strip()
    if csec.get("pinned_account_id"):
        cfg.cmsgw.pinned_account_id = str(csec["pinned_account_id"]).strip()
    if csec.get("timeout_s") is not None:
        cfg.cmsgw.timeout_s = float(csec["timeout_s"])
    if csec.get("max_response_bytes") is not None:
        cfg.cmsgw.max_response_bytes = int(csec["max_response_bytes"])

    wsec = data.get("weather") or {}
    if "api_key_file" in wsec and wsec["api_key_file"] is not None:
        raw_wkey = str(wsec["api_key_file"]).strip()
        cfg.weather.api_key_file = _resolve_path(base_dir, raw_wkey) if raw_wkey else ""
    elif "key_file" in wsec and wsec["key_file"] is not None:
        raw_wkey = str(wsec["key_file"]).strip()
        cfg.weather.api_key_file = _resolve_path(base_dir, raw_wkey) if raw_wkey else ""
    if wsec.get("cache_ttl_s") is not None:
        cfg.weather.cache_ttl_s = float(wsec["cache_ttl_s"])
    if wsec.get("timeout_s") is not None:
        cfg.weather.timeout_s = float(wsec["timeout_s"])

    gsec = data.get("gcp") or {}
    if gsec.get("sa_file"):
        cfg.gcp.sa_file = _resolve_path(base_dir, str(gsec["sa_file"]))
    if gsec.get("project"):
        cfg.gcp.project = str(gsec["project"]).strip()
    if gsec.get("location"):
        cfg.gcp.location = str(gsec["location"]).strip()
    elif gsec.get("region"):
        cfg.gcp.location = str(gsec["region"]).strip()

    sttsec = data.get("stt") or {}
    if sttsec.get("provider"):
        cfg.stt.provider = str(sttsec["provider"]).strip()
    if "canned_fallback" in sttsec:
        cfg.stt.canned_fallback = bool(sttsec["canned_fallback"])
    if sttsec.get("model_dir"):
        cfg.stt.model_dir = _resolve_path(base_dir, str(sttsec["model_dir"]))
    if sttsec.get("python_bin"):
        cfg.stt.python_bin = _resolve_path(base_dir, str(sttsec["python_bin"]))

    ttssec = data.get("tts") or {}
    if ttssec.get("provider"):
        cfg.tts.provider = str(ttssec["provider"]).strip()
    if ttssec.get("transport"):
        cfg.tts.transport = str(ttssec["transport"]).strip().lower()
    if cfg.tts.transport not in ("cmsgw_relay", "vertex_sa"):
        raise ConfigError(f"invalid tts.transport: {cfg.tts.transport!r}")
    if ttssec.get("speed") is not None:
        cfg.tts.speed = float(ttssec["speed"])
    if ttssec.get("model_dir"):
        cfg.tts.model_dir = _resolve_path(base_dir, str(ttssec["model_dir"]))
    if ttssec.get("python_bin"):
        cfg.tts.python_bin = _resolve_path(base_dir, str(ttssec["python_bin"]))
    if ttssec.get("project"):
        cfg.tts.project = str(ttssec["project"]).strip()
    if ttssec.get("location"):
        cfg.tts.location = str(ttssec["location"]).strip()
    elif ttssec.get("region"):
        cfg.tts.location = str(ttssec["region"]).strip()
    if ttssec.get("model"):
        cfg.tts.model = str(ttssec["model"]).strip()
    if ttssec.get("voice"):
        cfg.tts.voice = str(ttssec["voice"]).strip()
    if ttssec.get("timeout_s") is not None:
        cfg.tts.timeout_s = float(ttssec["timeout_s"])
    if ttssec.get("gcp_sa_file"):
        cfg.tts.gcp_sa_file = _resolve_path(base_dir, str(ttssec["gcp_sa_file"]))
    if "cache_enabled" in ttssec:
        cfg.tts.cache_enabled = bool(ttssec["cache_enabled"])
    if ttssec.get("cache_max_entries") is not None:
        cfg.tts.cache_max_entries = int(ttssec["cache_max_entries"])
    if ttssec.get("cache_max_chars") is not None:
        cfg.tts.cache_max_chars = int(ttssec["cache_max_chars"])
    if "header_per_chunk" in ttssec:
        cfg.tts.header_per_chunk = bool(ttssec["header_per_chunk"])
    if ttssec.get("chunk_max_chars") is not None:
        cfg.tts.chunk_max_chars = int(ttssec["chunk_max_chars"])
    if ttssec.get("first_chunk_max_chars") is not None:
        cfg.tts.first_chunk_max_chars = int(ttssec["first_chunk_max_chars"])
    if ttssec.get("single_chunk_max_chars") is not None:
        cfg.tts.single_chunk_max_chars = int(ttssec["single_chunk_max_chars"])
    if ttssec.get("chunk_late_s") is not None:
        cfg.tts.chunk_late_s = float(ttssec["chunk_late_s"])
    if ttssec.get("session_ttl_s") is not None:
        cfg.tts.session_ttl_s = float(ttssec["session_ttl_s"])

    ttslocal = data.get("tts_local_runtime") or {}
    if ttslocal.get("provider"):
        cfg.tts.provider = str(ttslocal["provider"]).strip()
    if ttslocal.get("model_dir"):
        cfg.tts.model_dir = _resolve_path(base_dir, str(ttslocal["model_dir"]))
    if ttslocal.get("python_bin"):
        cfg.tts.python_bin = _resolve_path(base_dir, str(ttslocal["python_bin"]))
    if ttslocal.get("speed") is not None:
        cfg.tts.speed = float(ttslocal["speed"])

    asec = data.get("agent") or {}
    if asec.get("adapter"):
        cfg.agent.adapter = str(asec["adapter"]).strip()
    if asec.get("rules_file"):
        cfg.agent.rules_file = _resolve_path(base_dir, str(asec["rules_file"]))
    if asec.get("hook_url"):
        cfg.agent.hook_url = str(asec["hook_url"]).strip()
    if "echo_prefix" in asec and asec["echo_prefix"] is not None:
        cfg.agent.echo_prefix = str(asec["echo_prefix"])
    if "deadline_ms" in asec:
        cfg.agent.deadline_ms = int(asec["deadline_ms"])
    if "session_idle_s" in asec:
        cfg.agent.session_idle_s = int(asec["session_idle_s"])
    if "turn_ttl_s" in asec:
        cfg.agent.turn_ttl_s = float(asec["turn_ttl_s"])
    if "turn_max_entries" in asec:
        cfg.agent.turn_max_entries = int(asec["turn_max_entries"])

    llm_sec: dict[str, Any] = {}
    if isinstance(asec.get("llm_direct"), dict):
        llm_sec.update(asec["llm_direct"])
    if isinstance(data.get("llm_direct"), dict):
        llm_sec.update(data["llm_direct"])
    openai_sec = asec.get("llm_openai") if isinstance(asec.get("llm_openai"), dict) else {}
    if llm_sec.get("api"):
        cfg.llm_direct.api = str(llm_sec["api"]).strip().lower()
    if llm_sec.get("model"):
        cfg.llm_direct.model = str(llm_sec["model"]).strip()
    if llm_sec.get("location"):
        cfg.llm_direct.location = str(llm_sec["location"]).strip()
    if "system_prompt" in llm_sec and llm_sec["system_prompt"] is not None:
        cfg.llm_direct.system_prompt = str(llm_sec["system_prompt"])
    if llm_sec.get("max_tool_rounds") is not None:
        cfg.llm_direct.max_tool_rounds = int(llm_sec["max_tool_rounds"])
    if llm_sec.get("timeout_s") is not None:
        cfg.llm_direct.timeout_s = float(llm_sec["timeout_s"])
    if "fast_path_rules" in llm_sec:
        cfg.llm_direct.fast_path_rules = bool(llm_sec["fast_path_rules"])
    if llm_sec.get("thinking_level") is not None:
        cfg.llm_direct.thinking_level = str(llm_sec["thinking_level"]).strip()
    if llm_sec.get("thinking_budget") is not None:
        cfg.llm_direct.thinking_budget = int(llm_sec["thinking_budget"])
    if llm_sec.get("openai_base_url"):
        cfg.llm_direct.openai_base_url = str(llm_sec["openai_base_url"]).strip()
    elif openai_sec.get("base_url"):
        cfg.llm_direct.openai_base_url = str(openai_sec["base_url"]).strip()
    if llm_sec.get("openai_api_key_file"):
        cfg.llm_direct.openai_api_key_file = _resolve_path(base_dir, str(llm_sec["openai_api_key_file"]))
    elif openai_sec.get("key_file"):
        cfg.llm_direct.openai_api_key_file = _resolve_path(base_dir, str(openai_sec["key_file"]))
    if llm_sec.get("openai_model"):
        cfg.llm_direct.openai_model = str(llm_sec["openai_model"]).strip()
    elif openai_sec.get("model"):
        cfg.llm_direct.openai_model = str(openai_sec["model"]).strip()

    logsec = data.get("log") or {}
    if "dir" in logsec:
        cfg.log.dir = _resolve_path(base_dir, str(logsec["dir"])) if logsec["dir"] else ""
    if logsec.get("file"):
        cfg.log.file = _resolve_path(base_dir, str(logsec["file"]))
    if "scrub" in logsec:
        cfg.log.scrub = bool(logsec["scrub"])
    if "transcripts" in logsec:
        cfg.log.transcripts = bool(logsec["transcripts"])
    if logsec.get("raw_dir"):
        cfg.log.raw_dir = _resolve_path(base_dir, str(logsec["raw_dir"]))

    hsec = data.get("health") or {}
    if "enabled" in hsec:
        cfg.health.enabled = bool(hsec["enabled"])
    if hsec.get("bind"):
        cfg.health.bind = str(hsec["bind"]).strip()
    if "port" in hsec:
        cfg.health.port = int(hsec["port"])
    if "probe_interval_s" in hsec:
        cfg.health.probe_interval_s = int(hsec["probe_interval_s"])
    if "probe_max_age_s" in hsec:
        cfg.health.probe_max_age_s = int(hsec["probe_max_age_s"])
    if "cert_warn_days" in hsec:
        cfg.health.cert_warn_days = int(hsec["cert_warn_days"])

    psec = data.get("portal") or {}
    if "enabled" in psec:
        cfg.portal.enabled = bool(psec["enabled"])
    if psec.get("bind"):
        cfg.portal.bind = str(psec["bind"]).strip()
    if "port" in psec and psec["port"] is not None:
        cfg.portal.port = int(psec["port"])
        if not (1 <= cfg.portal.port <= 65535):
            raise ConfigError(f"invalid portal.port: {cfg.portal.port}")
    if psec.get("db_path"):
        cfg.portal.db_path = _resolve_path(base_dir, str(psec["db_path"]))
    if "session_ttl_s" in psec and psec["session_ttl_s"] is not None:
        cfg.portal.session_ttl_s = max(60, int(psec["session_ttl_s"]))
    if "session_idle_s" in psec and psec["session_idle_s"] is not None:
        cfg.portal.session_idle_s = max(60, int(psec["session_idle_s"]))
    if "allow_insecure_http_dev" in psec:
        cfg.portal.allow_insecure_http_dev = bool(psec["allow_insecure_http_dev"])
    if "legacy_single_device" in psec:
        cfg.portal.legacy_single_device = bool(psec["legacy_single_device"])
    if "public_base_url" in psec and psec["public_base_url"] is not None:
        cfg.portal.public_base_url = str(psec["public_base_url"]).strip().rstrip("/")
    if psec.get("tls_cert_file"):
        cfg.portal.tls_cert_file = _resolve_path(base_dir, str(psec["tls_cert_file"]))
    if psec.get("tls_key_file"):
        cfg.portal.tls_key_file = _resolve_path(base_dir, str(psec["tls_key_file"]))
    if psec.get("master_key_file"):
        cfg.portal.master_key_file = _resolve_path(base_dir, str(psec["master_key_file"]))
    if "trusted_proxy_ips" in psec and psec["trusted_proxy_ips"] is not None:
        raw_proxies = psec["trusted_proxy_ips"]
        if not isinstance(raw_proxies, list):
            raise ConfigError("portal.trusted_proxy_ips must be a list of IP strings")
        parsed_proxies: list[str] = []
        for raw_ip in raw_proxies:
            s_ip = str(raw_ip or "").strip()
            if not s_ip:
                raise ConfigError("portal.trusted_proxy_ips contains an empty IP")
            try:
                parsed_proxies.append(str(ipaddress.ip_address(s_ip)))
            except ValueError as exc:
                raise ConfigError(f"invalid portal.trusted_proxy_ips entry: {s_ip!r}") from exc
        cfg.portal.trusted_proxy_ips = parsed_proxies
    if "public_origin" in psec and psec["public_origin"] is not None:
        pub_origin = str(psec["public_origin"]).strip().rstrip("/")
        if pub_origin and not (pub_origin.startswith("https://") or pub_origin.startswith("http://")):
            raise ConfigError(f"invalid portal.public_origin: {pub_origin!r}")
        cfg.portal.public_origin = pub_origin
    if "default_ytlite_entitled" in psec and psec["default_ytlite_entitled"] is not None:
        cfg.portal.default_ytlite_entitled = bool(psec["default_ytlite_entitled"])

    mbsec = data.get("mqtt_broker") or {}
    if "enabled" in mbsec:
        cfg.mqtt_broker.enabled = bool(mbsec["enabled"])
    if mbsec.get("bind"):
        cfg.mqtt_broker.bind = str(mbsec["bind"]).strip()
    if "port" in mbsec and mbsec["port"] is not None:
        cfg.mqtt_broker.port = int(mbsec["port"])
        if not (1 <= cfg.mqtt_broker.port <= 65535):
            raise ConfigError(f"invalid mqtt_broker.port: {cfg.mqtt_broker.port}")
    if mbsec.get("product_key"):
        cfg.mqtt_broker.product_key = str(mbsec["product_key"]).strip()
    if mbsec.get("endpoint_host") is not None:
        cfg.mqtt_broker.endpoint_host = str(mbsec["endpoint_host"]).strip()
    if mbsec.get("tls_cert_file"):
        cfg.mqtt_broker.tls_cert_file = _resolve_path(base_dir, str(mbsec["tls_cert_file"]))
    if mbsec.get("tls_key_file"):
        cfg.mqtt_broker.tls_key_file = _resolve_path(base_dir, str(mbsec["tls_key_file"]))
    if "keepalive_s" in mbsec and mbsec["keepalive_s"] is not None:
        cfg.mqtt_broker.keepalive_s = max(10, int(mbsec["keepalive_s"]))

    ysec = data.get("ytlite") or {}
    if "enabled" in ysec:
        cfg.ytlite.enabled = bool(ysec["enabled"])
    if "engine_mode" in ysec and ysec["engine_mode"] is not None:
        raw_mode = str(ysec["engine_mode"]).strip().lower()
        if raw_mode not in ("standalone", "hybrid", "external_ytlite"):
            raise ConfigError(f"invalid ytlite.engine_mode: {raw_mode}")
        cfg.ytlite.engine_mode = raw_mode
    if "base_url" in ysec and ysec["base_url"] is not None:
        cfg.ytlite.base_url = str(ysec["base_url"]).strip().rstrip("/")
    if "invidious_api_url" in ysec and ysec["invidious_api_url"] is not None:
        raw_inv = str(ysec["invidious_api_url"]).strip().rstrip("/")
        if raw_inv and not (raw_inv.startswith("https://") or raw_inv.startswith("http://")):
            raise ConfigError(f"invalid ytlite.invidious_api_url: {raw_inv!r}")
        cfg.ytlite.invidious_api_url = raw_inv
    if "token_file" in ysec and ysec["token_file"] is not None:
        raw_ytok = str(ysec["token_file"]).strip()
        cfg.ytlite.token_file = _resolve_path(base_dir, raw_ytok) if raw_ytok else ""
    if "public_base_url" in ysec and ysec["public_base_url"] is not None:
        cfg.ytlite.public_base_url = str(ysec["public_base_url"]).strip().rstrip("/")
    if "deno_bin" in ysec and ysec["deno_bin"] is not None:
        cfg.ytlite.deno_bin = str(ysec["deno_bin"]).strip() or "/usr/local/bin/deno"
    if "ytdlp_cache_ttl_s" in ysec and ysec["ytdlp_cache_ttl_s"] is not None:
        cfg.ytlite.ytdlp_cache_ttl_s = int(ysec["ytdlp_cache_ttl_s"])
        if cfg.ytlite.ytdlp_cache_ttl_s < 1 or cfg.ytlite.ytdlp_cache_ttl_s > 3600:
            raise ConfigError(f"invalid ytlite.ytdlp_cache_ttl_s: {cfg.ytlite.ytdlp_cache_ttl_s}")
    if "rss_cache_ttl_s" in ysec and ysec["rss_cache_ttl_s"] is not None:
        cfg.ytlite.rss_cache_ttl_s = int(ysec["rss_cache_ttl_s"])
        if cfg.ytlite.rss_cache_ttl_s < 60 or cfg.ytlite.rss_cache_ttl_s > 3600:
            raise ConfigError(f"invalid ytlite.rss_cache_ttl_s: {cfg.ytlite.rss_cache_ttl_s}")
    if "rss_timeout_s" in ysec and ysec["rss_timeout_s"] is not None:
        cfg.ytlite.rss_timeout_s = float(ysec["rss_timeout_s"])
        if cfg.ytlite.rss_timeout_s < 1.0 or cfg.ytlite.rss_timeout_s > 15.0:
            raise ConfigError(f"invalid ytlite.rss_timeout_s: {cfg.ytlite.rss_timeout_s}")
    if "timeout_s" in ysec and ysec["timeout_s"] is not None:
        cfg.ytlite.timeout_s = float(ysec["timeout_s"])
        if cfg.ytlite.timeout_s <= 0:
            raise ConfigError(f"invalid ytlite.timeout_s: {cfg.ytlite.timeout_s}")
    if "search_limit" in ysec and ysec["search_limit"] is not None:
        cfg.ytlite.search_limit = int(ysec["search_limit"])
        if cfg.ytlite.search_limit < 1:
            raise ConfigError(f"invalid ytlite.search_limit: {cfg.ytlite.search_limit}")
    if "queue_ttl_s" in ysec and ysec["queue_ttl_s"] is not None:
        cfg.ytlite.queue_ttl_s = int(ysec["queue_ttl_s"])
        if cfg.ytlite.queue_ttl_s < 1:
            raise ConfigError(f"invalid ytlite.queue_ttl_s: {cfg.ytlite.queue_ttl_s}")
    if "skip_live" in ysec and ysec["skip_live"] is not None:
        cfg.ytlite.skip_live = bool(ysec["skip_live"])
    if "min_duration_s" in ysec and ysec["min_duration_s"] is not None:
        cfg.ytlite.min_duration_s = int(ysec["min_duration_s"])
        if cfg.ytlite.min_duration_s < 0 or cfg.ytlite.min_duration_s > 86400:
            raise ConfigError(f"invalid ytlite.min_duration_s: {cfg.ytlite.min_duration_s}")
    if "max_duration_s" in ysec and ysec["max_duration_s"] is not None:
        cfg.ytlite.max_duration_s = int(ysec["max_duration_s"])
        if cfg.ytlite.max_duration_s < 0 or cfg.ytlite.max_duration_s > 86400:
            raise ConfigError(f"invalid ytlite.max_duration_s: {cfg.ytlite.max_duration_s}")
    if cfg.ytlite.max_duration_s > 0 and cfg.ytlite.min_duration_s > cfg.ytlite.max_duration_s:
        raise ConfigError(
            f"invalid ytlite duration range: min_duration_s ({cfg.ytlite.min_duration_s}) > max_duration_s ({cfg.ytlite.max_duration_s})"
        )
    if "auto_next_enabled" in ysec and ysec["auto_next_enabled"] is not None:
        cfg.ytlite.auto_next_enabled = bool(ysec["auto_next_enabled"])
    if "announce_track_title" in ysec and ysec["announce_track_title"] is not None:
        cfg.ytlite.announce_track_title = bool(ysec["announce_track_title"])
    if "member_access" in ysec and ysec["member_access"] is not None:
        raw_access = str(ysec["member_access"]).strip().lower()
        if raw_access not in ("owner_only", "all_users", "unified_membership"):
            raise ConfigError(f"invalid ytlite.member_access: {raw_access}")
        cfg.ytlite.member_access = raw_access
    if "probe_rate_limit_rpm" in ysec and ysec["probe_rate_limit_rpm"] is not None:
        cfg.ytlite.probe_rate_limit_rpm = int(ysec["probe_rate_limit_rpm"])
        if cfg.ytlite.probe_rate_limit_rpm < 1 or cfg.ytlite.probe_rate_limit_rpm > 60:
            raise ConfigError(f"invalid ytlite.probe_rate_limit_rpm: {cfg.ytlite.probe_rate_limit_rpm}")
    if "max_queue_devices" in ysec and ysec["max_queue_devices"] is not None:
        cfg.ytlite.max_queue_devices = int(ysec["max_queue_devices"])
        if cfg.ytlite.max_queue_devices < 8 or cfg.ytlite.max_queue_devices > 1024:
            raise ConfigError(f"invalid ytlite.max_queue_devices: {cfg.ytlite.max_queue_devices}")
    if "max_queue_tokens" in ysec and ysec["max_queue_tokens"] is not None:
        cfg.ytlite.max_queue_tokens = int(ysec["max_queue_tokens"])
        if cfg.ytlite.max_queue_tokens < 64 or cfg.ytlite.max_queue_tokens > 16384:
            raise ConfigError(f"invalid ytlite.max_queue_tokens: {cfg.ytlite.max_queue_tokens}")

    # Load and permission-check secrets.env
    sec_cfg = data.get("secrets") or {}
    explicit_env = sec_cfg.get("env_file")
    if explicit_env:
        env_path = _resolve_path(base_dir, str(explicit_env))
        cfg.secrets = load_secrets_env(env_path, required=True)
    else:
        default_env = os.path.join(base_dir, "secrets.env")
        if os.path.exists(default_env):
            cfg.secrets = load_secrets_env(default_env, required=True)

    # Permission-check any configured *_file secret paths
    for key_name, raw_val in _walk_secret_files(data):
        resolved = _resolve_path(base_dir, raw_val)
        required_here = (
            key_name == "tls.key_file"
            or (key_name == "portal.tls_key_file" and cfg.portal.enabled)
            or (key_name == "portal.master_key_file" and bool(cfg.portal.master_key_file))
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
        resolved_ytok = check_secret_file(cfg.ytlite.token_file, required=True)
        cfg.secret_files["ytlite.token_file"] = resolved_ytok
    elif cfg.ytlite.enabled and cfg.ytlite.token_file and os.path.exists(cfg.ytlite.token_file):
        resolved_ytok = check_secret_file(cfg.ytlite.token_file, required=True)
        cfg.secret_files["ytlite.token_file"] = resolved_ytok

    return cfg
