"""Prompt templates, tool declarations, Taipei clock fast-path, and spoken cleaners for LlmDirectAgent."""
from __future__ import annotations

from datetime import datetime
import http.client
import json
import re
import socket
import urllib.error
import urllib.request
from typing import Any, Callable
from zoneinfo import ZoneInfo

from baoserver.agent.base import AgentError
from baoserver.agent.tools.weather import GET_WEATHER_DECLARATION
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import CommandAction, MAX_SPEAK_TEXT_CHARS, TurnReply
from baoserver.providers.vertex_transport import FORBIDDEN_MODELS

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
    "當使用者道別或表示結束對話（如再見、掰掰、先這樣、沒事了），請呼叫 end_conversation 工具。"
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
    "只有在使用者明確要求播放歌曲、音樂、已儲存播放清單、Podcast、節目或切換播放模式（單曲循環、隨機播放、全部循環、順序播放）時才可呼叫 play_audio_program 工具；"
    "一般知識問答、閒聊、簡短語氣詞或應答（例如嗯、哎、喔、好）或非點播請求嚴禁呼叫 play_audio_program。"
    "呼叫 play_audio_program 時，query 參數必須嚴格取自使用者最新一輪發話，嚴禁沿用或重複歷史對話中的舊歌曲、舊歌手或舊節目名稱。"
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
                "enum": ["play", "resume", "pause", "stop", "next", "previous"],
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
    "description": "搜尋並播放歌曲、音樂、已儲存播放清單或節目，或切換播放模式（sequential/repeat_all/repeat_one/shuffle）。",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "歌曲、歌手、播放清單名稱/別名、收藏頻道或節目關鍵字"},
            "playlist_name": {"type": "string", "description": "已儲存播放清單名稱或別名（選填）"},
            "play_mode": {"type": "string", "enum": ["sequential", "repeat_all", "repeat_one", "shuffle"], "description": "播放模式（選填）"},
        },
        "required": [],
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
    "resume": ("play", "繼續播放"),
    "pause": ("pause", "已暫停"),
    "stop": ("stop", "已停止"),
    "next": ("next", "下一首"),
    "previous": ("previous", "上一首"),
    "prev": ("previous", "上一首"),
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


def _format_spoken_time(now: datetime, *, clock_24h: bool = False) -> str:
    local_dt = now.astimezone(TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=TAIPEI_TZ)
    h = local_dt.hour
    m = local_dt.minute
    if clock_24h:
        if m == 0:
            return f"現在是台灣時間{h}點整。"
        if m < 10:
            return f"現在是台灣時間{h}點零{m}分。"
        return f"現在是台灣時間{h}點{m}分。"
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


def match_taipei_time_fast_path(
    text: str,
    now: datetime,
    *,
    clock_24h: bool = False,
) -> TurnReply | None:
    cleaned = _TIME_STRIP_PUNCT_RX.sub("", (text or "").strip())
    if not cleaned:
        return None
    if _TIME_QUERY_RX.match(cleaned):
        return TurnReply(
            speak_text=_format_spoken_time(now, clock_24h=clock_24h),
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
            speak_text=_format_spoken_date(now, include_weekday=True) + _format_spoken_time(now, clock_24h=clock_24h),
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


def extract_vertex_parts(resp: dict[str, Any], *, adapter: str = "llm_direct") -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """Parse Vertex Gemini generateContent candidate text parts and functionCall entries."""
    candidates = resp.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        block = (resp.get("promptFeedback") or {}).get("blockReason")
        msg = f"Vertex response has no candidates (blockReason={block!r})" if block else "Vertex response has no candidates"
        raise AgentError("bad_payload", msg, adapter=adapter)
    cand = candidates[0] if isinstance(candidates[0], dict) else {}
    content = cand.get("content") or {}
    parts = content.get("parts") or []
    if not isinstance(parts, list) or not parts:
        raise AgentError("bad_payload", "Vertex candidate content has no parts", adapter=adapter)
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


def decode_openai_tool_calls(tool_calls: list[Any], *, adapter: str = "llm_direct") -> list[tuple[str, str, dict[str, Any]]]:
    """Decode and validate OpenAI chat completion tool_call entries into (id, name, args)."""
    decoded: list[tuple[str, str, dict[str, Any]]] = []
    for idx, tc in enumerate(tool_calls):
        fn = (tc or {}).get("function") or {}
        cname = str(fn.get("name") or "")
        raw_args = fn.get("arguments") or "{}"
        if isinstance(raw_args, str):
            try:
                cargs = json.loads(raw_args) if raw_args.strip() else {}
            except Exception as e:
                raise AgentError("invalid_tool_args", f"invalid JSON tool args: {e}", adapter=adapter) from e
        elif isinstance(raw_args, dict):
            cargs = raw_args
        else:
            raise AgentError("invalid_tool_args", f"unexpected tool args type: {type(raw_args).__name__}", adapter=adapter)
        tc_id = str((tc or {}).get("id") or f"call_{idx}")
        decoded.append((tc_id, cname, cargs))
    return decoded


__all__ = [
    "ADJUST_VOLUME_DECLARATION",
    "ALLOWED_APIS",
    "ALLOWED_VERTEX_LLM_MODELS",
    "BLUETOOTH_CONTROL_DECLARATION",
    "DEFAULT_SYSTEM_PROMPT",
    "DEFAULT_SYSTEM_PROMPT_BASE",
    "DEFAULT_SYSTEM_PROMPT_NO_WEATHER",
    "END_CONVERSATION_DECLARATION",
    "FORBIDDEN_VERTEX_LLM_MODELS",
    "MEDIA_CONTROL_DECLARATION",
    "OPENAI_TOOL_DEFINITIONS",
    "OpenAiPostFn",
    "PLAY_AUDIO_PROGRAM_DECLARATION",
    "SET_MUTE_DECLARATION",
    "SET_VOLUME_DECLARATION",
    "TAIPEI_TZ",
    "VERTEX_FUNCTION_DECLARATIONS",
    "YTLITE_PROMPT_INSTRUCTION",
    "_ALLOWED_THINKING_LEVELS",
    "_clean_spoken_text",
    "_default_openai_post",
    "_default_taipei_now",
    "_format_spoken_date",
    "_format_spoken_time",
    "_format_taipei_clock_context",
    "_parse_int_Strict",
    "_tool_call_to_command",
    "decode_openai_tool_calls",
    "extract_vertex_parts",
    "match_taipei_time_fast_path",
]
