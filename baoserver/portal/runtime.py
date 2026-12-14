"""Coordinated portal runtime facade linking SQLite stores with live voice pipeline hooks (A53)."""
from __future__ import annotations

from dataclasses import replace as _dc_replace
import os
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from baoserver.core.config import BaoConfig
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.playback_actor import DevicePlaybackActor
from baoserver.core.playback_event_bus import PlaybackEventBus
from baoserver.edge.mqtt_push import push_tts_to_speaker
from baoserver.portal.agents import AgentStore
from baoserver.portal.alarm_scheduler import AlarmNagScheduler
from baoserver.portal.alarm_tts_cache import AlarmTtsCache
from baoserver.portal.auth import AuthService
from baoserver.portal.box_controls import BoxControlsStore, parse_youtube_alarm_video_id
from baoserver.portal.crypto import ByokCrypto, CredentialStore
from baoserver.portal.db import PortalDatabase, PortalValidationError
from baoserver.portal.devices import DeviceRegistry
from baoserver.portal.history import HistoryStore
from baoserver.portal.mcp_server import McpServer
from baoserver.portal.media_prefs import MediaPrefsStore
from baoserver.portal.mqtt_store import MqttDeviceStore
from baoserver.portal.oauth_google import refresh_vertex_oauth_token
from baoserver.portal.pairing import PairingService
from baoserver.portal.playlists import PlaylistStore
from baoserver.portal.quota import LlmExecutionTarget, QuotaGuard, TtsExecutionTarget
from baoserver.portal.runtime_byok import default_byok_http as _default_byok_http, test_byok_credential
from baoserver.portal.runtime_routing import build_routing_summary
from baoserver.portal.runtime_tts import (
    DEFAULT_TTS_PREVIEW_TEXT,
    get_byok_gemini_tts_provider,
    get_host_tts_provider,
    pcm16_to_audio_response,
    synthesize_byok_gemini_tts,
    synthesize_tts_preview,
)
from baoserver.portal.sessions import SessionStore
from baoserver.portal.settings import EffectiveDevicePolicy, SettingsStore
from baoserver.portal.telemetry import DeviceTelemetry
from baoserver.portal.voice_broker import VoiceBridgeBroker
from baoserver.portal.ytlite_admin import YtliteSettingsStore
from baoserver.portal.ytlite_coordinator import YtliteRuntimeCoordinator
from baoserver.providers.media.media_gc import MediaGarbageCollector
from baoserver.providers.media.media_ingest import MediaIngestWorker
from baoserver.providers.media.shared_store import SharedMediaStore, SharedStoreError, validate_video_id
from baoserver.providers.media.standalone import MediaRouterClient
from baoserver.providers.media.ytlite import YtliteClient
from baoserver.providers.media.ytlite_bridge import YtliteCoreBridge
from baoserver.providers.tts import VertexGeminiTtsProvider

_SESSION_POLICY_TTL_S = 180.0


class PortalRuntime:
    """In-process facade coordinating DB, auth, pairing, BYOK, quota, settings, playlists, history, and telemetry."""

    def __init__(
        self,
        cfg: BaoConfig,
        *,
        db_path: str | None = None,
        master_key: bytes | None = None,
        crypto: ByokCrypto | None = None,
        tts_provider: Any = None,
        tts_http_post: Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]] | None = None,
        byok_http_fn: Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]] | None = None,
        ytlite_client: YtliteClient | None = None,
        ytlite_bridge: YtliteCoreBridge | None = None,
        media_queue: MediaQueueManager | None = None,
        playback_actor: DevicePlaybackActor | None = None,
        playback_event_bus: PlaybackEventBus | None = None,
        shared_media_store: SharedMediaStore | None = None,
        media_ingest: MediaIngestWorker | None = None,
        media_gc: MediaGarbageCollector | None = None,
        alarm_tts_cache: AlarmTtsCache | None = None,
        server_boot_id: str | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.server_boot_id = (server_boot_id or "").strip() or uuid.uuid4().hex[:12]
        self.cfg = cfg
        eff_db_path = db_path or cfg.portal.db_path
        self.db = PortalDatabase(eff_db_path)
        self.auth = AuthService(self.db, default_ytlite_entitled=getattr(cfg.portal, "default_ytlite_entitled", True), log_fn=log_fn)
        self.media_prefs = MediaPrefsStore(self.db, log_fn=log_fn)
        self.playlists = PlaylistStore(self.db, log_fn=log_fn)
        self.sessions = SessionStore(
            self.db,
            ttl_s=cfg.portal.session_ttl_s,
            idle_s=cfg.portal.session_idle_s,
            allow_insecure_http_dev=cfg.portal.allow_insecure_http_dev,
        )
        eff_crypto = crypto
        if eff_crypto is None and master_key is not None:
            eff_crypto = ByokCrypto(master_key)
        elif eff_crypto is None and cfg.portal.master_key_file:
            eff_crypto = ByokCrypto.from_key_file(cfg.portal.master_key_file)
        self.crypto = eff_crypto
        self.registry = DeviceRegistry(self.db, cfg, log_fn=log_fn)
        self.credentials = CredentialStore(self.db, self.crypto, log_fn=log_fn)
        self.pairing = PairingService(
            self.db, self.registry, hmac_key=(self.crypto._master_key if self.crypto is not None else None), log_fn=log_fn
        )
        self.agents = AgentStore(
            self.db,
            self.auth,
            self.sessions,
            hmac_key=(self.crypto._master_key if self.crypto is not None else None),
            log_fn=log_fn,
        )
        self.quota = QuotaGuard(self.registry, self.credentials, cfg, log_fn=log_fn)
        self.settings = SettingsStore(self.db, cfg, registry=self.registry, log_fn=log_fn)
        self.box_controls = BoxControlsStore(self.db, log_fn=log_fn)
        self.mqtt_store = MqttDeviceStore(
            self.db, product_key=cfg.mqtt_broker.product_key, endpoint_host=cfg.mqtt_broker.endpoint_host, log_fn=log_fn
        )
        self.mqtt_broker: Any = None
        self.voice_broker: Any = None
        self.history = HistoryStore(self.db, log_fn=log_fn)
        self.telemetry = DeviceTelemetry(self.db, log_fn=log_fn)
        self.tts_provider = tts_provider
        self._tts_http_post = tts_http_post
        self._byok_http_fn = byok_http_fn or _default_byok_http
        self._fallback_host_tts: Any = None
        self._byok_gemini_tts: VertexGeminiTtsProvider | None = None
        self._lock = threading.Lock()
        self._log_fn = log_fn
        self._stream_err_lock = threading.Lock()
        self._notified_stream_errors: dict[tuple[str, int | str], float] = {}
        self._sid_to_devid: dict[str, tuple[str, float]] = {}
        self._last_active_devid: str | None = None

        eff_yt_client = ytlite_client or MediaRouterClient.from_config(cfg.ytlite, log_fn=log_fn)
        eff_media_queue = media_queue or MediaQueueManager(
            ttl_s=float(cfg.ytlite.queue_ttl_s),
            max_devices=cfg.ytlite.max_queue_devices,
            max_tokens=cfg.ytlite.max_queue_tokens,
        )
        if hasattr(eff_media_queue, "configure_persistence"):
            eff_media_queue.configure_persistence(
                persist_fn=self.playlists.save_playback_state,
                hydration_fn=self.playlists.hydrate_device_queue,
            )
        self.ytlite_client = eff_yt_client
        self.ytlite_bridge = ytlite_bridge or YtliteCoreBridge(
            invidious_url=getattr(cfg.ytlite, "invidious_api_url", "") or None,
            timeout_s=cfg.ytlite.timeout_s,
            log_fn=log_fn,
        )
        self.media_queue = eff_media_queue
        self.playback_event_bus = playback_event_bus or (playback_actor.event_bus if playback_actor is not None else PlaybackEventBus())
        self.playback_actor = playback_actor or DevicePlaybackActor(
            media_queue=eff_media_queue,
            event_bus=self.playback_event_bus,
            persist_fn=self.playlists.save_playback_state,
            hydration_fn=self.playlists.hydrate_actor_state,
        )
        self.playback_event_bus.set_enricher(self._enrich_bus_payload)
        self.ytlite_store = YtliteSettingsStore(
            self.db,
            cfg.ytlite,
            master_key_file=cfg.portal.master_key_file,
            master_key_bytes=(self.crypto._master_key if self.crypto is not None else None),
        )
        self.ytlite_coordinator = YtliteRuntimeCoordinator(
            store=self.ytlite_store,
            client=eff_yt_client,
            media_queue=eff_media_queue,
            owner_lookup_fn=self.resolve_device_owner_info,
            owner_context_fn=self.resolve_device_owner_media_context,
            prefs_lookup_fn=self.get_owner_media_prefs,
            log_fn=log_fn,
        )
        self.ytlite_coordinator.apply_reload()
        media_cfg = getattr(cfg, "media", None)
        self.shared_media_store = shared_media_store or SharedMediaStore(getattr(media_cfg, "shared_dir", ""), log_fn=log_fn)
        if self.shared_media_store.is_configured():
            self.shared_media_store.probe_mount(reason="startup")
        self.media_gc = media_gc or MediaGarbageCollector(
            self.shared_media_store,
            max_unpinned_gb=float(getattr(media_cfg, "cache_max_unpinned_gb", 20.0)),
            pinned_ids_fn=self.collect_pinned_video_ids,
            log_fn=log_fn,
        )
        self.media_ingest = media_ingest or MediaIngestWorker(
            self.shared_media_store,
            bridge=self.ytlite_bridge,
            gc=self.media_gc,
            ffmpeg_bin=str(getattr(media_cfg, "ffmpeg_bin", "ffmpeg") or "ffmpeg"),
            concurrency=int(getattr(media_cfg, "cache_ingest_concurrency", 2) or 2),
            log_fn=log_fn,
        )
        self._gc_stop_fn = (
            self.media_gc.start_periodic_timer(3600.0)
            if self.shared_media_store.is_configured()
            else None
        )
        tts_cache_dir = os.path.join(os.path.dirname(os.path.abspath(eff_db_path)), "alarm_tts") if eff_db_path and eff_db_path != ":memory:" else ""
        self.alarm_tts_cache = alarm_tts_cache or AlarmTtsCache(
            self,
            cache_dir=tts_cache_dir,
            ffmpeg_bin=str(getattr(media_cfg, "ffmpeg_bin", "ffmpeg") or "ffmpeg"),
            log_fn=log_fn,
        )
        self.playlists.configure_shared_cache(store=self.shared_media_store, ingest_worker=self.media_ingest)
        self.box_controls.configure_shared_cache(store=self.shared_media_store, ingest_worker=self.media_ingest, tts_cache=self.alarm_tts_cache)
        self.mcp_server = McpServer(self)
        self.voice_broker = VoiceBridgeBroker(self.db, mcp_server=self.mcp_server, log_fn=log_fn)
        self.alarm_scheduler = AlarmNagScheduler(self, log_fn=log_fn)
        self.alarm_scheduler.start()

    def collect_pinned_video_ids(self) -> set[str]:
        """Collect distinct video IDs referenced by media playlists or YouTube box alarms."""
        pinned: set[str] = set()
        for row in self.db.fetchall("SELECT DISTINCT video_id FROM media_playlist_items WHERE video_id IS NOT NULL AND video_id != ''"):
            try:
                pinned.add(validate_video_id(str(row["video_id"])))
            except SharedStoreError:
                pass
        for row in self.db.fetchall("SELECT DISTINCT ringtone_source FROM box_alarms WHERE ringtone_type = 'youtube' AND ringtone_source != ''"):
            try:
                vid = parse_youtube_alarm_video_id(str(row["ringtone_source"]))
                pinned.add(validate_video_id(vid))
            except Exception:
                pass
        return pinned

    def get_media_cache_status(self) -> dict[str, Any]:
        return self.media_gc.compute_status(inflight_count=self.media_ingest.inflight_count())

    def pin_media_cache_item(
        self,
        video_id: str,
        *,
        title: str | None = None,
        channel_title: str | None = None,
        duration_sec: int | None = None,
    ) -> dict[str, Any]:
        return self.media_ingest.enqueue(
            video_id,
            title=title,
            channel_title=channel_title,
            duration_sec=duration_sec,
            trigger="pin",
        )

    def resolve_device_owner_info(self, device_id: str) -> tuple[str | None, bool, str]:
        """Return (owner_role, legacy_mode, owner_username) for a speaker devid."""
        dev = (device_id or "").strip()
        if not dev:
            return None, False, ""
        row = self.db.fetchone(
            """
            SELECT d.legacy_mode, u.role AS owner_role, COALESCE(u.username, '') AS owner_username
            FROM devices d LEFT JOIN users u ON u.user_id = d.owner_user_id WHERE d.devid = ?
            """,
            (dev,),
        )
        if row is None:
            return None, False, ""
        return (str(row["owner_role"]) if row["owner_role"] else None, bool(row["legacy_mode"]), str(row["owner_username"] or ""))

    def resolve_device_owner_media_context(self, device_id: str) -> dict[str, Any]:
        """Return device ownership, disabled state, and ytlite_entitled status for fail-closed policy (A4)."""
        dev = (device_id or "").strip()
        empty = {
            "devid": dev, "found": False, "legacy_mode": False, "owner_user_id": "",
            "owner_role": None, "owner_username": "", "owner_disabled_at": None, "owner_ytlite_entitled": False,
        }
        if not dev:
            return empty
        row = self.db.fetchone(
            """
            SELECT d.legacy_mode, COALESCE(d.owner_user_id, '') AS owner_user_id, u.role AS owner_role,
                   COALESCE(u.username, '') AS owner_username, u.disabled_at AS owner_disabled_at,
                   COALESCE(u.ytlite_entitled, 1) AS owner_ytlite_entitled
            FROM devices d LEFT JOIN users u ON u.user_id = d.owner_user_id WHERE d.devid = ?
            """,
            (dev,),
        )
        if row is None:
            return empty
        uid = str(row["owner_user_id"] or "")
        return {
            "devid": dev, "found": True, "legacy_mode": bool(row["legacy_mode"]), "owner_user_id": uid,
            "owner_role": str(row["owner_role"]) if row["owner_role"] else None,
            "owner_username": str(row["owner_username"] or ""),
            "owner_disabled_at": row["owner_disabled_at"],
            "owner_ytlite_entitled": bool(int(row["owner_ytlite_entitled"])) if (uid and row["owner_role"]) else False,
        }

    def get_owner_media_prefs(self, user_id: str) -> dict[str, Any]:
        return self.media_prefs.list_preferences(user_id)

    def resolve_ytlite_turn_policy(self, device_id: str, *, for_auto_next: bool = False) -> Any:
        return self.ytlite_coordinator.evaluate_device_policy(device_id, for_auto_next=for_auto_next)

    def resolve_llm_ytlite_policy(self, request: Any) -> Any:
        dev_id = str(getattr(getattr(request, "device", None), "id", "") or "")
        return self.ytlite_coordinator.evaluate_device_policy(dev_id, for_auto_next=False)

    def hydrate_device_queue(self, device_id: str) -> dict[str, Any] | None:
        return self.playlists.hydrate_device_queue(device_id)

    def sync_playback_status(self, device_id: str, status_payload: dict[str, Any]) -> dict[str, Any] | None:
        """Route playback status report through SSOT `DevicePlaybackActor` (atomic RAM + SQLite + SSE)."""
        dev = (device_id or "").strip()
        if not dev or not isinstance(status_payload, dict):
            return None
        is_update = bool(status_payload.get("is_update_status"))
        debounce = (
            bool(status_payload.get("debounce"))
            if "debounce" in status_payload
            else (status_payload.get("action") is not None and not is_update)
        )
        return self.playback_actor.reconcile_box_status(
            dev,
            status_payload,
            is_update_status=is_update,
            debounce=debounce,
        )

    def set_device_play_mode(self, device_id: str, play_mode: str) -> dict[str, Any] | None:
        """Update active queue and persisted playback state for `device_id`."""
        dev = (device_id or "").strip()
        if not dev:
            return None
        return self.playback_actor.set_play_mode(dev, play_mode, source="play_mode")

    def _device_mqtt_summary(self, devid: str) -> dict[str, Any]:
        broker = getattr(self, "mqtt_broker", None)
        online = bool(broker.is_device_online(devid)) if broker is not None else False
        sub_fn = getattr(broker, "is_device_subscribed", None)
        subscribed = bool(online and (sub_fn(devid) if callable(sub_fn) else True))
        ctrl = self.mqtt_store.get_control_state(devid)
        return {
            "online": online,
            "subscribed": subscribed,
            "volume": ctrl.get("volume"),
            "mic_muted": bool(ctrl.get("mic_muted", False)),
            "bluetooth_connected": ctrl.get("bluetooth_connected"),
            "bluetooth_status": ctrl.get("bluetooth_status"),
        }

    def _enrich_playback_snapshot(self, devid: str, raw_snap: Mapping[str, Any]) -> dict[str, Any]:
        pb = dict(raw_snap)
        pb.setdefault("devid", devid)
        pb["server_boot_id"] = self.server_boot_id
        vb = getattr(self, "voice_broker", None)
        if vb is not None and "voice_agent_bound" not in pb:
            try:
                lease = vb.get_active_lease(devid)
            except Exception:
                lease = None
            pb["voice_agent_bound"] = lease is not None
            pb["voice_agent_name"] = str((lease or {}).get("display_name") or "")
        return pb

    def _enrich_bus_payload(self, devid: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if isinstance(payload, Mapping) and "playback" in payload and "server_boot_id" in payload:
            return dict(payload)
        return self.build_playback_envelope(devid, snap=payload)

    def build_playback_envelope(
        self,
        devid: str,
        snap: Mapping[str, Any] | None = None,
        *,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Build unified SSE/REST envelope with boot ID, monotonic seq, MQTT state, and active nags."""
        clean_dev = (devid or "").strip()
        raw_snap = snap if snap is not None else self.playback_actor.get_snapshot(clean_dev, hydrate=True)
        pb = self._enrich_playback_snapshot(clean_dev, raw_snap)
        sched = getattr(self, "alarm_scheduler", None)
        active_nags: list[dict[str, Any]] = []
        if sched is not None and clean_dev:
            try:
                active_nags = sched.list_active_nags(devid=clean_dev, user_id=user_id)
            except Exception:
                active_nags = []
        return {
            "type": "snapshot",
            "devid": clean_dev,
            "server_boot_id": self.server_boot_id,
            "state_seq": int(pb.get("state_seq") or 0),
            "epoch_id": int(pb.get("epoch_id") or 0),
            "playback": pb,
            "mqtt": self._device_mqtt_summary(clean_dev),
            "active_nags": active_nags,
        }

    def publish_device_bus_snapshot(self, devid: str, *, source: str | None = "telemetry") -> dict[str, Any] | None:
        """Emit an updated monotonic SSE snapshot after non-actor MQTT or nag state changes."""
        clean_dev = (devid or "").strip()
        if not clean_dev:
            return None
        return self.playback_actor.publish_state_ping(clean_dev, source=source)

    def before_turn(self, *, device_id: str, sid: str = "") -> EffectiveDevicePolicy:
        """Ensure device registration and resolve EffectiveDevicePolicy."""
        self.registry.register_or_touch(device_id, touch_turn=True)
        policy = self.settings.resolve_effective(device_id, ensure_device_row=False)
        now = time.monotonic()
        with self._lock:
            self._last_active_devid = policy.devid
            if sid:
                self._sid_to_devid[sid] = (policy.devid, now + _SESSION_POLICY_TTL_S)
            if len(self._sid_to_devid) > 256:
                for k in [k for k, (_, exp) in self._sid_to_devid.items() if exp <= now]:
                    self._sid_to_devid.pop(k, None)
        return policy

    def _bind_oauth_refresh(self, target: Any) -> Any:
        if getattr(target, "mode", "") != "slot_vertex_oauth" or not getattr(target, "owner_user_id", None) or not getattr(target, "slot_id", None):
            return target
        uid, sid = str(target.owner_user_id), str(target.slot_id)
        return _dc_replace(
            target,
            oauth_refresh_fn=lambda force=False: refresh_vertex_oauth_token(self, user_id=uid, slot_id=sid, force=force).access_token,
        )

    def resolve_llm_execution(self, device_id: str, *, policy: EffectiveDevicePolicy | None = None) -> LlmExecutionTarget:
        pref = policy.llm_provider if (policy is not None and policy.llm_provider in ("gemini_ai_studio", "openai", "openai_compat")) else None
        llm_slot_id = getattr(policy, "llm_slot_id", None) if policy is not None else None
        target = self.quota.resolve_box_execution(device_id, llm_slot_id=llm_slot_id, preferred_provider_id=pref)
        return self._bind_oauth_refresh(target)

    def resolve_policy_for_device(self, device_id: str) -> EffectiveDevicePolicy:
        return self.settings.resolve_effective(device_id, ensure_device_row=False)

    def _resolve_devid_for_tts(self, *, form: dict[str, Any] | None = None) -> str:
        f = form or {}
        devid = str(f.get("deviceid") or f.get("devid") or "").strip()
        if not devid:
            sn = str(f.get("sn") or "").strip()
            now = time.monotonic()
            with self._lock:
                if sn and sn in self._sid_to_devid and self._sid_to_devid[sn][1] > now:
                    devid = self._sid_to_devid[sn][0]
                if not devid and self._last_active_devid:
                    devid = self._last_active_devid
        return devid or self.cfg.device.default_id

    def resolve_tts_overrides(self, *, form: dict[str, Any] | None = None) -> tuple[str | None, float | None]:
        policy = self.settings.resolve_effective(self._resolve_devid_for_tts(form=form), ensure_device_row=False)
        return policy.tts_voice, policy.tts_speed

    def resolve_tts_execution(self, *, form: dict[str, Any] | None = None) -> tuple[EffectiveDevicePolicy, TtsExecutionTarget]:
        devid = self._resolve_devid_for_tts(form=form)
        policy = self.settings.resolve_effective(devid, ensure_device_row=False)
        target = self.quota.resolve_tts_target(devid, requested_provider=policy.tts_provider, tts_slot_id=policy.tts_slot_id)
        return policy, self._bind_oauth_refresh(target)

    def _get_byok_gemini_tts_provider(self) -> VertexGeminiTtsProvider:
        return get_byok_gemini_tts_provider(self)

    def _get_host_tts_provider(self) -> Any:
        return get_host_tts_provider(self)

    def synthesize_byok_gemini_tts(self, chunk_text: str, params: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        return synthesize_byok_gemini_tts(self, chunk_text, params)

    def synthesize_tts_preview(self, **kwargs: Any) -> tuple[bytes, str, dict[str, Any]]:
        return synthesize_tts_preview(self, **kwargs)

    def get_routing_summary(self, *, user_id: str, devid: str) -> dict[str, Any]:
        return build_routing_summary(self, user_id=user_id, devid=devid)

    def test_byok_credential(self, **kwargs: Any) -> dict[str, Any]:
        return test_byok_credential(self, **kwargs)

    def record_business_heartbeat(self, *, device_id: str) -> None:
        self.registry.register_or_touch(device_id, touch_turn=False)
        self.telemetry.record_heartbeat(devid=device_id)

    def record_turn_result(
        self,
        *,
        policy: EffectiveDevicePolicy,
        turn_id: str | None,
        sid: str,
        transcript: str,
        reply_text: str,
        domain: str = "",
        intent: str = "",
        tool_calls: list[Any] | None = None,
        stt_ms: int = 0,
        llm_ms: int = 0,
        tts_ms: int = 0,
        total_ms: int = 0,
        is_error: bool = False,
        error_code: str | None = None,
    ) -> None:
        """Update per-device telemetry and save conversation turn if save_history is enabled."""
        self.telemetry.record_turn_event(devid=policy.devid, total_ms=total_ms, is_error=is_error, error_code=error_code)
        if not is_error and transcript:
            self.history.record_turn(
                turn_id=turn_id, user_id=policy.owner_user_id, owner_user_id=policy.owner_user_id,
                devid=policy.devid, sid=sid, transcript=transcript, reply_text=reply_text,
                domain=domain, intent=intent, tool_calls=tool_calls,
                stt_ms=stt_ms, llm_ms=llm_ms, tts_ms=tts_ms, total_ms=total_ms, save_history=policy.save_history,
            )

    def set_mqtt_broker(self, broker: Any) -> None:
        self.mqtt_broker = broker

    def handle_stream_error(self, ev: Mapping[str, Any]) -> bool:
        """Send at most one TTS failure notice per (devid, epoch_id) when streaming fails unrecoverably."""
        devid = str(ev.get("devid") or "").strip()
        broker = getattr(self, "mqtt_broker", None)
        if not devid or broker is None or not bool(getattr(broker, "is_device_online", lambda _d: False)(devid)):
            return False
        sub_fn = getattr(broker, "is_device_subscribed", None)
        if callable(sub_fn) and not sub_fn(devid):
            return False
        raw_ep = ev.get("epoch_id")
        ep_val: int | None = int(raw_ep) if raw_ep is not None else None
        actor = getattr(self, "playback_actor", None)
        if actor is not None:
            snap = actor.get_snapshot(devid, hydrate=False)
            if str(snap.get("media_state") or "") != "error":
                return False
            if ep_val is not None and int(snap.get("epoch_id") or 0) != ep_val + 1:
                return False
        dedup_key: tuple[str, int | str] = (devid, ep_val if ep_val is not None else str(ev.get("token") or ev.get("video_id") or ""))
        now_m = time.monotonic()
        with self._stream_err_lock:
            prev_ts = self._notified_stream_errors.get(dedup_key)
            if prev_ts is not None and (ep_val is not None or (now_m - prev_ts) < 30.0):
                return False
            if len(self._notified_stream_errors) >= 512:
                self._notified_stream_errors.clear()
            self._notified_stream_errors[dedup_key] = now_m
        try:
            push_tts_to_speaker(broker, devid, "抱歉，這首歌曲目前無法串流播放，請稍後再試或改點其他歌曲。", source_kind="stream_error")
            return True
        except Exception:
            return False

    def close(self) -> None:
        if getattr(self, "_gc_stop_fn", None) is not None:
            try:
                self._gc_stop_fn()
            except Exception:
                pass
        if getattr(self, "media_ingest", None) is not None:
            try:
                self.media_ingest.shutdown(wait=False)
            except Exception:
                pass
        if getattr(self, "alarm_scheduler", None) is not None:
            try:
                self.alarm_scheduler.close()
            except Exception:
                pass
        if getattr(self, "alarm_tts_cache", None) is not None:
            try:
                self.alarm_tts_cache.close()
            except Exception:
                pass
        if getattr(self, "ytlite_bridge", None) is not None:
            try:
                self.ytlite_bridge.close()
            except Exception:
                pass
        if getattr(self, "mcp_server", None) is not None:
            try:
                self.mcp_server.close()
            except Exception:
                pass
        if getattr(self, "playback_actor", None) is not None:
            try:
                self.playback_actor.shutdown()
            except Exception:
                pass
        if self.mqtt_broker is not None:
            try:
                self.mqtt_broker.close()
            except Exception:
                pass
        self.db.close()


__all__ = ["DEFAULT_TTS_PREVIEW_TEXT", "PortalRuntime", "pcm16_to_audio_response"]
