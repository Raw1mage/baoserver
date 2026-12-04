"""LlmDirectAgent: Vertex Gemini (cmsgw Mode A) + OpenAI-compatible agent adapter (P3.1, D-11..D-13)."""
from __future__ import annotations

from datetime import datetime
import json
import os
import re
import threading
import urllib.parse
from typing import Any, Callable

from baoserver.agent.base import AgentError, BaseAgent, RulesAgent
from baoserver.agent.hook import RuleTableHook
from baoserver.agent.llm_slot_dispatch import (
    dispatch_slot_cmsgw_relay,
    dispatch_slot_gcp_vertex,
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
    _format_spoken_date,
    _format_spoken_time,
    _format_taipei_clock_context,
    _parse_int_Strict,
    _tool_call_to_command,
    decode_openai_tool_calls,
    extract_vertex_parts,
    match_taipei_time_fast_path,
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
    resolve_turn_ytlite_policy,
)
from baoserver.core.config import (
    ConfigError,
    DEFAULT_RULES_PATH,
    SecretPermissionError,
    check_secret_file,
)
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.turns import (
    CommandAction,
    TurnReply,
    TurnRequest,
)
from baoserver.providers.media.ytlite import YtliteClient, YtliteError
from baoserver.providers.vertex_transport import (
    ALLOWED_LOCATIONS,
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_CMSGW_TOKEN_FILE,
    DEFAULT_ED25519_KEY_FILE,
    DEFAULT_ENDPOINT_TEMPLATE,
    DEFAULT_MAX_RESPONSE_BYTES,
    FORBIDDEN_MODELS,
    PINNED_GCP_PROJECT,
    VertexGenerateContentClient,
    VertexTransportError,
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
        ytlite_search_telemetry_fn: Callable[..., None] | None = None,
        ytlite_denial_telemetry_fn: Callable[[str], None] | None = None,
        ytlite_log_fn: Callable[[dict[str, Any]], None] | None = None,
    ):
        norm_api = (api or "").strip().lower()
        if norm_api not in ALLOWED_APIS:
            raise AgentError(
                "invalid_config",
                f"unsupported llm_direct.api {api!r}; expected one of {ALLOWED_APIS}",
                adapter=self.name,
            )
        self.api = norm_api
        self.model = (model or "").strip() or "gemini-3-flash-preview"
        self.location = (location or "").strip() or "global"
        self.project = (project or "").strip() or PINNED_GCP_PROJECT
        self.system_prompt = (system_prompt or "").strip()
        self.max_tool_rounds = max(0, int(max_tool_rounds))
        if float(timeout_s) <= 0:
            raise AgentError("invalid_config", f"timeout_s must be > 0, got {timeout_s}", adapter=self.name)
        self.timeout_s = float(timeout_s)
        self.fast_path_rules = bool(fast_path_rules)
        self._now_fn = now_fn or _default_taipei_now

        norm_level = (thinking_level or "").strip().upper()
        if norm_level in ("OFF", "NONE", "DEFAULT"):
            self.thinking_level = ""
        elif norm_level:
            if norm_level not in _ALLOWED_THINKING_LEVELS:
                raise AgentError(
                    "invalid_config",
                    f"unsupported llm_direct.thinking_level {thinking_level!r}; expected one of {sorted(_ALLOWED_THINKING_LEVELS)}",
                    adapter=self.name,
                )
            self.thinking_level = norm_level
        elif (
            self.api == "vertex"
            and self.model == "gemini-3-flash-preview"
            and thinking_budget is None
        ):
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
                raise AgentError(
                    "project_not_pinned",
                    f"GCP project must remain pinned to {PINNED_GCP_PROJECT!r} (got {self.project!r})",
                    adapter=self.name,
                )
            if self.model in FORBIDDEN_VERTEX_LLM_MODELS:
                raise AgentError(
                    "forbidden_model",
                    f"model {self.model!r} is forbidden for llm_direct (D-13)",
                    adapter=self.name,
                )
            if self.model not in ALLOWED_VERTEX_LLM_MODELS:
                raise AgentError(
                    "unsupported_model",
                    f"model {self.model!r} is not supported for llm_direct; expected one of {ALLOWED_VERTEX_LLM_MODELS}",
                    adapter=self.name,
                )
            if self.location not in ALLOWED_LOCATIONS:
                raise AgentError(
                    "unsupported_location",
                    f"location {self.location!r} is not supported; expected one of {ALLOWED_LOCATIONS}",
                    adapter=self.name,
                )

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
            self.weather_key_file = weather_tool.key_file
            self.weather_enabled = True
        elif weather_key_file is None or not str(weather_key_file).strip():
            self.weather_key_file = ""
            self.weather_enabled = False
        else:
            self.weather_key_file = str(weather_key_file).strip()
            self.weather_enabled = True
        if not self.system_prompt:
            self.system_prompt = (
                DEFAULT_SYSTEM_PROMPT if self.weather_enabled else DEFAULT_SYSTEM_PROMPT_NO_WEATHER
            )
        self.weather_cache_ttl_s = float(weather_cache_ttl_s)
        self.weather_timeout_s = float(weather_timeout_s)

        self.openai_base_url = (openai_base_url or "").strip().rstrip("/")
        self.openai_api_key_file = (openai_api_key_file or "").strip()
        self.openai_model = (openai_model or "").strip() or self.model
        self._openai_http_post = openai_http_post or _default_openai_post
        self._gemini_http_post = gemini_http_post or openai_http_post or _default_openai_post
        self._openai_key_lock = threading.Lock()
        self._cached_openai_key: str | None = None
        self._cached_openai_stat: tuple[int, int] | None = None

        self.rules_agent = RulesAgent(
            rules_engine=rules_engine,
            rules_path=rules_path,
            media_base=media_base,
        )
        self._ytlite_client = ytlite_client
        self._media_queue = media_queue
        self.ytlite_public_base_url = (ytlite_public_base_url or "http://192.168.50.12").strip().rstrip("/")
        self.ytlite_enabled = ytlite_client is not None and media_queue is not None
        self._ytlite_policy_fn = ytlite_policy_fn
        self._ytlite_search_telemetry_fn = ytlite_search_telemetry_fn
        self._ytlite_denial_telemetry_fn = ytlite_denial_telemetry_fn
        self._ytlite_log_fn = ytlite_log_fn

    def set_ytlite_runtime(
        self,
        *,
        policy_fn: Callable[[TurnRequest], Any] | None = None,
        search_telemetry_fn: Callable[..., None] | None = None,
        denial_telemetry_fn: Callable[[str], None] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._ytlite_policy_fn = policy_fn
        self._ytlite_search_telemetry_fn = search_telemetry_fn
        self._ytlite_denial_telemetry_fn = denial_telemetry_fn
        if log_fn is not None:
            self._ytlite_log_fn = log_fn

    @property
    def rules_engine(self) -> RuleTableHook:
        return self.rules_agent.rules_engine

    @property
    def t(self) -> dict[str, Any]:
        return self.rules_agent.t

    def _get_vertex_client(self) -> VertexGenerateContentClient:
        if self._vertex_client is not None:
            return self._vertex_client
        try:
            client = VertexGenerateContentClient(
                mode="cmsgw_relay",
                base_url=self.cmsgw_base_url,
                endpoint_template=self.cmsgw_endpoint_template,
                client_id=self.cmsgw_client_id,
                auth_mode=self.cmsgw_auth_mode,
                ed25519_key_file=self.cmsgw_ed25519_key_file,
                token_file=self.cmsgw_token_file,
                project=self.project,
                location=self.location,
                model=self.model,
                timeout_s=self.timeout_s,
                max_response_bytes=self.cmsgw_max_response_bytes,
            )
        except VertexTransportError as e:
            raise AgentError(e.code, str(e), adapter=self.name) from e
        self._vertex_client = client
        return client

    def _get_weather_tool(self) -> CwaWeatherTool:
        if self._weather_tool is not None:
            return self._weather_tool
        try:
            tool = CwaWeatherTool(
                key_file=self.weather_key_file,
                cache_ttl_s=self.weather_cache_ttl_s,
                timeout_s=self.weather_timeout_s,
            )
        except WeatherToolError as e:
            raise AgentError(f"weather_{e.code}", str(e), adapter=self.name) from e
        self._weather_tool = tool
        return tool

    def _execute_get_weather(self, args: dict[str, Any], *, default_county: str = "") -> dict[str, Any]:
        if not self.weather_enabled:
            raise AgentError(
                "weather_disabled",
                "get_weather is disabled (weather.api_key_file not configured)",
                adapter=self.name,
            )
        location = str(args.get("location") or default_county or "").strip()
        if not location:
            raise AgentError("invalid_tool_args", "get_weather requires non-empty location", adapter=self.name)
        raw_offset = args.get("day_offset", 0)
        day_offset = _parse_int_Strict(raw_offset)
        if day_offset is None:
            raise AgentError(
                "invalid_tool_args",
                f"get_weather day_offset must be integer, got {raw_offset!r}",
                adapter=self.name,
            )
        try:
            res = self._get_weather_tool().get_weather(location, day_offset)
        except WeatherToolError as e:
            raise AgentError(f"weather_{e.code}", str(e), adapter=self.name) from e
        return res.to_dict()

    def _turn_ytlite_policy(self, request: TurnRequest | None = None) -> YtliteTurnPolicy:
        static_en = bool(
            self.ytlite_enabled
            and self._ytlite_client is not None
            and self._media_queue is not None
            and self._ytlite_client.is_enabled()
        )
        return resolve_turn_ytlite_policy(
            request,
            policy_fn=self._ytlite_policy_fn,
            static_enabled=static_en,
            static_public_base_url=self.ytlite_public_base_url,
        )

    def _execute_play_audio_program(
        self,
        args: dict[str, Any],
        *,
        device_id: str,
        request: TurnRequest | None = None,
    ) -> TurnReply:
        yt_pol = self._turn_ytlite_policy(request)
        return execute_play_audio_program(
            args,
            device_id=device_id,
            policy=yt_pol,
            ytlite_client=self._ytlite_client,
            media_queue=self._media_queue,
            record_search_fn=self._ytlite_search_telemetry_fn,
            record_denial_fn=self._ytlite_denial_telemetry_fn,
            clean_spoken_fn=_clean_spoken_text,
            log_fn=self._ytlite_log_fn,
        )

    def _resolve_turn_policy(self, request: TurnRequest) -> Any:
        return getattr(request, "_runtime_policy", None)

    def _build_system_prompt(self, request: TurnRequest) -> str:
        policy = self._resolve_turn_policy(request)
        base_prompt = self.system_prompt
        if policy is not None and isinstance(getattr(policy, "system_prompt", None), str):
            override = policy.system_prompt.strip()
            if override:
                base_prompt = override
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
        decls = (
            list(VERTEX_FUNCTION_DECLARATIONS)
            if self.weather_enabled
            else [d for d in VERTEX_FUNCTION_DECLARATIONS if d.get("name") != "get_weather"]
        )
        if self._turn_ytlite_policy(request).is_permitted:
            decls.append(PLAY_AUDIO_PROGRAM_DECLARATION)
        return decls

    def _openai_tool_definitions(self, request: TurnRequest | None = None) -> list[dict[str, Any]]:
        yt_permitted = self._turn_ytlite_policy(request).is_permitted
        if self.weather_enabled and not yt_permitted:
            return OPENAI_TOOL_DEFINITIONS
        return [{"type": "function", "function": d} for d in self._vertex_function_declarations(request)]

    def _handle_vertex(self, request: TurnRequest) -> TurnReply:
        client = self._get_vertex_client()
        policy = self._resolve_turn_policy(request)
        eff_model = self.model
        if policy is not None:
            cand_model = str(getattr(policy, "llm_model", "") or "").strip()
            if (
                cand_model
                and cand_model in ALLOWED_VERTEX_LLM_MODELS
                and cand_model not in FORBIDDEN_VERTEX_LLM_MODELS
            ):
                eff_model = cand_model

        def _call_vertex(payload: dict[str, Any]) -> dict[str, Any]:
            try:
                return client.generate_content(
                    payload,
                    location=self.location,
                    model=eff_model,
                    timeout_s=self.timeout_s,
                )
            except VertexTransportError as e:
                raise AgentError(e.code, str(e), adapter=self.name) from e

        return self._run_gemini_generate(request, generate_fn=_call_vertex)

    def _handle_gemini_ai_studio(
        self,
        request: TurnRequest,
        *,
        api_key: str,
        base_url: str = "",
        default_model: str = "",
    ) -> TurnReply:
        if not api_key:
            raise AgentError("QUOTA_BYOK_REQUIRED", "Gemini AI Studio BYOK api_key missing", adapter=self.name)
        policy = self._resolve_turn_policy(request)
        policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
        model_explicit = (
            bool(getattr(policy, "llm_model_explicit", bool(policy_model)))
            if policy is not None
            else False
        )
        eff_model = (
            (policy_model if (policy_model and model_explicit) else (default_model.strip() or policy_model))
            or self.model
        )
        base = (base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise AgentError("invalid_config", f"invalid gemini base_url: {base!r}", adapter=self.name)
        url = f"{base}/v1beta/models/{urllib.parse.quote(eff_model, safe='')}:generateContent"

        def _call_ai_studio(payload: dict[str, Any]) -> dict[str, Any]:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {
                "x-goog-api-key": api_key,
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            }
            status, raw = self._gemini_http_post(url, body, headers, self.timeout_s)
            if status != 200:
                detail = raw.decode("utf-8", "replace")[:200]
                if api_key and api_key in detail:
                    detail = detail.replace(api_key, "<REDACTED>")
                raise AgentError(f"http_{status}", f"Gemini AI Studio HTTP {status}: {detail}", adapter=self.name)
            try:
                decoded = json.loads(raw.decode("utf-8"))
            except Exception as e:
                raise AgentError("bad_payload", f"Gemini AI Studio response is not valid JSON: {e}", adapter=self.name) from e
            if not isinstance(decoded, dict):
                raise AgentError("bad_payload", "Gemini AI Studio response must be a JSON object", adapter=self.name)
            return decoded

        return self._run_gemini_generate(request, generate_fn=_call_ai_studio)

    def _run_gemini_generate(
        self,
        request: TurnRequest,
        *,
        generate_fn: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> TurnReply:
        policy = self._resolve_turn_policy(request)
        default_county = str(getattr(policy, "default_county", "") or "").strip() if policy is not None else ""
        contents: list[dict[str, Any]] = []
        for item in request.context.history:
            role = "model" if item["role"] == "agent" else "user"
            contents.append({"role": role, "parts": [{"text": item["text"]}]})
        contents.append({"role": "user", "parts": [{"text": request.transcript.text}]})

        base_payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": self._build_system_prompt(request)}]},
            "contents": contents,
            "tools": [{"functionDeclarations": self._vertex_function_declarations(request)}],
        }
        gen_cfg = self._vertex_generation_config()
        if gen_cfg is not None:
            base_payload["generationConfig"] = gen_cfg

        resp1 = generate_fn(base_payload)

        model_content, texts1, calls1 = self._extract_vertex_parts(resp1)
        commands: list[CommandAction] = []
        confirmations: list[str] = []
        session_policy = "continue"
        needs_followup = False

        if not calls1:
            spoken = _clean_spoken_text(" ".join(texts1))
            if not spoken:
                raise AgentError("empty_response", "Vertex returned empty text response", adapter=self.name)
            return TurnReply(
                speak_text=spoken,
                commands=[],
                session=session_policy,
                domain=FREEFORM_DOMAIN,
                intent=FREEFORM_INTENT,
            )

        tool_response_parts: list[dict[str, Any]] = []
        for fc in calls1:
            cname = fc["name"]
            cargs = fc["args"]
            if cname == "play_audio_program":
                return self._execute_play_audio_program(cargs, device_id=request.device.id, request=request)
            if cname == "get_weather":
                needs_followup = True
                wdata = self._execute_get_weather(cargs, default_county=default_county)
                tool_response_parts.append(
                    {
                        "functionResponse": {
                            "name": cname,
                            "response": wdata,
                        }
                    }
                )
            elif cname == "end_conversation":
                session_policy = "end_session"
                tool_response_parts.append(
                    {
                        "functionResponse": {
                            "name": cname,
                            "response": {"ok": True, "session": "end_session"},
                        }
                    }
                )
            else:
                cmd, spoken_ack = _tool_call_to_command(cname, cargs)
                commands.append(cmd)
                confirmations.append(spoken_ack)
                tool_response_parts.append(
                    {
                        "functionResponse": {
                            "name": cname,
                            "response": {"ok": True, "command": cmd.to_dict()},
                        }
                    }
                )

        if not needs_followup:
            spoken = _clean_spoken_text(" ".join(texts1))
            if not spoken:
                spoken = confirmations[0] if confirmations else "好的，再見。"
            return TurnReply(
                speak_text=spoken,
                commands=commands,
                session="end_session" if (commands or session_policy == "end_session") else session_policy,
                domain="" if commands else FREEFORM_DOMAIN,
                intent="" if commands else FREEFORM_INTENT,
            )

        if self.max_tool_rounds < 1:
            raise AgentError("tool_round_limit", "get_weather tool call exceeds max_tool_rounds=0", adapter=self.name)

        followup_payload = {
            "systemInstruction": base_payload["systemInstruction"],
            "contents": [
                *contents,
                model_content if model_content.get("role") else {"role": "model", "parts": model_content.get("parts") or []},
                {"role": "user", "parts": tool_response_parts},
            ],
            "tools": base_payload["tools"],
        }
        if gen_cfg is not None:
            followup_payload["generationConfig"] = gen_cfg
        resp2 = generate_fn(followup_payload)

        _, texts2, calls2 = self._extract_vertex_parts(resp2)
        for fc in calls2:
            if fc["name"] == "end_conversation":
                session_policy = "end_session"
            elif fc["name"] == "get_weather":
                raise AgentError("tool_round_limit", "exceeded max 1 tool round", adapter=self.name)
            else:
                cmd, spoken_ack = _tool_call_to_command(fc["name"], fc["args"])
                commands.append(cmd)
                confirmations.append(spoken_ack)

        spoken2 = _clean_spoken_text(" ".join(texts2))
        if not spoken2:
            if confirmations:
                spoken2 = confirmations[0]
            else:
                raise AgentError("empty_response", "Vertex follow-up response contained no text", adapter=self.name)

        return TurnReply(
            speak_text=spoken2,
            commands=commands,
            session=session_policy,
            domain="" if commands else FREEFORM_DOMAIN,
            intent="" if commands else FREEFORM_INTENT,
        )

    def _load_openai_key(self) -> str:
        if not self.openai_api_key_file:
            raise AgentError("invalid_config", "openai_api_key_file must not be empty", adapter=self.name)
        with self._openai_key_lock:
            try:
                check_secret_file(self.openai_api_key_file, required=True)
            except SecretPermissionError as e:
                self._cached_openai_key = None
                self._cached_openai_stat = None
                raise AgentError("key_permission", str(e), adapter=self.name) from e
            except ConfigError as e:
                self._cached_openai_key = None
                self._cached_openai_stat = None
                raise AgentError("key_missing", str(e), adapter=self.name) from e

            try:
                st = os.stat(self.openai_api_key_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_openai_key is not None and self._cached_openai_stat == sig:
                    return self._cached_openai_key
                with open(self.openai_api_key_file, encoding="utf-8") as f:
                    key = f.read().strip()
            except OSError as e:
                raise AgentError("key_read_error", f"failed to read OpenAI key file: {e}", adapter=self.name) from e
            if not key or any(ch in key for ch in ("\r", "\n")):
                raise AgentError("key_invalid", "OpenAI key file is empty or multi-line", adapter=self.name)
            self._cached_openai_key = key
            self._cached_openai_stat = sig
            return key

    def _openai_endpoint_url(self, base_url_override: str | None = None) -> str:
        base = (base_url_override if base_url_override is not None else self.openai_base_url).strip().rstrip("/")
        if not base:
            raise AgentError("invalid_config", "openai_base_url must not be empty", adapter=self.name)
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise AgentError("invalid_config", f"invalid openai_base_url: {base!r}", adapter=self.name)
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return f"{base}/chat/completions"
        return f"{base}/v1/chat/completions"

    def _call_openai(self, url: str, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        status, raw = self._openai_http_post(url, body, headers, self.timeout_s)
        if status != 200:
            detail = raw.decode("utf-8", "replace")[:200]
            if key and key in detail:
                detail = detail.replace(key, "<REDACTED>")
            raise AgentError(f"http_{status}", f"OpenAI chat completions HTTP {status}: {detail}", adapter=self.name)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise AgentError("bad_payload", f"OpenAI response is not valid JSON: {e}", adapter=self.name) from e
        if not isinstance(decoded, dict) or not isinstance(decoded.get("choices"), list) or not decoded["choices"]:
            raise AgentError("bad_payload", "OpenAI response missing choices", adapter=self.name)
        return decoded

    def _handle_openai(
        self,
        request: TurnRequest,
        *,
        api_key_override: str | None = None,
        base_url_override: str | None = None,
        default_model: str = "",
    ) -> TurnReply:
        url = self._openai_endpoint_url(base_url_override)
        key = api_key_override if api_key_override is not None else self._load_openai_key()
        policy = self._resolve_turn_policy(request)
        policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
        model_explicit = (
            bool(getattr(policy, "llm_model_explicit", bool(policy_model)))
            if policy is not None
            else False
        )
        eff_model = (
            (policy_model if (policy_model and model_explicit) else (default_model.strip() or policy_model))
            or self.openai_model
        )
        default_county = str(getattr(policy, "default_county", "") or "").strip() if policy is not None else ""
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._build_system_prompt(request)}]
        for item in request.context.history:
            role = "assistant" if item["role"] == "agent" else "user"
            messages.append({"role": role, "content": item["text"]})
        messages.append({"role": "user", "content": request.transcript.text})

        resp1 = self._call_openai(
            url,
            key,
            {
                "model": eff_model,
                "messages": messages,
                "tools": self._openai_tool_definitions(request),
            },
        )
        msg1 = (resp1["choices"][0] or {}).get("message") or {}
        tool_calls = msg1.get("tool_calls") or []
        content1 = _clean_spoken_text(str(msg1.get("content") or ""))

        if not tool_calls:
            if not content1:
                raise AgentError("empty_response", "OpenAI returned empty message content", adapter=self.name)
            return TurnReply(
                speak_text=content1,
                commands=[],
                session="continue",
                domain=FREEFORM_DOMAIN,
                intent=FREEFORM_INTENT,
            )

        commands: list[CommandAction] = []
        confirmations: list[str] = []
        session_policy = "continue"
        needs_followup = False
        tool_msgs: list[dict[str, Any]] = []

        for tc_id, cname, cargs in decode_openai_tool_calls(tool_calls, adapter=self.name):
            if cname == "play_audio_program":
                return self._execute_play_audio_program(cargs, device_id=request.device.id, request=request)
            if cname == "get_weather":
                needs_followup = True
                wdata = self._execute_get_weather(cargs, default_county=default_county)
                tool_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps(wdata, ensure_ascii=False)})
            elif cname == "end_conversation":
                session_policy = "end_session"
                tool_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": '{"ok": true}'})
            else:
                cmd, spoken_ack = _tool_call_to_command(cname, cargs)
                commands.append(cmd)
                confirmations.append(spoken_ack)
                tool_msgs.append(
                    {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(cmd.to_dict(), ensure_ascii=False)}
                )

        if not needs_followup:
            spoken = content1 or (confirmations[0] if confirmations else "好的，再見。")
            return TurnReply(
                speak_text=spoken,
                commands=commands,
                session="end_session" if (commands or session_policy == "end_session") else session_policy,
                domain="" if commands else FREEFORM_DOMAIN,
                intent="" if commands else FREEFORM_INTENT,
            )

        if self.max_tool_rounds < 1:
            raise AgentError("tool_round_limit", "get_weather tool call exceeds max_tool_rounds=0", adapter=self.name)

        resp2 = self._call_openai(
            url,
            key,
            {
                "model": eff_model,
                "messages": [*messages, msg1, *tool_msgs],
                "tools": self._openai_tool_definitions(request),
            },
        )
        msg2 = (resp2["choices"][0] or {}).get("message") or {}
        if msg2.get("tool_calls"):
            raise AgentError("tool_round_limit", "exceeded max 1 tool round", adapter=self.name)
        spoken2 = _clean_spoken_text(str(msg2.get("content") or ""))
        if not spoken2:
            if confirmations:
                spoken2 = confirmations[0]
            else:
                raise AgentError("empty_response", "OpenAI follow-up response contained no text", adapter=self.name)

        return TurnReply(
            speak_text=spoken2,
            commands=commands,
            session=session_policy,
            domain="" if commands else FREEFORM_DOMAIN,
            intent="" if commands else FREEFORM_INTENT,
        )

    def handle(self, request: TurnRequest) -> TurnReply:
        if self.fast_path_rules:
            matched = self.rules_agent.match_rules_only(request.transcript.text)
            if matched is not None:
                return matched
            time_reply = match_taipei_time_fast_path(request.transcript.text, self._now_fn())
            if time_reply is not None:
                return time_reply
        clean = (request.transcript.text or "").strip()
        if not clean:
            return TurnReply(speak_text="", commands=[], session="end_session")
        target = getattr(request, "_llm_execution_target", None)
        if target is not None:
            mode = getattr(target, "mode", "host_default")
            if mode == "none":
                raise AgentError("QUOTA_BYOK_REQUIRED", "box is configured for Zero-AI mode", adapter=self.name)
            if mode == "byok_gemini_ai_studio":
                return self._handle_gemini_ai_studio(
                    request,
                    api_key=target.api_key,
                    base_url=target.base_url,
                    default_model=getattr(target, "default_model", "") or "",
                )
            if mode in ("byok_openai", "slot_openai", "slot_openai_compat"):
                return self._handle_openai(
                    request,
                    api_key_override=target.api_key,
                    base_url_override=target.base_url or "https://api.openai.com/v1",
                    default_model=getattr(target, "default_model", "") or "",
                )
            if mode == "slot_cmsgw_relay":
                return dispatch_slot_cmsgw_relay(self, request, target)
            if mode == "slot_gcp_vertex":
                return dispatch_slot_gcp_vertex(self, request, target)
            if not getattr(target, "host_quota_entitled", False):
                raise AgentError("QUOTA_BYOK_REQUIRED", "BYOK API credential required", adapter=self.name)
        if self.api == "vertex":
            return self._handle_vertex(request)
        return self._handle_openai(request)

    def probe(self) -> tuple[bool, str | None]:
        ok, err = self.rules_agent.probe()
        if not ok:
            return ok, err
        if self.api == "vertex":
            try:
                client = self._get_vertex_client()
            except Exception as e:
                return False, str(e)
            return client.probe()
        try:
            self._openai_endpoint_url()
            self._load_openai_key()
        except Exception as e:
            return False, str(e)
        return True, None


__all__ = [
    "ADJUST_VOLUME_DECLARATION",
    "ALLOWED_APIS",
    "ALLOWED_VERTEX_LLM_MODELS",
    "BLUETOOTH_CONTROL_DECLARATION",
    "DEFAULT_SYSTEM_PROMPT",
    "END_CONVERSATION_DECLARATION",
    "FORBIDDEN_VERTEX_LLM_MODELS",
    "LlmDirectAgent",
    "MEDIA_CONTROL_DECLARATION",
    "OPENAI_TOOL_DEFINITIONS",
    "PLAY_AUDIO_PROGRAM_DECLARATION",
    "SET_MUTE_DECLARATION",
    "SET_VOLUME_DECLARATION",
    "VERTEX_FUNCTION_DECLARATIONS",
    "YTLITE_PROMPT_INSTRUCTION",
]
