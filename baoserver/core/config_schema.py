"""Typed configuration schema dataclasses and default paths for baoserver."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Any
import urllib.parse

from baoserver.core.config_secrets import ConfigError

VALID_UXBR_POSITIONS = frozenset({"bottom-right", "bottom-left", "top-right", "top-left"})
_UXBR_ORIGIN_FORBID_RX = re.compile(r"[\s;\"'<>\x00-\x1f\x7f,@\\]")


def normalize_uxbr_origin(raw: Any) -> str:
    """Validate an HTTP/HTTPS UXBR origin (scheme://host[:port]) cleanly; reject malformed input to ''."""
    s = str(raw or "").strip()
    if not s or _UXBR_ORIGIN_FORBID_RX.search(s):
        return ""
    try:
        parsed = urllib.parse.urlsplit(s)
    except ValueError:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    if parsed.path not in ("", "/") or not parsed.netloc or not parsed.hostname:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port is not None and not (1 <= port <= 65535):
        return ""
    return f"{scheme}://{parsed.netloc}"


def normalize_uxbr_position(raw: Any) -> str:
    pos = str(raw or "").strip().lower()
    return pos if pos in VALID_UXBR_POSITIONS else "bottom-right"

DEFAULT_CONFIG_PATH = "/etc/baoserver/baoserver.toml"
PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.dirname(PACKAGE_DIR)
DEFAULT_RULES_PATH = os.path.join(PACKAGE_DIR, "config", "rules.json")
DEFAULT_PORTS_PATH = os.path.join(PACKAGE_DIR, "config", "ports.json")
DEFAULT_MEDIA_DIR = os.path.join(REPO_ROOT, "work", "replica", "media")


def parse_host_port(spec: str, default_host: str = "0.0.0.0") -> tuple[str, int]:
    """Parse '[host]:port' or 'port' specification into (host, port)."""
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
    shared_dir: str = ""
    cache_max_unpinned_gb: float = 20.0
    cache_ingest_concurrency: int = 2
    cache_on_play: bool = False
    ffmpeg_bin: str = "ffmpeg"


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
    cold_start_leading_silence_ms: int = 1200
    cold_start_idle_s: float = 3.0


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


DEFAULT_GOOGLE_OAUTH_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/cloud-platform",
    "openid",
    "email",
)


@dataclass
class GoogleOAuthConfig:
    enabled: bool = False
    client_id: str = ""
    client_secret_file: str = ""
    redirect_uri: str = ""
    scopes: list[str] = field(default_factory=lambda: list(DEFAULT_GOOGLE_OAUTH_SCOPES))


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
    uxbr_enabled: bool = False
    uxbr_origin: str = ""
    uxbr_project: str = "/home/user/projects/baobao"
    uxbr_notify_default: bool = True
    uxbr_position: str = "bottom-right"
    uxbr_hotkey: str = "Alt+Shift+F"
    uxbr_daemon: str = ""
    google_oauth: GoogleOAuthConfig = field(default_factory=GoogleOAuthConfig)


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
