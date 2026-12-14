"""LlmDirectAgent facade: Vertex Gemini (cmsgw Mode A) + OpenAI-compatible agent adapter (A42)."""
from __future__ import annotations

from datetime import datetime
import threading
from typing import Any, Callable

from baoserver.agent.base import AgentError, BaseAgent, RulesAgent
from baoserver.agent.hook import RuleTableHook
from baoserver.agent.llm_gemini import (
    get_or_create_vertex_client,
    handle_gemini_ai_studio_turn,
    handle_vertex_turn,
    run_gemini_generate,
)
from baoserver.agent.llm_openai import (
    call_openai_chat,
    handle_openai_turn,
    load_openai_key,
    resolve_openai_endpoint_url,
)
from baoserver.agent.llm_prompts import (
    ADJUST_VOLUME_DECLARATION,
    ALLOWED_APIS,
    ALLOWED_VERTEX_LLM_MODELS,
    BLUETOOTH_CONTROL_DECLARATION,
    DEFAULT_SYSTEM_PROMPT,
    DEFAULT_SYSTEM_PROMPT_BASE,
    DEFAULT_SYSTEM_PROMPT_NO_WEATHER,
    END_CONVERSATION_DECLARATION,
    FORBIDDEN_VERTEX_LLM_MODELS,
    MEDIA_CONTROL_DECLARATION,
    OPENAI_TOOL_DEFINITIONS,
    OpenAiPostFn,
    PLAY_AUDIO_PROGRAM_DECLARATION,
    SET_MUTE_DECLARATION,
    SET_VOLUME_DECLARATION,
    TAIPEI_TZ,
    VERTEX_FUNCTION_DECLARATIONS,
    YTLITE_PROMPT_INSTRUCTION,
    _ALLOWED_THINKING_LEVELS,
    _clean_spoken_text,
    _default_openai_post,
    _default_taipei_now,
    _format_taipei_clock_context,
    _parse_int_Strict,
    _tool_call_to_command,
    extract_vertex_parts,
    match_taipei_time_fast_path,
)
from baoserver.agent.llm_slot_dispatch import (
    dispatch_slot_cmsgw_relay,
    dispatch_slot_gcp_vertex,
    dispatch_slot_vertex_oauth,
    probe_llm_direct_agent,
    try_voice_bridge_turn,
)
from baoserver.agent.tools.weather import (
    CwaWeatherTool,
    DEFAULT_WEATHER_KEY_FILE,
    GET_WEATHER_DECLARATION,
    WeatherToolError,
)
from baoserver.agent.ytlite_tool import (
    YtliteTurnPolicy,
    execute_play_audio_program,
    format_media_prefs_prompt_hint,
    match_play_mode_fast_path,
    resolve_turn_ytlite_policy,
)
from baoserver.core.config import DEFAULT_RULES_PATH
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.turns import TurnReply, TurnRequest
from baoserver.providers.media.ytlite import YtliteClient
from baoserver.providers.vertex_transport import (
    ALLOWED_LOCATIONS,
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_CMSGW_TOKEN_FILE,
    DEFAULT_ED25519_KEY_FILE,
    DEFAULT_ENDPOINT_TEMPLATE,
    DEFAULT_MAX_RESPONSE_BYTES,
    PINNED_GCP_PROJECT,
    VertexGenerateContentClient,
)


class LlmDirectAgent(BaseAgent):
    """Vertex Gemini (`cmsgw_relay`) + secondary OpenAI agent adapter with server-side tools (D-11..D-13)."""

    name = "llm_direct"

    def __init__(
        self,
        *,
        api: str = "vertex",
        model: str = "gemini-3-flash-preview",
        location: str = "global",
        project: str = PINNED_GCP_PROJECT,
        system_prompt: str = "",
        max_tool_rounds: int = 1,
        timeout_s: float = 30.0,
        fast_path_rules: bool = False,
        thinking_level: str = "",
        thinking_budget: int | None = None,
        now_fn: Callable[[], datetime] | None = None,
        cmsgw_base_url: str = "",
        cmsgw_client_id: str = DEFAULT_CLIENT_ID,
        cmsgw_auth_mode: str = DEFAULT_AUTH_MODE,
        cmsgw_ed25519_key_file: str = DEFAULT_ED25519_KEY_FILE,
        cmsgw_token_file: str = DEFAULT_CMSGW_TOKEN_FILE,
        cmsgw_endpoint_template: str = DEFAULT_ENDPOINT_TEMPLATE,
        cmsgw_max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        vertex_client: VertexGenerateContentClient | None = None,
        weather_tool: CwaWeatherTool | None = None,
        weather_key_file: str | None = DEFAULT_WEATHER_KEY_FILE,
        weather_cache_ttl_s: float = 900.0,
        weather_timeout_s: float = 8.0,
        openai_base_url: str = "",
        openai_api_key_file: str = "/etc/baoserver/llm.key",
        openai_model: str = "",
        openai_http_post: OpenAiPostFn | None = None,
        gemini_http_post: OpenAiPostFn | None = None,
        rules_engine: RuleTableHook | None = None,
        rules_path: str = DEFAULT_RULES_PATH,
        media_base: str = "",
        ytlite_client: YtliteClient | None = None,
        media_queue: MediaQueueManager | None = None,
        ytlite_public_base_url: str = "http://192.168.50.12",
        ytlite_policy_fn: Callable[[TurnRequest], Any] | None = None,
        ytlite_filter_tracks_fn: Callable[..., Any] | None = None,
        ytlite_playlist_provider_fn: Callable[..., Any] | None = None,
        ytlite_play_mode_fn: Callable[[str, str], Any] | None = None,
        ytlite_search_telemetry_fn: Callable[..., None] | None = None,
        ytlite_denial_telemetry_fn: Callable[[str], None] | None = None,
        ytlite_record_history_fn: Callable[..., Any] | None = None,
        ytlite_log_fn: Callable[[dict[str, Any]], None] | None = None,
        playback_actor: Any = None,
        strict_multi_tenant: bool = False,
        voice_bridge: Any = None,
    ):
        norm_api = (api or "").strip().lower()
        if norm_api not in ALLOWED_APIS:
            raise AgentError("invalid_config", f"unsupported llm_direct.api {api!r}; expected one of {ALLOWED_APIS}", adapter=self.name)
        self.api, self.model = norm_api, (model or "").strip() or "gemini-3-flash-preview"
        self.location, self.project = (location or "").strip() or "global", (project or "").strip() or PINNED_GCP_PROJECT
        self.system_prompt = (system_prompt or "").strip()
        self.max_tool_rounds = max(0, int(max_tool_rounds))
        if float(timeout_s) <= 0:
            raise AgentError("invalid_config", f"timeout_s must be > 0, got {timeout_s}", adapter=self.name)
        self.timeout_s, self.fast_path_rules = float(timeout_s), bool(fast_path_rules)
        self._now_fn = now_fn or _default_taipei_now

        norm_level = (thinking_level or "").strip().upper()
        if norm_level in ("OFF", "NONE", "DEFAULT"):
            self.thinking_level = ""
        elif norm_level:
            if norm_level not in _ALLOWED_THINKING_LEVELS:
                raise AgentError("invalid_config", f"unsupported llm_direct.thinking_level {thinking_level!r}; expected one of {sorted(_ALLOWED_THINKING_LEVELS)}", adapter=self.name)
            self.thinking_level = norm_level
        elif self.api == "vertex" and self.model == "gemini-3-flash-preview" and thinking_budget is None:
            self.thinking_level = "MINIMAL"
        else:
            self.thinking_level = ""

        if thinking_budget is not None:
            tb = int(thinking_budget)
            if tb < 0:
                raise AgentError("invalid_config", f"thinking_budget must be >= 0, got {thinking_budget}", adapter=self.name)
            self.thinking_budget: int | None = tb
        else:
            self.thinking_budget = None

        if self.api == "vertex":
            if self.project != PINNED_GCP_PROJECT:
                raise AgentError("project_not_pinned", f"GCP project must remain pinned to {PINNED_GCP_PROJECT!r} (got {self.project!r})", adapter=self.name)
            if self.model in FORBIDDEN_VERTEX_LLM_MODELS:
                raise AgentError("forbidden_model", f"model {self.model!r} is forbidden for llm_direct (D-13)", adapter=self.name)
            if self.model not in ALLOWED_VERTEX_LLM_MODELS:
                raise AgentError("unsupported_model", f"model {self.model!r} is not supported for llm_direct; expected one of {ALLOWED_VERTEX_LLM_MODELS}", adapter=self.name)
            if self.location not in ALLOWED_LOCATIONS:
                raise AgentError("unsupported_location", f"location {self.location!r} is not supported; expected one of {ALLOWED_LOCATIONS}", adapter=self.name)

        self.cmsgw_base_url = (cmsgw_base_url or "").strip()
        self.cmsgw_client_id = (cmsgw_client_id or "").strip() or DEFAULT_CLIENT_ID
        self.cmsgw_auth_mode = (cmsgw_auth_mode or "").strip().lower() or DEFAULT_AUTH_MODE
        self.cmsgw_ed25519_key_file = (cmsgw_ed25519_key_file or "").strip() or DEFAULT_ED25519_KEY_FILE
        self.cmsgw_token_file = (cmsgw_token_file or "").strip() or DEFAULT_CMSGW_TOKEN_FILE
        self.cmsgw_endpoint_template = (cmsgw_endpoint_template or DEFAULT_ENDPOINT_TEMPLATE).strip()
        self.cmsgw_max_response_bytes = int(cmsgw_max_response_bytes)
        self._vertex_client = vertex_client

        self._weather_tool = weather_tool
        if weather_tool is not None:
            self.weather_key_file, self.weather_enabled = weather_tool.key_file, True
        elif weather_key_file is None or not str(weather_key_file).strip():
            self.weather_key_file, self.weather_enabled = "", False
        else:
            self.weather_key_file, self.weather_enabled = str(weather_key_file).strip(), True
        if not self.system_prompt:
            self.system_prompt = DEFAULT_SYSTEM_PROMPT if self.weather_enabled else DEFAULT_SYSTEM_PROMPT_NO_WEATHER
        self.weather_cache_ttl_s, self.weather_timeout_s = float(weather_cache_ttl_s), float(weather_timeout_s)

        self.openai_base_url = (openai_base_url or "").strip().rstrip("/")
        self.openai_api_key_file = (openai_api_key_file or "").strip()
        self.openai_model = (openai_model or "").strip() or self.model
        self._openai_http_post = openai_http_post or _default_openai_post
        self._gemini_http_post = gemini_http_post or openai_http_post or _default_openai_post
        self._openai_key_lock, self._cached_openai_key, self._cached_openai_stat = threading.Lock(), None, None

        self.rules_agent = RulesAgent(rules_engine=rules_engine, rules_path=rules_path, media_base=media_base)
        self._ytlite_client, self._media_queue = ytlite_client, media_queue
        self.ytlite_public_base_url = (ytlite_public_base_url or "http://192.168.50.12").strip().rstrip("/")
        self.ytlite_enabled = ytlite_client is not None and media_queue is not None
        self._ytlite_policy_fn, self._ytlite_search_telemetry_fn = ytlite_policy_fn, ytlite_search_telemetry_fn
        self._ytlite_filter_tracks_fn = ytlite_filter_tracks_fn
        self._ytlite_playlist_provider_fn = ytlite_playlist_provider_fn
        self._ytlite_play_mode_fn = ytlite_play_mode_fn
        self._ytlite_denial_telemetry_fn, self._ytlite_log_fn = ytlite_denial_telemetry_fn, ytlite_log_fn
        self._ytlite_record_history_fn = ytlite_record_history_fn
        self._playback_actor = playback_actor
        self.strict_multi_tenant = bool(strict_multi_tenant)
        self._voice_bridge = voice_bridge

    def set_voice_bridge(self, voice_bridge: Any) -> None:
        """Attach runtime VoiceBridgePort (from main.py composition root)."""
        self._voice_bridge = voice_bridge

    def set_ytlite_runtime(
        self,
        *,
        policy_fn: Callable[[TurnRequest], Any] | None = None,
        filter_tracks_fn: Callable[..., Any] | None = None,
        playlist_provider_fn: Callable[..., Any] | None = None,
        play_mode_fn: Callable[[str, str], Any] | None = None,
        search_telemetry_fn: Callable[..., None] | None = None,
        denial_telemetry_fn: Callable[[str], None] | None = None,
        record_history_fn: Callable[..., Any] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
        playback_actor: Any = None,
    ) -> None:
        self._ytlite_policy_fn = policy_fn
        if filter_tracks_fn is not None:
            self._ytlite_filter_tracks_fn = filter_tracks_fn
        if playlist_provider_fn is not None:
            self._ytlite_playlist_provider_fn = playlist_provider_fn
        if play_mode_fn is not None:
            self._ytlite_play_mode_fn = play_mode_fn
        self._ytlite_search_telemetry_fn = search_telemetry_fn
        self._ytlite_denial_telemetry_fn = denial_telemetry_fn
        if record_history_fn is not None:
            self._ytlite_record_history_fn = record_history_fn
        if log_fn is not None:
            self._ytlite_log_fn = log_fn
        if playback_actor is not None:
            self._playback_actor = playback_actor

    @property
    def rules_engine(self) -> RuleTableHook:
        return self.rules_agent.rules_engine

    @property
    def t(self) -> dict[str, Any]:
        return self.rules_agent.t

    def _get_vertex_client(self) -> VertexGenerateContentClient:
        return get_or_create_vertex_client(self)

    def _get_weather_tool(self) -> CwaWeatherTool:
        if self._weather_tool is not None:
            return self._weather_tool
        try:
            self._weather_tool = CwaWeatherTool(key_file=self.weather_key_file, cache_ttl_s=self.weather_cache_ttl_s, timeout_s=self.weather_timeout_s)
        except WeatherToolError as e:
            raise AgentError(f"weather_{e.code}", str(e), adapter=self.name) from e
        return self._weather_tool

    def _execute_get_weather(self, args: dict[str, Any], *, default_county: str = "") -> dict[str, Any]:
        if not self.weather_enabled:
            raise AgentError("weather_disabled", "get_weather is disabled (weather.api_key_file not configured)", adapter=self.name)
        location = str(args.get("location") or default_county or "").strip()
        if not location:
            raise AgentError("invalid_tool_args", "get_weather requires non-empty location", adapter=self.name)
        raw_offset = args.get("day_offset", 0)
        day_offset = _parse_int_Strict(raw_offset)
        if day_offset is None:
            raise AgentError("invalid_tool_args", f"get_weather day_offset must be integer, got {raw_offset!r}", adapter=self.name)
        try:
            return self._get_weather_tool().get_weather(location, day_offset).to_dict()
        except WeatherToolError as e:
            raise AgentError(f"weather_{e.code}", str(e), adapter=self.name) from e

    def _turn_ytlite_policy(self, request: TurnRequest | None = None) -> YtliteTurnPolicy:
        static_en = bool(self.ytlite_enabled and self._ytlite_client is not None and self._media_queue is not None and self._ytlite_client.is_enabled())
        return resolve_turn_ytlite_policy(
            request, policy_fn=self._ytlite_policy_fn, playlist_provider_fn=self._ytlite_playlist_provider_fn,
            static_enabled=static_en, static_public_base_url=self.ytlite_public_base_url,
        )

    def _execute_play_audio_program(self, args: dict[str, Any], *, device_id: str, request: TurnRequest | None = None) -> TurnReply:
        cancel_ev = getattr(request, "_cancel_event", None) if request is not None else None
        deadline_mono = getattr(request, "_deadline_monotonic", None) if request is not None else None
        return execute_play_audio_program(
            args, device_id=device_id, policy=self._turn_ytlite_policy(request),
            ytlite_client=self._ytlite_client, media_queue=self._media_queue,
            filter_tracks_fn=self._ytlite_filter_tracks_fn,
            playlist_provider_fn=self._ytlite_playlist_provider_fn,
            play_mode_fn=self._ytlite_play_mode_fn,
            record_search_fn=self._ytlite_search_telemetry_fn, record_denial_fn=self._ytlite_denial_telemetry_fn,
            record_history_fn=self._ytlite_record_history_fn,
            is_cancelled_fn=(lambda: bool(cancel_ev.is_set())) if cancel_ev is not None else None,
            cancel_ev=cancel_ev, deadline_monotonic=deadline_mono, playback_actor=self._playback_actor,
            clean_spoken_fn=_clean_spoken_text, log_fn=self._ytlite_log_fn,
        )

    def _execute_media_control(self, args: dict[str, Any], *, device_id: str, request: TurnRequest | None = None) -> TurnReply | None:
        _tool_call_to_command("media_control", args)
        act = str(args.get("action") or "").strip().lower()
        actor, mq = self._playback_actor, self._media_queue
        if actor is None and mq is None:
            return None
        if act == "pause":
            if actor is not None:
                actor.pause(device_id, source="llm")
            elif mq is not None and mq.has_active_queue(device_id):
                mq.set_play_state(device_id, "paused")
            return None
        if act == "stop":
            if actor is not None:
                actor.stop(device_id, source="llm")
            elif mq is not None and mq.has_active_queue(device_id):
                mq.set_play_state(device_id, "stopped")
            return None
        has_q = bool(actor.get_snapshot(device_id, hydrate=True).get("track_count") if actor is not None else (mq is not None and mq.has_active_queue(device_id)))
        if not has_q:
            return None
        yt_pol = self._turn_ytlite_policy(request)
        pub_base = (yt_pol.public_base_url or self.ytlite_public_base_url or "http://192.168.50.12").strip().rstrip("/")
        if act in ("play", "resume"):
            if actor is not None:
                snap = actor.get_snapshot(device_id, hydrate=True)
                if snap.get("media_state") in ("paused", "interrupted"):
                    actor.resume(device_id, source="llm")
                    return None
                p_res = actor.play(device_id, source="llm")
                if not p_res.committed or p_res.track is None or not p_res.token:
                    return None
                tr, tok, has_next = p_res.track, p_res.token, p_res.has_next
            else:
                snap = mq.snapshot(device_id, hydrate=False)
                if snap.get("play_state") == "paused":
                    mq.set_play_state(device_id, "playing")
                    return None
                tr, tok, has_next = mq.jump_to(device_id, int(snap.get("current_index") or 0))
            spoken = _clean_spoken_text(f"為您播放{tr.title}") if yt_pol.announce_track_title else ""
            hist_sum = f"[已播放：{tr.title}]" if tr.title else "[已播放音訊]"
            return TurnReply(speak_text=spoken, commands=[], session="end_session", audio_url=f"{pub_base}/ainirobot/yt/{tok}.m4a", domain="music", intent="play_audio", has_next=has_next, history_summary=hist_sum)
        if act in ("next", "previous", "prev"):
            if actor is not None:
                p_res = actor.next_track(device_id, auto_next=False, source="llm") if act == "next" else actor.prev_track(device_id, source="llm")
                stepped = (p_res.track, p_res.token, p_res.has_next) if (p_res.committed and p_res.track is not None and p_res.token) else None
            else:
                stepped = mq.next_track(device_id) if act == "next" else mq.prev_track(device_id)
            if stepped is None:
                msg = "已經是最後一首了" if act == "next" else "已經是第一首了"
                return TurnReply(speak_text=msg, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
            tr, tok, has_next = stepped
            spoken = _clean_spoken_text(f"為您播放{tr.title}") if yt_pol.announce_track_title else ""
            hist_sum = f"[已播放：{tr.title}]" if tr.title else "[已播放音訊]"
            return TurnReply(speak_text=spoken, commands=[], session="end_session", audio_url=f"{pub_base}/ainirobot/yt/{tok}.m4a", domain="music", intent="play_audio", has_next=has_next, history_summary=hist_sum)
        return None

    def _resolve_turn_policy(self, request: TurnRequest) -> Any:
        return getattr(request, "_runtime_policy", None)

    def _build_system_prompt(self, request: TurnRequest) -> str:
        policy = self._resolve_turn_policy(request)
        base_prompt = self.system_prompt
        if policy is not None and isinstance(getattr(policy, "system_prompt", None), str) and policy.system_prompt.strip():
            base_prompt = policy.system_prompt.strip()
        parts = [base_prompt]
        yt_pol = self._turn_ytlite_policy(request)
        if yt_pol.is_permitted:
            if "play_audio_program" not in base_prompt:
                parts.append(YTLITE_PROMPT_INSTRUCTION)
            prefs_hint = format_media_prefs_prompt_hint(yt_pol)
            if prefs_hint:
                parts.append(prefs_hint)
        parts.append(_format_taipei_clock_context(self._now_fn()))
        if policy is not None and getattr(policy, "default_county", ""):
            parts.append(f"預設查詢天氣縣市：{policy.default_county}（若使用者未指定縣市，請使用此縣市）")
        if request.device.locale:
            parts.append(f"語系：{request.device.locale}")
        return "\n".join(parts)

    def _vertex_generation_config(self) -> dict[str, Any] | None:
        if self.thinking_level:
            return {"thinkingConfig": {"thinkingLevel": self.thinking_level}}
        if self.thinking_budget is not None:
            return {"thinkingConfig": {"thinkingBudget": self.thinking_budget}}
        return None

    def handle_business(self, business_intent: str) -> TurnReply:
        return self.rules_agent.handle_business(business_intent)

    def _extract_vertex_parts(self, resp: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
        return extract_vertex_parts(resp, adapter=self.name)

    def _vertex_function_declarations(self, request: TurnRequest | None = None) -> list[dict[str, Any]]:
        decls = list(VERTEX_FUNCTION_DECLARATIONS) if self.weather_enabled else [d for d in VERTEX_FUNCTION_DECLARATIONS if d.get("name") != "get_weather"]
        if self._turn_ytlite_policy(request).is_permitted:
            decls.append(PLAY_AUDIO_PROGRAM_DECLARATION)
        return decls

    def _openai_tool_definitions(self, request: TurnRequest | None = None) -> list[dict[str, Any]]:
        if self.weather_enabled and not self._turn_ytlite_policy(request).is_permitted:
            return OPENAI_TOOL_DEFINITIONS
        return [{"type": "function", "function": d} for d in self._vertex_function_declarations(request)]

    def _handle_vertex(self, request: TurnRequest) -> TurnReply:
        return handle_vertex_turn(self, request)

    def _handle_gemini_ai_studio(self, request: TurnRequest, *, api_key: str, base_url: str = "", default_model: str = "") -> TurnReply:
        return handle_gemini_ai_studio_turn(self, request, api_key=api_key, base_url=base_url, default_model=default_model)

    def _run_gemini_generate(self, request: TurnRequest, *, generate_fn: Callable[[dict[str, Any]], dict[str, Any]]) -> TurnReply:
        return run_gemini_generate(self, request, generate_fn=generate_fn)

    def _load_openai_key(self) -> str:
        return load_openai_key(self)

    def _openai_endpoint_url(self, base_url_override: str | None = None) -> str:
        return resolve_openai_endpoint_url(base_url_override if base_url_override is not None else self.openai_base_url, adapter=self.name)

    def _call_openai(self, url: str, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        return call_openai_chat(self, url, key, payload)

    def _handle_openai(self, request: TurnRequest, *, api_key_override: str | None = None, base_url_override: str | None = None, default_model: str = "") -> TurnReply:
        return handle_openai_turn(self, request, api_key_override=api_key_override, base_url_override=base_url_override, default_model=default_model)

    def handle(self, request: TurnRequest) -> TurnReply:
        if self.fast_path_rules:
            matched = self.rules_agent.match_rules_only(request.transcript.text)
            if matched is not None:
                return matched
            time_reply = match_taipei_time_fast_path(request.transcript.text, self._now_fn())
            if time_reply is not None:
                return time_reply
        if not (request.transcript.text or "").strip():
            return TurnReply(speak_text="", commands=[], session="end_session")
        det_mode = match_play_mode_fast_path(request.transcript.text)
        if det_mode is not None and self._turn_ytlite_policy(request).is_permitted:
            return self._execute_play_audio_program({"play_mode": det_mode}, device_id=request.device.id, request=request)
        bridge_leased = bool(self._voice_bridge is not None and self._voice_bridge.has_active_lease(request.device.id))
        if bridge_leased:
            bridged = try_voice_bridge_turn(self, request)
            if bridged is not None:
                return bridged
        target = getattr(request, "_llm_execution_target", None)
        if target is not None:
            mode = getattr(target, "mode", "host_default")
            if mode == "none":
                if bridge_leased:
                    return TurnReply(
                        speak_text="外部語音代理目前無回應，請稍後再試。",
                        commands=[],
                        session="end_session",
                        domain="mcp_voice_fallback",
                        intent="zero_ai_fallback",
                    )
                raise AgentError("QUOTA_BYOK_REQUIRED", "box is configured for Zero-AI mode", adapter=self.name)
            if mode == "byok_gemini_ai_studio":
                return self._handle_gemini_ai_studio(request, api_key=target.api_key, base_url=target.base_url, default_model=getattr(target, "default_model", "") or "")
            if mode in ("byok_openai", "slot_openai", "slot_openai_compat"):
                return self._handle_openai(request, api_key_override=target.api_key, base_url_override=target.base_url or "https://api.openai.com/v1", default_model=getattr(target, "default_model", "") or "")
            if mode == "slot_cmsgw_relay":
                return dispatch_slot_cmsgw_relay(self, request, target)
            if mode == "slot_gcp_vertex":
                return dispatch_slot_gcp_vertex(self, request, target)
            if mode == "slot_vertex_oauth":
                return dispatch_slot_vertex_oauth(self, request, target)
            if not getattr(target, "host_quota_entitled", False):
                raise AgentError("QUOTA_BYOK_REQUIRED", "BYOK API credential required", adapter=self.name)
        return self._handle_vertex(request) if self.api == "vertex" else self._handle_openai(request)

    def probe(self) -> tuple[bool, str | None]:
        return probe_llm_direct_agent(self)


__all__ = [
    "ADJUST_VOLUME_DECLARATION", "ALLOWED_APIS", "ALLOWED_VERTEX_LLM_MODELS",
    "BLUETOOTH_CONTROL_DECLARATION", "DEFAULT_SYSTEM_PROMPT", "END_CONVERSATION_DECLARATION",
    "FORBIDDEN_VERTEX_LLM_MODELS", "LlmDirectAgent", "MEDIA_CONTROL_DECLARATION",
    "OPENAI_TOOL_DEFINITIONS", "PLAY_AUDIO_PROGRAM_DECLARATION", "SET_MUTE_DECLARATION",
    "SET_VOLUME_DECLARATION", "VERTEX_FUNCTION_DECLARATIONS", "YTLITE_PROMPT_INSTRUCTION",
]
