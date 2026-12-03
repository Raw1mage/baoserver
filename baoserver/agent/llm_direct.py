"""LlmDirectAgent: Vertex Gemini (cmsgw Mode A) + OpenAI-compatible agent adapter (P3.1, D-11..D-13)."""
from __future__ import annotations

from datetime import datetime
import http.client
import json
import os
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable
from zoneinfo import ZoneInfo

from baoserver.agent.base import AgentError, BaseAgent, RulesAgent
from baoserver.agent.hook import RuleTableHook
from baoserver.agent.tools.weather import (
    CwaWeatherTool,
    DEFAULT_WEATHER_KEY_FILE,
    GET_WEATHER_DECLARATION,
    WeatherToolError,
)
from baoserver.agent.ytlite_tool import (
    YtliteTurnPolicy,
    execute_play_audio_program,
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
    MAX_SPEAK_TEXT_CHARS,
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

ALLOWED_APIS: tuple[str, ...] = ("vertex", "openai")
ALLOWED_VERTEX_LLM_MODELS: tuple[str, ...] = (
    "gemini-3-flash-preview",
    "gemini-3.1-pro-preview",
)
FORBIDDEN_VERTEX_LLM_MODELS: frozenset[str] = frozenset(FORBIDDEN_MODELS) | frozenset(
    {
        "gemini-2.5-flash-preview-tts",
        "gemini-2.5-pro-preview-tts",
    }
)

DEFAULT_SYSTEM_PROMPT_BASE = (
    "你是小豹語音助理，使用自然口語繁體中文回答。"
    "回答簡短直接（預設兩到三句話，除非使用者明確要求講故事或詳細說明），不要使用 Markdown 符號、項目符號或表情符號。"
)
DEFAULT_SYSTEM_PROMPT = (
    DEFAULT_SYSTEM_PROMPT_BASE
    + "查詢台灣天氣時必須呼叫 get_weather 工具；控制音量、藍牙或播放時必須呼叫對應裝置工具。"
    + "除非使用者明確要求調整音量、藍牙或播放，嚴禁呼叫 set_volume、adjust_volume、set_mute、bluetooth_control 或 media_control。"
    + "嚴禁假裝已執行不支援的裝置操作（例如鬧鐘、計時器、提醒事項、智慧家電控制），請誠實告訴使用者目前尚不支援該功能。"
)
DEFAULT_SYSTEM_PROMPT_NO_WEATHER = (
    DEFAULT_SYSTEM_PROMPT_BASE
    + "控制音量、藍牙或播放時必須呼叫對應裝置工具。"
    + "除非使用者明確要求調整音量、藍牙或播放，嚴禁呼叫 set_volume、adjust_volume、set_mute、bluetooth_control 或 media_control。"
    + "嚴禁假裝已執行不支援的裝置操作（例如鬧鐘、計時器、提醒事項、智慧家電控制），請誠實告訴使用者目前尚不支援該功能。"
)
YTLITE_PROMPT_INSTRUCTION = (
    "只有在使用者明確要求播放歌曲、音樂、Podcast、有聲書或音訊節目時才可呼叫 play_audio_program 工具；"
    "一般知識問答、閒聊或非點播請求嚴禁呼叫 play_audio_program。"
)

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
_WEEKDAY_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_ALLOWED_THINKING_LEVELS = frozenset({"MINIMAL", "LOW", "MEDIUM", "HIGH"})

_TIME_QUERY_RX = re.compile(
    r"^(?:请问|請問|帮我查一下|幫我查一下|告訴我|告诉我|查一下)?\s*"
    r"(?:现在|現在|目前)?(?:台灣|臺灣)?(?:的)?(?:时间|時間|[几幾][点點][钟鐘]?(?:[了啦呢呀嗎吗])?|"
    r"现在[几幾][点點][钟鐘]?[了啦呢呀嗎吗]?|現在[几幾][点點][钟鐘]?[了啦呢呀嗎吗]?)$"
)
_DATE_QUERY_RX = re.compile(
    r"^(?:请问|請問|帮我查一下|幫我查一下|告訴我|告诉我|查一下)?\s*"
    r"(?:今天|今日)(?:是)?(?:(?:[几幾]月)?[几幾][号號日][了啦呢呀嗎吗]?|哪一天|什么日子|什麼日子|日期(?:是多少)?)$"
)
_WEEKDAY_QUERY_RX = re.compile(
    r"^(?:请问|請問|帮我查一下|幫我查一下|告訴我|告诉我|查一下)?\s*"
    r"(?:今天|今日)(?:是)?(?:星期[几幾]|礼拜[几幾]|禮拜[几幾]|[周週][几幾])[了啦呢呀嗎吗]?$"
)
_DATE_AND_TIME_RX = re.compile(
    r"^(?:请问|請問)?(?:现在|現在)?(?:今天)?(?:几月几号|幾月幾號|幾號|几号|日期)(?:跟|和|與)?(?:时间|時間|[几幾][点點])$"
)
_TIME_STRIP_PUNCT_RX = re.compile(r"[\s,，.。!！?？、~～]+")

SET_VOLUME_DECLARATION: dict[str, Any] = {
    "name": "set_volume",
    "description": "設定音箱音量到指定等級（0 到 10）",
    "parameters": {
        "type": "object",
        "properties": {
            "level": {
                "type": "integer",
                "description": "音量等級，0 到 10",
                "minimum": 0,
                "maximum": 10,
            }
        },
        "required": ["level"],
    },
}

ADJUST_VOLUME_DECLARATION: dict[str, Any] = {
    "name": "adjust_volume",
    "description": "相對調整音箱音量（調高、調低、最大聲、最小聲、靜音、取消靜音或查詢目前音量）",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["up", "down", "max", "min", "mute", "unmute", "ask"],
                "description": "調整動作",
            },
            "steps": {
                "type": "integer",
                "description": "up 或 down 時可選的調整格數（1 到 10）",
                "minimum": 1,
                "maximum": 10,
            },
        },
        "required": ["action"],
    },
}

SET_MUTE_DECLARATION: dict[str, Any] = {
    "name": "set_mute",
    "description": "將音箱靜音或取消靜音",
    "parameters": {
        "type": "object",
        "properties": {
            "muted": {
                "type": "boolean",
                "description": "true 為靜音，false 為取消靜音",
            }
        },
        "required": ["muted"],
    },
}

BLUETOOTH_CONTROL_DECLARATION: dict[str, Any] = {
    "name": "bluetooth_control",
    "description": "控制音箱藍牙（打開、關閉或連接）",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["open", "close", "connect"],
                "description": "open=打開藍牙，close=關閉藍牙，connect=連接藍牙",
            }
        },
        "required": ["action"],
    },
}

MEDIA_CONTROL_DECLARATION: dict[str, Any] = {
    "name": "media_control",
    "description": "控制媒體播放（繼續播放、暫停、停止、下一首、上一首）",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["play", "pause", "stop", "next", "previous"],
                "description": "播放控制動作",
            }
        },
        "required": ["action"],
    },
}

END_CONVERSATION_DECLARATION: dict[str, Any] = {
    "name": "end_conversation",
    "description": "使用者表示結束對話或道別時呼叫",
    "parameters": {
        "type": "object",
        "properties": {},
    },
}

PLAY_AUDIO_PROGRAM_DECLARATION: dict[str, Any] = {
    "name": "play_audio_program",
    "description": (
        "搜尋並播放歌曲、音樂、Podcast 或音訊節目。"
        "僅在使用者明確要求播放特定歌曲、音樂、節目、Podcast 或音訊內容時呼叫；一般問答嚴禁呼叫。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "要搜尋並播放的歌曲名稱、歌手或節目關鍵字",
            }
        },
        "required": ["query"],
    },
}

VERTEX_FUNCTION_DECLARATIONS: tuple[dict[str, Any], ...] = (
    GET_WEATHER_DECLARATION,
    SET_VOLUME_DECLARATION,
    ADJUST_VOLUME_DECLARATION,
    SET_MUTE_DECLARATION,
    BLUETOOTH_CONTROL_DECLARATION,
    MEDIA_CONTROL_DECLARATION,
    END_CONVERSATION_DECLARATION,
)

OPENAI_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {"type": "function", "function": decl} for decl in VERTEX_FUNCTION_DECLARATIONS
]

_ADJUST_ACTION_MAP: dict[str, tuple[str, str]] = {
    "up": ("volume_up", "音量已調大"),
    "down": ("volume_down", "音量已調小"),
    "max": ("volume_max", "已調到最大音量"),
    "min": ("volume_min", "已調到最小音量"),
    "mute": ("mute", "已靜音"),
    "unmute": ("unmute", "已取消靜音"),
    "ask": ("ask_volume", "正在查詢音量"),
}

_BT_ACTION_MAP: dict[str, tuple[str, str]] = {
    "open": ("bt_open", "正在打開藍牙"),
    "close": ("bt_close", "正在關閉藍牙"),
    "connect": ("bt_connect", "正在連接藍牙"),
}

_MEDIA_ACTION_MAP: dict[str, tuple[str, str]] = {
    "play": ("play", "繼續播放"),
    "pause": ("pause", "已暫停"),
    "stop": ("stop", "已停止"),
    "next": ("next", "下一首"),
    "previous": ("previous", "上一首"),
}

_CN_VOL = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]
_MD_STRIP_RX = re.compile(r"[*`#]+")

OpenAiPostFn = Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]]


def _default_openai_post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout_s: float,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = e.read()
        except Exception:
            pass
        return int(e.code), err_body
    except (TimeoutError, socket.timeout) as e:
        raise AgentError("timeout", f"OpenAI HTTP request timed out after {timeout_s}s: {e}", adapter="llm_direct") from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise AgentError(
                "timeout",
                f"OpenAI HTTP request timed out after {timeout_s}s: {reason}",
                adapter="llm_direct",
            ) from e
        raise AgentError("network_error", f"OpenAI HTTP request failed: {reason}", adapter="llm_direct") from e
    except (http.client.HTTPException, OSError) as e:
        raise AgentError(
            "network_error",
            f"OpenAI HTTP connection failed: {type(e).__name__}: {e}",
            adapter="llm_direct",
        ) from e


def _default_taipei_now() -> datetime:
    return datetime.now(TAIPEI_TZ)


def _format_taipei_clock_context(now: datetime) -> str:
    local_dt = now.astimezone(TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=TAIPEI_TZ)
    weekday = _WEEKDAY_ZH[local_dt.weekday()]
    return (
        f"現在台灣時間：{local_dt.year}年{local_dt.month}月{local_dt.day}日"
        f"（{weekday}）{local_dt.hour:02d}:{local_dt.minute:02d}"
    )


def _format_spoken_time(now: datetime) -> str:
    local_dt = now.astimezone(TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=TAIPEI_TZ)
    h = local_dt.hour
    m = local_dt.minute
    if h < 6:
        period = "凌晨"
    elif h < 12:
        period = "上午"
    elif h == 12:
        period = "中午"
    elif h < 18:
        period = "下午"
    else:
        period = "晚上"
    h12 = h % 12 or 12
    if m == 0:
        return f"現在是台灣時間{period}{h12}點整。"
    if m < 10:
        return f"現在是台灣時間{period}{h12}點零{m}分。"
    return f"現在是台灣時間{period}{h12}點{m}分。"


def _format_spoken_date(now: datetime, *, include_weekday: bool = True) -> str:
    local_dt = now.astimezone(TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=TAIPEI_TZ)
    weekday = _WEEKDAY_ZH[local_dt.weekday()]
    if include_weekday:
        return f"今天是{local_dt.year}年{local_dt.month}月{local_dt.day}日{weekday}。"
    return f"今天是{local_dt.year}年{local_dt.month}月{local_dt.day}日。"


def match_taipei_time_fast_path(text: str, now: datetime) -> TurnReply | None:
    cleaned = _TIME_STRIP_PUNCT_RX.sub("", (text or "").strip())
    if not cleaned:
        return None
    if _TIME_QUERY_RX.match(cleaned):
        return TurnReply(
            speak_text=_format_spoken_time(now),
            commands=[],
            session="continue",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )
    if _WEEKDAY_QUERY_RX.match(cleaned):
        local_dt = now.astimezone(TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=TAIPEI_TZ)
        weekday = _WEEKDAY_ZH[local_dt.weekday()]
        return TurnReply(
            speak_text=f"今天是{weekday}，{local_dt.month}月{local_dt.day}日。",
            commands=[],
            session="continue",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )
    if _DATE_QUERY_RX.match(cleaned):
        return TurnReply(
            speak_text=_format_spoken_date(now, include_weekday=True),
            commands=[],
            session="continue",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )
    if _DATE_AND_TIME_RX.match(cleaned):
        return TurnReply(
            speak_text=_format_spoken_date(now, include_weekday=True) + _format_spoken_time(now),
            commands=[],
            session="continue",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )
    return None


def _clean_spoken_text(text: str) -> str:
    s = _MD_STRIP_RX.sub("", text or "")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > MAX_SPEAK_TEXT_CHARS:
        s = s[: MAX_SPEAK_TEXT_CHARS - 1].rstrip() + "。"
    return s


def _parse_int_Strict(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float) and val.is_integer():
        return int(val)
    if isinstance(val, str) and val.strip().lstrip("-").isdigit():
        return int(val.strip())
    return None


def _tool_call_to_command(name: str, args: dict[str, Any]) -> tuple[CommandAction, str]:
    if name == "set_volume":
        lvl = _parse_int_Strict(args.get("level"))
        if lvl is None or not (0 <= lvl <= 10):
            raise AgentError("invalid_tool_args", f"set_volume level must be 0..10, got {args!r}", adapter="llm_direct")
        return CommandAction(name="volume_set", value=lvl), f"音量調到{_CN_VOL[lvl]}"

    if name == "adjust_volume":
        act = str(args.get("action") or "").strip().lower()
        if act not in _ADJUST_ACTION_MAP:
            raise AgentError("invalid_tool_args", f"invalid adjust_volume action: {act!r}", adapter="llm_direct")
        cmd_name, spoken = _ADJUST_ACTION_MAP[act]
        steps_val: int | None = None
        if "steps" in args and args["steps"] is not None:
            if act not in ("up", "down"):
                raise AgentError(
                    "invalid_tool_args",
                    f"adjust_volume steps only valid for up/down, got action={act!r}",
                    adapter="llm_direct",
                )
            steps_val = _parse_int_Strict(args["steps"])
            if steps_val is None or not (1 <= steps_val <= 10):
                raise AgentError(
                    "invalid_tool_args",
                    f"adjust_volume steps must be 1..10, got {args['steps']!r}",
                    adapter="llm_direct",
                )
        return CommandAction(name=cmd_name, value=steps_val), spoken

    if name == "set_mute":
        muted = args.get("muted")
        if not isinstance(muted, bool):
            raise AgentError("invalid_tool_args", f"set_mute muted must be boolean, got {muted!r}", adapter="llm_direct")
        return (
            CommandAction(name="mute" if muted else "unmute", value=None),
            "已靜音" if muted else "已取消靜音",
        )

    if name in ("bluetooth_control", "bluetooth"):
        act = str(args.get("action") or "").strip().lower()
        if act not in _BT_ACTION_MAP:
            raise AgentError("invalid_tool_args", f"invalid bluetooth action: {act!r}", adapter="llm_direct")
        cmd_name, spoken = _BT_ACTION_MAP[act]
        return CommandAction(name=cmd_name, value=None), spoken

    if name in ("media_control", "playback"):
        act = str(args.get("action") or "").strip().lower()
        if act not in _MEDIA_ACTION_MAP:
            raise AgentError("invalid_tool_args", f"invalid media action: {act!r}", adapter="llm_direct")
        cmd_name, spoken = _MEDIA_ACTION_MAP[act]
        return CommandAction(name=cmd_name, value=None), spoken

    raise AgentError("unknown_tool", f"unsupported tool call: {name!r}", adapter="llm_direct")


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

    def set_ytlite_runtime(
        self,
        *,
        policy_fn: Callable[[TurnRequest], Any] | None = None,
        search_telemetry_fn: Callable[..., None] | None = None,
        denial_telemetry_fn: Callable[[str], None] | None = None,
    ) -> None:
        self._ytlite_policy_fn = policy_fn
        self._ytlite_search_telemetry_fn = search_telemetry_fn
        self._ytlite_denial_telemetry_fn = denial_telemetry_fn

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
        if yt_pol.is_permitted and "play_audio_program" not in base_prompt:
            parts.append(YTLITE_PROMPT_INSTRUCTION)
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
        candidates = resp.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            block = (resp.get("promptFeedback") or {}).get("blockReason")
            msg = f"Vertex response has no candidates (blockReason={block!r})" if block else "Vertex response has no candidates"
            raise AgentError("bad_payload", msg, adapter=self.name)
        cand = candidates[0] if isinstance(candidates[0], dict) else {}
        content = cand.get("content") or {}
        parts = content.get("parts") or []
        if not isinstance(parts, list) or not parts:
            raise AgentError("bad_payload", "Vertex candidate content has no parts", adapter=self.name)
        texts: list[str] = []
        calls: list[dict[str, Any]] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str) and part["text"].strip():
                texts.append(part["text"])
            fc = part.get("functionCall") or part.get("function_call")
            if isinstance(fc, dict) and fc.get("name"):
                calls.append(
                    {
                        "name": str(fc["name"]),
                        "args": fc.get("args") if isinstance(fc.get("args"), dict) else {},
                    }
                )
        return content, texts, calls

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

        for idx, tc in enumerate(tool_calls):
            fn = (tc or {}).get("function") or {}
            cname = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            if isinstance(raw_args, str):
                try:
                    cargs = json.loads(raw_args) if raw_args.strip() else {}
                except Exception as e:
                    raise AgentError("invalid_tool_args", f"invalid JSON tool args: {e}", adapter=self.name) from e
            elif isinstance(raw_args, dict):
                cargs = raw_args
            else:
                raise AgentError("invalid_tool_args", f"unexpected tool args type: {type(raw_args).__name__}", adapter=self.name)
            tc_id = str(tc.get("id") or f"call_{idx}")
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
            if mode == "byok_gemini_ai_studio":
                return self._handle_gemini_ai_studio(
                    request,
                    api_key=target.api_key,
                    base_url=target.base_url,
                    default_model=getattr(target, "default_model", "") or "",
                )
            if mode == "byok_openai":
                return self._handle_openai(
                    request,
                    api_key_override=target.api_key,
                    base_url_override=target.base_url or "https://api.openai.com/v1",
                    default_model=getattr(target, "default_model", "") or "",
                )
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
