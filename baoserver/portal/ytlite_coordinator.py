"""Thread-safe ytlite hot-reload coordinator, telemetry tracker, and rate-limited probe executor (A3/A4/A5)."""
from __future__ import annotations

import inspect
import threading
import time
from typing import Any, Callable

from baoserver.agent.ytlite_tool import (
    YTLITE_DISABLED_SPOKEN,
    YTLITE_MEMBER_DENIED_SPOKEN,
    YtliteTurnPolicy,
)
from baoserver.core.config import ConfigError
from baoserver.core.media_queue import MediaQueueManager
from baoserver.portal.crypto import MasterKeyError
from baoserver.portal.db import PortalRateLimitError, utc_now_iso
from baoserver.portal.ytlite_admin import EffectiveYtliteConfig, YtliteSettingsStore, scrub_payload
from baoserver.providers.media.ytlite import YtliteClient, YtliteError


class YtliteRuntimeCoordinator:
    """Thread-safe coordinator binding YtliteSettingsStore to live client, queue, proxy, and policy (A3/A4/A5)."""

    def __init__(
        self,
        *,
        store: YtliteSettingsStore,
        client: YtliteClient | Any,
        media_queue: MediaQueueManager,
        owner_lookup_fn: Callable[[str], tuple[str | None, bool, str]] | None = None,
        owner_context_fn: Callable[[str], dict[str, Any]] | None = None,
        prefs_lookup_fn: Callable[[str], dict[str, Any]] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
        mono_clock: Callable[[], float] | None = None,
    ) -> None:
        self.store = store
        self.client = client
        self.media_queue = media_queue
        self._owner_lookup_fn = owner_lookup_fn
        self._owner_context_fn = owner_context_fn
        self._prefs_lookup_fn = prefs_lookup_fn
        self._log_fn = log_fn
        self._mono = mono_clock or time.monotonic
        self._lock = threading.RLock()
        self._effective: EffectiveYtliteConfig = self.store.resolve()
        self._probe_timestamps: list[float] = []
        self._counters: dict[str, int] = {
            "searches_ok": 0,
            "searches_err": 0,
            "streams_ok": 0,
            "streams_err": 0,
            "denials_member": 0,
            "denials_disabled": 0,
        }
        self._last_search: dict[str, Any] | None = None
        self._last_stream: dict[str, Any] | None = None

    def _emit_log(self, event: dict[str, Any]) -> None:
        if self._log_fn is None:
            return
        try:
            clean = scrub_payload(event, self.store.collect_active_secrets())
            if isinstance(clean, dict):
                self._log_fn(clean)
        except Exception:
            pass

    def _token_resolver(self) -> Callable[[], str]:
        def _resolve() -> str:
            try:
                return self.store.resolve_active_token()
            except MasterKeyError as exc:
                raise YtliteError("token_decrypt_error", str(exc), http_status=500) from exc
            except ConfigError as exc:
                raise YtliteError("token_missing", str(exc), http_status=503) from exc

        return _resolve

    def effective(self) -> EffectiveYtliteConfig:
        with self._lock:
            return self._effective

    def is_enabled(self) -> bool:
        with self._lock:
            return bool(self._effective.enabled)

    def public_base_url(self) -> str:
        with self._lock:
            return self._effective.public_base_url

    def apply_reload(self) -> EffectiveYtliteConfig:
        eff = self.store.resolve()
        with self._lock:
            self._effective = eff
            cfg_kwargs: dict[str, Any] = {
                "enabled": eff.enabled,
                "base_url": eff.base_url,
                "timeout_s": eff.timeout_s,
                "search_limit": eff.search_limit,
                "skip_live": eff.skip_live,
                "min_duration_s": eff.min_duration_s,
                "max_duration_s": eff.max_duration_s,
                "token_file": eff.token_file,
                "token_resolver": self._token_resolver(),
            }
            extra = {
                "engine_mode": eff.engine_mode,
                "invidious_api_url": eff.invidious_api_url,
                "deno_bin": eff.deno_bin,
                "ytdlp_cache_ttl_s": eff.ytdlp_cache_ttl_s,
                "rss_cache_ttl_s": eff.rss_cache_ttl_s,
                "rss_timeout_s": eff.rss_timeout_s,
            }
            try:
                params = inspect.signature(self.client.configure_runtime).parameters
                accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                for k, v in extra.items():
                    if accepts_kw or k in params:
                        cfg_kwargs[k] = v
            except (TypeError, ValueError):
                pass
            self.client.configure_runtime(**cfg_kwargs)
            self.media_queue.update_limits(
                ttl_s=float(eff.queue_ttl_s),
                max_devices=eff.max_queue_devices,
                max_tokens=eff.max_queue_tokens,
            )
            return eff

    def update_and_reload(self, *, actor_user_id: str, payload: dict[str, Any]) -> EffectiveYtliteConfig:
        self.store.update(actor_user_id=actor_user_id, payload=payload)
        eff = self.apply_reload()
        self._emit_log(
            {
                "kind": "portal.ytlite.config_updated",
                "actor_user_id": actor_user_id,
                "enabled": eff.enabled,
                "engine_mode": eff.engine_mode,
                "member_access": eff.member_access,
                "token_mode": eff.token_mode,
                "overridden_fields": list(eff.overridden_fields),
            }
        )
        return eff

    def reset_and_reload(self, *, actor_user_id: str) -> EffectiveYtliteConfig:
        self.store.reset(actor_user_id=actor_user_id)
        eff = self.apply_reload()
        self._emit_log(
            {
                "kind": "portal.ytlite.config_reset",
                "actor_user_id": actor_user_id,
                "engine_mode": eff.engine_mode,
                "reverted_to_toml": True,
            }
        )
        return eff

    def record_search(self, ok: bool, latency_ms: int, result_count: int = 0, error_code: str | None = None) -> None:
        now_iso = utc_now_iso()
        with self._lock:
            self._counters["searches_ok" if ok else "searches_err"] += 1
            self._last_search = {
                "at": now_iso,
                "ok": bool(ok),
                "latency_ms": int(latency_ms),
                "result_count": int(result_count),
                "error_code": error_code,
            }

    def record_stream(self, ok: bool, http_status: int, video_id: str, error_code: str | None = None) -> None:
        now_iso = utc_now_iso()
        with self._lock:
            self._counters["streams_ok" if ok else "streams_err"] += 1
            self._last_stream = {
                "at": now_iso,
                "ok": bool(ok),
                "http_status": int(http_status),
                "video_id": str(video_id or ""),
                "error_code": error_code,
            }

    def record_denial(self, reason: str) -> None:
        with self._lock:
            if reason == "disabled":
                self._counters["denials_disabled"] += 1
            else:
                self._counters["denials_member"] += 1
        self._emit_log({"kind": "ytlite.voice.denied", "reason": reason})

    def _resolve_owner_ctx(self, device_id: str) -> dict[str, Any]:
        if self._owner_context_fn is not None and device_id:
            return dict(self._owner_context_fn(device_id) or {})
        if self._owner_lookup_fn is not None and device_id:
            owner_role, legacy_mode, uname = self._owner_lookup_fn(device_id)
            return {
                "devid": device_id,
                "found": bool(legacy_mode or owner_role is not None),
                "legacy_mode": bool(legacy_mode),
                "owner_user_id": "",
                "owner_role": owner_role,
                "owner_username": uname,
                "owner_disabled_at": None,
                "owner_ytlite_entitled": bool(legacy_mode or (owner_role or "").lower() == "owner"),
            }
        return {
            "devid": device_id,
            "found": False,
            "legacy_mode": False,
            "owner_user_id": "",
            "owner_role": None,
            "owner_username": "",
            "owner_disabled_at": None,
            "owner_ytlite_entitled": False,
        }

    def _load_owner_prefs(self, owner_user_id: str) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
        if not owner_user_id or self._prefs_lookup_fn is None:
            return (), (), ()
        try:
            prefs = self._prefs_lookup_fn(owner_user_id) or {}
        except Exception:
            return (), (), ()
        return (
            tuple(prefs.get("channels") or ()),
            tuple(prefs.get("topics") or ()),
            tuple(prefs.get("blocks") or ()),
        )

    def evaluate_device_policy(self, device_id: str, *, for_auto_next: bool = False) -> YtliteTurnPolicy:
        eff = self.effective()
        if not eff.enabled:
            return YtliteTurnPolicy(
                enabled=False,
                access_allowed=False,
                refusal_text=YTLITE_DISABLED_SPOKEN,
                public_base_url=eff.public_base_url,
                announce_track_title=eff.announce_track_title,
                denial_reason="disabled",
            )
        if for_auto_next and not eff.auto_next_enabled:
            return YtliteTurnPolicy(
                enabled=True,
                access_allowed=False,
                refusal_text="",
                public_base_url=eff.public_base_url,
                announce_track_title=eff.announce_track_title,
                denial_reason="auto_next_disabled",
            )

        ctx = self._resolve_owner_ctx(device_id)
        owner_uid = str(ctx.get("owner_user_id") or "")
        owner_role = ctx.get("owner_role")
        legacy_mode = bool(ctx.get("legacy_mode"))
        disabled_at = ctx.get("owner_disabled_at")
        ytlite_entitled = bool(ctx.get("owner_ytlite_entitled", False))

        denial_reason = ""
        if eff.member_access == "unified_membership":
            if not owner_uid or owner_role is None:
                allowed = False
                denial_reason = "member_unbound"
            elif disabled_at is not None:
                allowed = False
                denial_reason = "member_user_disabled"
            elif not ytlite_entitled:
                allowed = False
                denial_reason = "member_entitlement_denied"
            else:
                allowed = True
        elif eff.member_access == "all_users":
            if owner_uid and disabled_at is not None:
                allowed = False
                denial_reason = "member_user_disabled"
            else:
                allowed = True
        else:
            # owner_only (fail-closed if bound owner is disabled)
            if owner_uid and disabled_at is not None:
                allowed = False
                denial_reason = "member_user_disabled"
            else:
                allowed = bool(legacy_mode or str(owner_role or "").lower() == "owner")
                denial_reason = "" if allowed else "member_owner_only"

        if not allowed:
            return YtliteTurnPolicy(
                enabled=True,
                access_allowed=False,
                refusal_text=YTLITE_MEMBER_DENIED_SPOKEN,
                public_base_url=eff.public_base_url,
                announce_track_title=eff.announce_track_title,
                denial_reason=denial_reason,
                policy_source=eff.member_access,
                owner_user_id=owner_uid,
            )

        fav_ch, fav_tp, blocks = self._load_owner_prefs(owner_uid)
        return YtliteTurnPolicy(
            enabled=True,
            access_allowed=True,
            refusal_text="",
            public_base_url=eff.public_base_url,
            announce_track_title=eff.announce_track_title,
            denial_reason="",
            policy_source=eff.member_access,
            owner_user_id=owner_uid,
            favorite_channels=fav_ch,
            favorite_topics=fav_tp,
            blocked_rules=blocks,
        )

    def _collect_runtime_health(self, eff: EffectiveYtliteConfig) -> tuple[dict[str, Any], dict[str, Any]]:
        st = getattr(self.client, "standalone", self.client)
        yt_ver = "unknown"
        yt_ok = False
        try:
            import yt_dlp  # type: ignore

            yt_ver = str(getattr(getattr(yt_dlp, "version", None), "__version__", "") or "installed")
            yt_ok = True
        except Exception:
            yt_ver = "missing"
            yt_ok = False

        deno_ok = False
        deno_ver = "unknown"
        if hasattr(st, "check_deno_binary"):
            try:
                deno_ok, deno_ver = st.check_deno_binary()
            except Exception:
                deno_ok, deno_ver = False, "error"

        cache_tel: dict[str, Any] = {}
        if hasattr(self.client, "telemetry_snapshot"):
            try:
                snap = self.client.telemetry_snapshot()
                if isinstance(snap, dict):
                    cache_tel = dict(snap)
            except Exception:
                cache_tel = {}

        health = {
            "engine_mode": eff.engine_mode,
            "yt_dlp_available": yt_ok,
            "yt_dlp_version": yt_ver,
            "deno_configured": bool(str(eff.deno_bin or "").strip()),
            "deno_ok": bool(deno_ok),
            "deno_version": str(deno_ver or ""),
            "invidious_configured": bool(eff.invidious_api_url),
        }
        return health, cache_tel

    def _consume_probe_slot(self, rpm: int) -> None:
        now = self._mono()
        cutoff = now - 60.0
        with self._lock:
            self._probe_timestamps = [ts for ts in self._probe_timestamps if ts > cutoff]
            if len(self._probe_timestamps) >= max(1, int(rpm)):
                oldest = self._probe_timestamps[0]
                retry_after = max(1, int(round((oldest + 60.0) - now + 0.5)))
                raise PortalRateLimitError(
                    "PORTAL_RATE_LIMITED",
                    f"ytlite probe rate limit exceeded ({rpm}/min)",
                    retry_after=retry_after,
                )
            self._probe_timestamps.append(now)

    def run_probe(
        self,
        *,
        actor_user_id: str,
        query: str = "理財達人秀",
        check_stream: bool = True,
        rss_channel_id: str = "",
    ) -> dict[str, Any]:
        eff = self.effective()
        self._consume_probe_slot(eff.probe_rate_limit_rpm)
        clean_q = (query or "").strip() or "理財達人秀"
        clean_rss_cid = (rss_channel_id or "").strip()
        secrets_list = self.store.collect_active_secrets()

        t0 = self._mono()
        ok = False
        http_status = 0
        result_count = 0
        top_tracks: list[dict[str, Any]] = []
        stream_probe: dict[str, Any] | None = None
        rss_probe: dict[str, Any] | None = None
        error_code: str | None = None
        error_message: str | None = None

        try:
            if eff.engine_mode == "external_ytlite":
                self.store.resolve_active_token()
            tracks = self.client.search(clean_q, limit=eff.search_limit)
            http_status = 200
            result_count = len(tracks)
            for tr in tracks[:3]:
                top_tracks.append(
                    {
                        "video_id": tr.video_id,
                        "title": tr.title,
                        "author": tr.author,
                        "length_seconds": tr.length_seconds,
                        "live_now": tr.live_now,
                    }
                )
            ok = True
            if check_stream and tracks:
                try:
                    stream_probe = self.client.probe_stream_head(tracks[0].video_id)
                    sp_status = int(stream_probe.get("http_status") or stream_probe.get("status") or 0)
                    if sp_status not in (200, 206):
                        ok = False
                        error_code = f"stream_http_{sp_status}"
                        error_message = f"stream HEAD returned HTTP {sp_status}"
                except YtliteError as sexc:
                    ok = False
                    error_code = sexc.code
                    error_message = str(scrub_payload(sexc.message, secrets_list))
                    stream_probe = {
                        "checked": True,
                        "video_id": tracks[0].video_id,
                        "http_status": sexc.http_status or 502,
                        "error_code": sexc.code,
                        "error_message": error_message,
                    }
            if clean_rss_cid and callable(getattr(self.client, "fetch_channel_videos", None)):
                t_rss = self._mono()
                try:
                    rss_items = self.client.fetch_channel_videos(clean_rss_cid, limit=3)
                    rss_ms = int(round(max(0.0, (self._mono() - t_rss) * 1000.0)))
                    rss_probe = {
                        "ok": True,
                        "channel_id": clean_rss_cid,
                        "latency_ms": rss_ms,
                        "entry_count": len(rss_items),
                        "error_code": None,
                    }
                except YtliteError as rexc:
                    rss_ms = int(round(max(0.0, (self._mono() - t_rss) * 1000.0)))
                    rss_probe = {
                        "ok": False,
                        "channel_id": clean_rss_cid,
                        "latency_ms": rss_ms,
                        "entry_count": 0,
                        "error_code": rexc.code,
                    }
        except MasterKeyError:
            raise
        except ConfigError as exc:
            ok = False
            http_status = 503
            error_code = "token_missing"
            error_message = str(scrub_payload(str(exc), secrets_list))
        except YtliteError as exc:
            ok = False
            http_status = exc.http_status or 502
            error_code = exc.code
            error_message = str(scrub_payload(exc.message, secrets_list))
        except Exception as exc:
            ok = False
            http_status = 502
            error_code = "probe_error"
            error_message = str(scrub_payload(f"{type(exc).__name__}: {exc}", secrets_list))

        runtime_health, cache_tel = self._collect_runtime_health(eff)
        latency_ms = int(round(max(0.0, (self._mono() - t0) * 1000.0)))
        result = scrub_payload(
            {
                "ok": ok,
                "engine_mode": eff.engine_mode,
                "query": clean_q,
                "http_status": http_status,
                "latency_ms": latency_ms,
                "result_count": result_count,
                "top_tracks": top_tracks,
                "stream_probe": stream_probe,
                "rss_probe": rss_probe,
                "runtime_health": runtime_health,
                "cache_telemetry": cache_tel,
                "error_code": error_code,
                "error_message": error_message,
            },
            secrets_list,
        )
        self.store.record_audit(
            actor_user_id=actor_user_id,
            action="probe_run",
            summary={
                "engine_mode": eff.engine_mode,
                "query": clean_q,
                "ok": ok,
                "http_status": http_status,
                "latency_ms": latency_ms,
                "result_count": result_count,
                "stream_checked": bool(check_stream and result_count > 0),
                "rss_latency_ms": (rss_probe or {}).get("latency_ms"),
                "error_code": error_code,
            },
            secrets_to_redact=secrets_list,
        )
        self._emit_log(
            {
                "kind": "portal.ytlite.probe",
                "actor_user_id": actor_user_id,
                "engine_mode": eff.engine_mode,
                "query": clean_q,
                "ok": ok,
                "yt_dlp_version": runtime_health["yt_dlp_version"],
                "deno_ok": runtime_health["deno_ok"],
                "rss_latency_ms": (rss_probe or {}).get("latency_ms"),
                "resolve_latency_ms": cache_tel.get("last_resolve_latency_ms"),
                "http_status": http_status,
                "latency_ms": latency_ms,
                "result_count": result_count,
                "error_code": error_code,
            }
        )
        return result

    def get_status(self) -> dict[str, Any]:
        eff = self.effective()
        q_list = self.media_queue.list_queues()
        if self._owner_lookup_fn is not None:
            for q in q_list:
                _, _, uname = self._owner_lookup_fn(str(q.get("devid") or ""))
                q["owner_username"] = uname
        else:
            for q in q_list:
                q["owner_username"] = ""
        q_stats = self.media_queue.stats()
        runtime_health, cache_tel = self._collect_runtime_health(eff)
        with self._lock:
            return {
                "engine_mode": eff.engine_mode,
                "invidious_api_url": eff.invidious_api_url,
                "deno_configured": bool(str(eff.deno_bin or "").strip()),
                "runtime_health": runtime_health,
                "cache_telemetry": cache_tel,
                "counters": dict(self._counters),
                "last_search": dict(self._last_search) if self._last_search else None,
                "last_stream": dict(self._last_stream) if self._last_stream else None,
                "active_queues": q_stats["active_queues"],
                "active_tokens": q_stats["active_tokens"],
                "queues": q_list,
                "freshness_at": utc_now_iso(),
            }

    def clear_device_queue(self, *, actor_user_id: str, devid: str) -> dict[str, Any]:
        res = self.media_queue.clear_device(devid)
        q_stats = self.media_queue.stats()
        self.store.record_audit(
            actor_user_id=actor_user_id,
            action="queue_clear_device",
            summary={
                "devid": devid,
                "cleared": bool(res["cleared"]),
                "cleared_tokens": int(res["cleared_tokens"]),
            },
        )
        self._emit_log(
            {
                "kind": "portal.ytlite.queue_cleared",
                "actor_user_id": actor_user_id,
                "devid_or_all": devid,
                "cleared_queues": int(res["cleared_queues"]),
                "cleared_tokens": int(res["cleared_tokens"]),
            }
        )
        return {
            "cleared": bool(res["cleared"]),
            "devid": devid,
            "cleared_tokens": int(res["cleared_tokens"]),
            "active_queues": q_stats["active_queues"],
            "active_tokens": q_stats["active_tokens"],
        }

    def clear_all_queues(self, *, actor_user_id: str) -> dict[str, Any]:
        res = self.media_queue.clear_all()
        q_stats = self.media_queue.stats()
        self.store.record_audit(
            actor_user_id=actor_user_id,
            action="queue_clear_all",
            summary={
                "cleared_queues": int(res["cleared_queues"]),
                "cleared_tokens": int(res["cleared_tokens"]),
            },
        )
        self._emit_log(
            {
                "kind": "portal.ytlite.queue_cleared",
                "actor_user_id": actor_user_id,
                "devid_or_all": "all",
                "cleared_queues": int(res["cleared_queues"]),
                "cleared_tokens": int(res["cleared_tokens"]),
            }
        )
        return {
            "cleared_queues": int(res["cleared_queues"]),
            "cleared_tokens": int(res["cleared_tokens"]),
            "active_queues": q_stats["active_queues"],
            "active_tokens": q_stats["active_tokens"],
        }


__all__ = ["YtliteRuntimeCoordinator"]
