"""TOML parsing, multi-tenant host key guards, and BaoConfig population."""
from __future__ import annotations

import ipaddress
import os
import tomllib
from typing import Any, Mapping, Sequence

from baoserver.core.config_schema import (
    BaoConfig,
    DEFAULT_CONFIG_PATH,
    DEFAULT_GOOGLE_OAUTH_SCOPES,
    normalize_uxbr_origin,
    normalize_uxbr_position,
)
from baoserver.core.config_secrets import ConfigError, resolve_config_path, validate_runtime_secrets


def _find_forbidden_host_tenant_keys(data: dict[str, Any]) -> list[str]:
    """Return dotted host config keys containing tenant/box credentials."""
    checks = (
        ("cmsgw", ("base_url", "client_id", "ed25519_key_file", "token_file", "pinned_account_id")),
        ("gcp", ("sa_file", "project")),
        ("tts", ("gcp_sa_file", "project")),
    )
    bad: list[str] = []
    for sec_name, keys in checks:
        sec = data.get(sec_name)
        if isinstance(sec, dict):
            for k in keys:
                val = sec.get(k)
                if val is not None and str(val).strip():
                    bad.append(f"{sec_name}.{k}")
    return bad


def extract_legacy_host_slot(
    config_path: str | None = None,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read legacy host [cmsgw]/[gcp]/[tts] sections for one-shot vault migration only."""
    if data is None:
        path = os.path.abspath(os.path.expanduser(config_path or os.environ.get("BAOSERVER_CONFIG") or DEFAULT_CONFIG_PATH))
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
    for sec, key in ((csec, "ed25519_key_file"), (csec, "token_file"), (gsec, "sa_file"), (tsec, "gcp_sa_file")):
        if sec.get(key):
            sec[key] = resolve_config_path(base_dir, str(sec[key]))
    return {"cmsgw": csec, "gcp": gsec, "tts": tsec}


def _apply_section(
    sec: Mapping[str, Any],
    target: Any,
    base_dir: str,
    *,
    strs: Sequence[str] = (),
    strip_strs: Sequence[str] = (),
    ints: Sequence[str] = (),
    floats: Sequence[str] = (),
    bools: Sequence[str] = (),
    paths: Sequence[str] = (),
) -> None:
    for k in strs:
        if sec.get(k):
            setattr(target, k, str(sec[k]).strip())
    for k in strip_strs:
        if k in sec and sec[k] is not None:
            setattr(target, k, str(sec[k]).strip())
    for k in ints:
        if k in sec and sec[k] is not None:
            setattr(target, k, int(sec[k]))
    for k in floats:
        if k in sec and sec[k] is not None:
            setattr(target, k, float(sec[k]))
    for k in bools:
        if k in sec and sec[k] is not None:
            setattr(target, k, bool(sec[k]))
    for k in paths:
        if sec.get(k):
            setattr(target, k, resolve_config_path(base_dir, str(sec[k])))


def _check_range(name: str, val: int | float, low: int | float | None, high: int | float | None) -> None:
    if (low is not None and val < low) or (high is not None and val > high):
        raise ConfigError(f"invalid {name}: {val}")


def _populate_sections(cfg: BaoConfig, data: dict[str, Any], base_dir: str) -> None:
    lsec = data.get("listen") or {}
    _apply_section(lsec, cfg.listen, base_dir, strip_strs=("mode", "mux", "bind"), ints=("base_port",))
    if cfg.listen.mode not in ("mux", "direct", "roles"):
        raise ConfigError(f"invalid listen.mode: {cfg.listen.mode!r}")
    if "direct" in lsec:
        cfg.listen.direct = [str(x).strip() for x in lsec["direct"]]
    if "h2_sni" in lsec:
        cfg.listen.h2_sni = [str(x).strip().lower() for x in lsec["h2_sni"]]

    _apply_section(data.get("tls") or {}, cfg.tls, base_dir, paths=("cert_file", "key_file"))
    msec = data.get("media") or {}
    _apply_section(
        msec, cfg.media, base_dir,
        strs=("host", "ffmpeg_bin"),
        ints=("cache_ingest_concurrency",),
        floats=("cache_max_unpinned_gb",),
        bools=("cache_on_play",),
        paths=("dir",),
    )
    if "shared_dir" in msec and msec["shared_dir"] is not None:
        raw_shared = str(msec["shared_dir"]).strip()
        cfg.media.shared_dir = resolve_config_path(base_dir, raw_shared) if raw_shared else ""
    if "ffmpeg_bin" in msec and msec["ffmpeg_bin"] is not None:
        cfg.media.ffmpeg_bin = str(msec["ffmpeg_bin"]).strip() or "ffmpeg"
    _check_range("media.cache_max_unpinned_gb", cfg.media.cache_max_unpinned_gb, 0.0, None)
    _check_range("media.cache_ingest_concurrency", cfg.media.cache_ingest_concurrency, 1, 8)
    _apply_section(
        data.get("device") or {}, cfg.device, base_dir,
        strs=("default_id", "locale"),
        ints=("final_time_out_ms", "send_margin_ms", "max_history_turns"),
        floats=("late_ttl_s", "late_capture_timeout_s"),
    )

    csec = data.get("cmsgw") or {}
    _apply_section(
        csec, cfg.cmsgw, base_dir,
        strs=("client_id", "auth_mode", "endpoint_template", "pinned_account_id"),
        strip_strs=("base_url",), ints=("max_response_bytes",), floats=("timeout_s",),
        paths=("ed25519_key_file", "token_file"),
    )
    cfg.cmsgw.auth_mode = cfg.cmsgw.auth_mode.lower()
    if cfg.cmsgw.auth_mode not in ("ed25519", "bearer"):
        raise ConfigError(f"invalid cmsgw.auth_mode: {cfg.cmsgw.auth_mode!r}")

    wsec = data.get("weather") or {}
    for wk in ("api_key_file", "key_file"):
        if wk in wsec and wsec[wk] is not None:
            raw_wkey = str(wsec[wk]).strip()
            cfg.weather.api_key_file = resolve_config_path(base_dir, raw_wkey) if raw_wkey else ""
            break
    _apply_section(wsec, cfg.weather, base_dir, floats=("cache_ttl_s", "timeout_s"))

    gsec = data.get("gcp") or {}
    _apply_section(gsec, cfg.gcp, base_dir, strs=("project", "location"), paths=("sa_file",))
    if not gsec.get("location") and gsec.get("region"):
        cfg.gcp.location = str(gsec["region"]).strip()

    _apply_section(
        data.get("stt") or {}, cfg.stt, base_dir,
        strs=("provider",), bools=("canned_fallback",), paths=("model_dir", "python_bin"),
    )

    ttssec = data.get("tts") or {}
    _apply_section(
        ttssec, cfg.tts, base_dir,
        strs=("provider", "transport", "project", "location", "model", "voice"),
        ints=(
            "cache_max_entries", "cache_max_chars", "chunk_max_chars",
            "first_chunk_max_chars", "single_chunk_max_chars", "cold_start_leading_silence_ms",
        ),
        floats=("speed", "timeout_s", "chunk_late_s", "session_ttl_s", "cold_start_idle_s"),
        bools=("cache_enabled", "header_per_chunk"),
        paths=("model_dir", "python_bin", "gcp_sa_file"),
    )
    if (env_pad := os.environ.get("BAOSERVER_TTS_COLD_START_PAD_MS", "").strip()):
        try:
            cfg.tts.cold_start_leading_silence_ms = int(env_pad)
        except ValueError as exc:
            raise ConfigError(f"invalid BAOSERVER_TTS_COLD_START_PAD_MS: {env_pad!r}") from exc
    if (env_idle := os.environ.get("BAOSERVER_TTS_COLD_START_IDLE_S", "").strip()):
        try:
            cfg.tts.cold_start_idle_s = float(env_idle)
        except ValueError as exc:
            raise ConfigError(f"invalid BAOSERVER_TTS_COLD_START_IDLE_S: {env_idle!r}") from exc
    _check_range("tts.cold_start_leading_silence_ms", cfg.tts.cold_start_leading_silence_ms, 0, 10000)
    _check_range("tts.cold_start_idle_s", cfg.tts.cold_start_idle_s, 0.0, 3600.0)
    cfg.tts.transport = cfg.tts.transport.lower()
    if cfg.tts.transport not in ("cmsgw_relay", "vertex_sa"):
        raise ConfigError(f"invalid tts.transport: {cfg.tts.transport!r}")
    if not ttssec.get("location") and ttssec.get("region"):
        cfg.tts.location = str(ttssec["region"]).strip()
    _apply_section(
        data.get("tts_local_runtime") or {}, cfg.tts, base_dir,
        strs=("provider",), floats=("speed",), paths=("model_dir", "python_bin"),
    )

    asec = data.get("agent") or {}
    _apply_section(
        asec, cfg.agent, base_dir,
        strs=("adapter", "hook_url"),
        ints=("deadline_ms", "session_idle_s", "turn_max_entries"),
        floats=("turn_ttl_s",), paths=("rules_file",),
    )
    if "echo_prefix" in asec and asec["echo_prefix"] is not None:
        cfg.agent.echo_prefix = str(asec["echo_prefix"])

    llm_sec: dict[str, Any] = {}
    if isinstance(asec.get("llm_direct"), dict):
        llm_sec.update(asec["llm_direct"])
    if isinstance(data.get("llm_direct"), dict):
        llm_sec.update(data["llm_direct"])
    openai_sec = asec.get("llm_openai") if isinstance(asec.get("llm_openai"), dict) else {}
    _apply_section(
        llm_sec, cfg.llm_direct, base_dir,
        strs=("api", "model", "location", "openai_base_url", "openai_model"),
        strip_strs=("thinking_level",),
        ints=("max_tool_rounds", "thinking_budget"), floats=("timeout_s",),
        bools=("fast_path_rules",), paths=("openai_api_key_file",),
    )
    cfg.llm_direct.api = cfg.llm_direct.api.lower()
    if "system_prompt" in llm_sec and llm_sec["system_prompt"] is not None:
        cfg.llm_direct.system_prompt = str(llm_sec["system_prompt"])
    if not llm_sec.get("openai_base_url") and openai_sec.get("base_url"):
        cfg.llm_direct.openai_base_url = str(openai_sec["base_url"]).strip()
    if not llm_sec.get("openai_api_key_file") and openai_sec.get("key_file"):
        cfg.llm_direct.openai_api_key_file = resolve_config_path(base_dir, str(openai_sec["key_file"]))
    if not llm_sec.get("openai_model") and openai_sec.get("model"):
        cfg.llm_direct.openai_model = str(openai_sec["model"]).strip()

    logsec = data.get("log") or {}
    if "dir" in logsec:
        cfg.log.dir = resolve_config_path(base_dir, str(logsec["dir"])) if logsec["dir"] else ""
    _apply_section(logsec, cfg.log, base_dir, bools=("scrub", "transcripts"), paths=("file", "raw_dir"))

    _apply_section(
        data.get("health") or {}, cfg.health, base_dir,
        strs=("bind",), ints=("port", "probe_interval_s", "probe_max_age_s", "cert_warn_days"),
        bools=("enabled",),
    )
    _populate_portal_mqtt_ytlite(cfg, data, base_dir)


def _populate_portal_mqtt_ytlite(cfg: BaoConfig, data: dict[str, Any], base_dir: str) -> None:
    psec = data.get("portal") or {}
    _apply_section(
        psec, cfg.portal, base_dir,
        strs=("bind",), ints=("port", "session_ttl_s", "session_idle_s"),
        bools=("enabled", "allow_insecure_http_dev", "legacy_single_device", "default_ytlite_entitled"),
        paths=("db_path", "tls_cert_file", "tls_key_file", "master_key_file"),
    )
    _check_range("portal.port", cfg.portal.port, 1, 65535)
    cfg.portal.session_ttl_s = max(60, cfg.portal.session_ttl_s)
    cfg.portal.session_idle_s = max(60, cfg.portal.session_idle_s)
    if "public_base_url" in psec and psec["public_base_url"] is not None:
        cfg.portal.public_base_url = str(psec["public_base_url"]).strip().rstrip("/")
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
    gosec = psec.get("google_oauth")
    if isinstance(gosec, dict):
        _apply_section(
            gosec,
            cfg.portal.google_oauth,
            base_dir,
            strip_strs=("client_id", "redirect_uri"),
            bools=("enabled",),
            paths=("client_secret_file",),
        )
        raw_redir = cfg.portal.google_oauth.redirect_uri
        if raw_redir and not (raw_redir.startswith("https://") or raw_redir.startswith("http://")):
            raise ConfigError(f"invalid portal.google_oauth.redirect_uri: {raw_redir!r}")
        if "scopes" in gosec and gosec["scopes"] is not None:
            raw_scopes = gosec["scopes"]
            if not isinstance(raw_scopes, list):
                raise ConfigError("portal.google_oauth.scopes must be a list of strings")
            parsed_scopes = [str(s or "").strip() for s in raw_scopes if str(s or "").strip()]
            cfg.portal.google_oauth.scopes = parsed_scopes or list(DEFAULT_GOOGLE_OAUTH_SCOPES)

    usec = data.get("uxbr") or {}
    if isinstance(usec, dict):
        if "enabled" in usec and usec["enabled"] is not None:
            cfg.portal.uxbr_enabled = bool(usec["enabled"])
        for uk, pk in (("origin", "uxbr_origin"), ("project", "uxbr_project"), ("position", "uxbr_position"), ("hotkey", "uxbr_hotkey"), ("daemon", "uxbr_daemon")):
            if uk in usec and usec[uk] is not None:
                setattr(cfg.portal, pk, str(usec[uk]).strip())
        if "notify_default" in usec and usec["notify_default"] is not None:
            cfg.portal.uxbr_notify_default = bool(usec["notify_default"])
    _apply_section(
        psec, cfg.portal, base_dir,
        strip_strs=("uxbr_origin", "uxbr_project", "uxbr_position", "uxbr_hotkey", "uxbr_daemon"),
        bools=("uxbr_enabled", "uxbr_notify_default"),
    )
    if (env_en := os.environ.get("BAOSERVER_UXBR_ENABLED")) is not None and env_en.strip():
        cfg.portal.uxbr_enabled = env_en.strip().lower() in ("1", "true", "yes", "on")
    if (env_or := os.environ.get("BAOSERVER_UXBR_ORIGIN")) is not None:
        cfg.portal.uxbr_origin = env_or.strip()
    if (env_pr := os.environ.get("BAOSERVER_UXBR_PROJECT")) is not None:
        cfg.portal.uxbr_project = env_pr.strip()
    if (env_nd := os.environ.get("BAOSERVER_UXBR_NOTIFY_DEFAULT")) is not None and env_nd.strip():
        cfg.portal.uxbr_notify_default = env_nd.strip().lower() in ("1", "true", "yes", "on")
    if (env_po := os.environ.get("BAOSERVER_UXBR_POSITION")) is not None and env_po.strip():
        cfg.portal.uxbr_position = env_po.strip()
    if (env_hk := os.environ.get("BAOSERVER_UXBR_HOTKEY")) is not None:
        cfg.portal.uxbr_hotkey = env_hk.strip()
    if (env_dm := os.environ.get("BAOSERVER_UXBR_DAEMON")) is not None:
        cfg.portal.uxbr_daemon = env_dm.strip()
    cfg.portal.uxbr_origin = normalize_uxbr_origin(cfg.portal.uxbr_origin)
    cfg.portal.uxbr_daemon = normalize_uxbr_origin(cfg.portal.uxbr_daemon)
    cfg.portal.uxbr_position = normalize_uxbr_position(cfg.portal.uxbr_position)

    _apply_section(
        data.get("mqtt_broker") or {}, cfg.mqtt_broker, base_dir,
        strs=("bind", "product_key"), strip_strs=("endpoint_host",),
        ints=("port", "keepalive_s"), bools=("enabled",), paths=("tls_cert_file", "tls_key_file"),
    )
    _check_range("mqtt_broker.port", cfg.mqtt_broker.port, 1, 65535)
    cfg.mqtt_broker.keepalive_s = max(10, cfg.mqtt_broker.keepalive_s)

    ysec = data.get("ytlite") or {}
    _apply_section(
        ysec, cfg.ytlite, base_dir,
        ints=("ytdlp_cache_ttl_s", "rss_cache_ttl_s", "search_limit", "queue_ttl_s", "min_duration_s", "max_duration_s", "probe_rate_limit_rpm", "max_queue_devices", "max_queue_tokens"),
        floats=("rss_timeout_s", "timeout_s"),
        bools=("enabled", "skip_live", "auto_next_enabled", "announce_track_title"),
    )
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
        cfg.ytlite.token_file = resolve_config_path(base_dir, raw_ytok) if raw_ytok else ""
    if "public_base_url" in ysec and ysec["public_base_url"] is not None:
        cfg.ytlite.public_base_url = str(ysec["public_base_url"]).strip().rstrip("/")
    if "deno_bin" in ysec and ysec["deno_bin"] is not None:
        cfg.ytlite.deno_bin = str(ysec["deno_bin"]).strip() or "/usr/local/bin/deno"
    if "member_access" in ysec and ysec["member_access"] is not None:
        raw_access = str(ysec["member_access"]).strip().lower()
        if raw_access not in ("owner_only", "all_users", "unified_membership"):
            raise ConfigError(f"invalid ytlite.member_access: {raw_access}")
        cfg.ytlite.member_access = raw_access
    for name, val, lo, hi in (
        ("ytlite.ytdlp_cache_ttl_s", cfg.ytlite.ytdlp_cache_ttl_s, 1, 3600),
        ("ytlite.rss_cache_ttl_s", cfg.ytlite.rss_cache_ttl_s, 60, 3600),
        ("ytlite.rss_timeout_s", cfg.ytlite.rss_timeout_s, 1.0, 15.0),
        ("ytlite.search_limit", cfg.ytlite.search_limit, 1, None),
        ("ytlite.queue_ttl_s", cfg.ytlite.queue_ttl_s, 1, None),
        ("ytlite.min_duration_s", cfg.ytlite.min_duration_s, 0, 86400),
        ("ytlite.max_duration_s", cfg.ytlite.max_duration_s, 0, 86400),
        ("ytlite.probe_rate_limit_rpm", cfg.ytlite.probe_rate_limit_rpm, 1, 60),
        ("ytlite.max_queue_devices", cfg.ytlite.max_queue_devices, 8, 1024),
        ("ytlite.max_queue_tokens", cfg.ytlite.max_queue_tokens, 64, 16384),
    ):
        _check_range(name, val, lo, hi)
    if cfg.ytlite.timeout_s <= 0:
        raise ConfigError(f"invalid ytlite.timeout_s: {cfg.ytlite.timeout_s}")
    if cfg.ytlite.max_duration_s > 0 and cfg.ytlite.min_duration_s > cfg.ytlite.max_duration_s:
        raise ConfigError(
            f"invalid ytlite duration range: min_duration_s ({cfg.ytlite.min_duration_s}) > max_duration_s ({cfg.ytlite.max_duration_s})"
        )


def load_config(
    config_path: str | None = None,
    *,
    require_config: bool = True,
    strict_multi_tenant: bool | None = None,
) -> BaoConfig:
    """Load TOML config and validate/load companion secrets."""
    path = os.path.abspath(os.path.expanduser(config_path or os.environ.get("BAOSERVER_CONFIG") or DEFAULT_CONFIG_PATH))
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

    _populate_sections(cfg, data, base_dir)
    validate_runtime_secrets(cfg, data, base_dir)
    return cfg
