"""Deterministic W1a device-local command rules and carrier builder (no LLM)."""
from __future__ import annotations

import re

from baoserver.core.zero_ai_extra import match_zero_ai_extra

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "兩": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

_CN_NUM_NAMES = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]

_STRIP_EDGE_RX = re.compile(r"^[\s,，.。!！?？、~～]+|[\s,，.。!！?？、~～]+$")
_POLITE_PREFIX_RX = re.compile(r"^(?:请|請)?(?:帮我|幫我|麻烦|麻煩|把)?")
_POLITE_SUFFIX_RX = re.compile(r"(?:吧|啊|呀|哦|呢|好吗|好嗎|一下|了)$")

_VOL_WORD = r"(?:音量|声音|聲音|volume)"
_NUM_0_10_TOK = r"(10|[0-9]|[零〇一二兩两三四五六七八九十])"
_STEP_1_10_TOK = r"(10|[1-9]|[一二兩两三四五六七八九十])"

_VOL_MAX_RX = re.compile(
    r"(?:最大[声聲]|音量最大|声音最大|聲音最大|最大音量|"
    r"(?:音量|声音|聲音)[\s,，]*(?:[调調设設开開改换換整定置了]{0,3}[到为為成至]?)\s*最大(?:[声聲]|音量)?)"
)
_VOL_MIN_RX = re.compile(
    r"(?:最小[声聲]|音量最小|声音最小|聲音最小|最小音量|"
    r"(?:音量|声音|聲音)[\s,，]*(?:[调調设設开開改换換整定置了]{0,3}[到为為成至]?)\s*最小(?:[声聲]|音量)?)"
)
_VOL_UNMUTE_RX = re.compile(
    r"(?:取消|解除|关闭|關閉)[静靜]音|"
    r"(?:恢复|恢復|打开|打開|开启|開啟)[声聲]音|"
    r"^unmute$"
    r"",
    re.IGNORECASE,
)
_VOL_MUTE_RX = re.compile(
    r"(?:^|[把将將]?(?:音量|声音|聲音)?)[静靜]音|"
    r"(?:关闭|關閉|关掉|關掉)[声聲]音|"
    r"[声聲]音(?:关闭|關閉|关掉|關掉)|"
    r"^mute$",
    re.IGNORECASE,
)
_VOL_ASK_RX = re.compile(
    r"(?:[现現当當]前|目前)?(?:的)?(?:音量|声音|聲音)(?:是?多少|[几幾][格档檔级級]?)|"
    r"^(?:[现現当當]前|目前)(?:的)?(?:音量|声音|聲音)$|"
    r"^(?:[现現当當]前|目前)?(?:音量|声音|聲音)[查询查詢]$"
)

_STEP_VERB_UP = r"(?:[调調][高大]|升高|提高|加大|增大|大[声聲]|加)"
_STEP_VERB_DN = r"(?:[调調][低小]|降低|减小|減小|小[声聲]|[减減])"

_VOL_PCT_ARABIC_RX = re.compile(
    rf"{_VOL_WORD}[\s,，]*(?:[调調设設开開改换換整定置了]{{0,3}}[到为為成至]?)[\s]*"
    r"(\d{1,3})\s*[%％]"
    r"(?![0-9])",
    re.IGNORECASE,
)
_VOL_PCT_CN_RX = re.compile(
    rf"{_VOL_WORD}[\s,，]*(?:[调調设設开開改换換整定置了]{{0,3}}[到为為成至]?)[\s]*"
    r"百分之\s*(100|\d{1,3}|[零〇一二兩两三四五六七八九十百]{1,4})"
    r"(?![0-9零〇一二兩两三四五六七八九十百])",
    re.IGNORECASE,
)
_VOL_SET_RX = re.compile(
    rf"{_VOL_WORD}[\s,，]*(?:[调調设設开開改换換整定置了]{{0,3}}[到为為成至]?)[\s第]*"
    rf"{_NUM_0_10_TOK}(?![0-9零〇一二兩两三四五六七八九十%％格档檔级級])",
    re.IGNORECASE,
)
_VOL_UP_STEP_RX = re.compile(
    rf"(?:{_VOL_WORD}[\s,，]*)?{_STEP_VERB_UP}[\s]*"
    rf"{_STEP_1_10_TOK}\s*[格档檔级級](?![0-9零〇一二兩两三四五六七八九十])"
)
_VOL_DOWN_STEP_RX = re.compile(
    rf"(?:{_VOL_WORD}[\s,，]*)?{_STEP_VERB_DN}[\s]*"
    rf"{_STEP_1_10_TOK}\s*[格档檔级級](?![0-9零〇一二兩两三四五六七八九十])"
)
_VOL_UP_RX = re.compile(
    rf"^(?:[把将將])?{_VOL_WORD}[\s,，]*(?:[调調][高大]|升高|提高|加大|增大|大[声聲]?(?:一?[点點])?|[加\+])(?:一?[点點])?$|"
    r"^(?:[调調][高大](?:一?[点點])?|(?:升高|提高|加大|增大)一?[点點]|大[声聲](?:一?[点點])?|大一?[点點])$",
    re.IGNORECASE,
)
_VOL_DOWN_RX = re.compile(
    rf"^(?:[把将將])?{_VOL_WORD}[\s,，]*(?:[调調][低小]|降低|减小|減小|小[声聲]?(?:一?[点點])?|[减減\-])(?:一?[点點])?$|"
    r"^(?:[调調][低小](?:一?[点點])?|(?:降低|减小|減小)一?[点點]|小[声聲](?:一?[点點])?|小一?[点點])$",
    re.IGNORECASE,
)

_BT_OPEN_RX = re.compile(
    r"^(?:打开|打開|开启|開啟)[蓝藍][牙芽](?:功能|模式|配[对對]|音[箱响響])?$|"
    r"^[蓝藍][牙芽](?:打开|打開|开启|開啟|配[对對]|模式)$|"
    r"^(?:进入|進入)[到至]?[蓝藍][牙芽](?:模式|配[对對])?$|"
    r"^(?:切换|切換)[到至]?[蓝藍][牙芽](?:模式|配[对對])$"
)
_BT_CLOSE_RX = re.compile(
    r"^(?:关闭|關閉|关掉|關掉|断开|斷開)[蓝藍][牙芽](?:功能|模式|连接|連接)?$|"
    r"^[蓝藍][牙芽](?:关闭|關閉|关掉|關掉|断开|斷開)$|"
    r"^退出[蓝藍][牙芽](?:模式)?$"
)
_BT_CONNECT_RX = re.compile(
    r"^(?:连接|連接|连上|連上|配对|配對|重连|重連)[蓝藍][牙芽](?:设备|設備|手机|手機)?$|"
    r"^[蓝藍][牙芽](?:连接|連接|连上|連上|配[对對]|重[连連])$"
)

_PB_NEXT_RX = re.compile(
    r"^(?:请|請|帮我|幫我)?(?:播放|听|聽|跳到|切到|换|換)?下一(?:首|曲|[个個])(?:歌|曲)?$|"
    r"^(?:请|請|帮我|幫我)?(?:切歌|换一?首歌?|換一?首歌?)$"
)
_PB_PREV_RX = re.compile(
    r"^(?:请|請|帮我|幫我)?(?:播放|听|聽|回到|跳到|切到)?(?:上一(?:首|曲|[个個])(?:歌|曲)?|前一首(?:歌)?)$"
)
_PB_PAUSE_RX = re.compile(
    r"^(?:请|請|帮我|幫我|先)?[暂暫]停(?:播放|音[乐樂]|一下)?$|"
    r"^[暂暫]停(?:播放|音[乐樂])$"
)
_PB_STOP_RX = re.compile(
    r"^(?:请|請|帮我|幫我)?停止(?:播放|音[乐樂])?$|"
    r"^(?:别|別|不要)播(?:放)?$|"
    r"^停下(?:来|來)?$|"
    r"^(?:关掉|關掉|关闭|關閉)音[乐樂]$"
)
_PB_PLAY_RX = re.compile(
    r"^(?:请|請|帮我|幫我)?(?:继续|繼續|恢复|恢復|接着|接著)(?:播放|播|音[乐樂])?$|"
    r"^(?:请|請|帮我|幫我)?(?:继续放|繼續放)$"
)


def _normalize(text: str) -> str:
    s = _STRIP_EDGE_RX.sub("", (text or "").strip())
    return s


def _strip_polite(text: str) -> str:
    s = _POLITE_PREFIX_RX.sub("", text).strip()
    while True:
        ns = _POLITE_SUFFIX_RX.sub("", s).strip()
        if ns == s:
            break
        s = ns
    return s


def _parse_0_10(tok: str) -> int | None:
    if tok in _CN_DIGITS:
        return _CN_DIGITS[tok]
    if tok.isdigit():
        v = int(tok)
        return v if 0 <= v <= 10 else None
    return None


def _parse_cn_0_100(tok: str) -> int | None:
    if tok.isdigit():
        v = int(tok)
        return v if 0 <= v <= 100 else None
    if tok in ("百", "一百"):
        return 100
    if tok in _CN_DIGITS:
        return _CN_DIGITS[tok]
    if "百" in tok:
        return None
    if "十" in tok:
        left, right = tok.split("十", 1)
        if left == "":
            tens = 1
        elif left in _CN_DIGITS and 1 <= _CN_DIGITS[left] <= 9:
            tens = _CN_DIGITS[left]
        else:
            return None
        if right == "":
            ones = 0
        elif right in _CN_DIGITS and 1 <= _CN_DIGITS[right] <= 9:
            ones = _CN_DIGITS[right]
        else:
            return None
        return tens * 10 + ones
    return None


def _pct_to_level(pct: int) -> int:
    if pct <= 0:
        return 0
    if pct <= 10:
        return 1
    return min(10, int(pct / 10.0 + 0.5))


def _cmd(intent: str, slots: dict | None = None, text: str = "", category: str = "volume") -> dict:
    return {
        "kind": "command",
        "domain": "general_command",
        "intent": intent,
        "category": category,
        "slots": slots or {},
        "text": text,
    }


def _vol_slots(val: int) -> dict:
    sval = str(val)
    return {"command_value": [{"slot_type": "number", "text": sval, "value": sval}]}


def parse_volume_command(text: str) -> dict | None:
    """Parse absolute 音量 N (0..10) into general_command/set_command (legacy compatibility)."""
    s = _normalize(text)
    if not s:
        return None
    m = _VOL_SET_RX.search(s)
    if not m:
        return None
    val = _parse_0_10(m.group(1))
    if val is None:
        return None
    return _cmd("set_command", _vol_slots(val), text="")


def parse_device_command(text: str) -> dict | None:
    """Parse W1a device-local commands (volume, bluetooth, playback) into Reply carrier dicts."""
    s = _normalize(text)
    if not s:
        return None
    core = _strip_polite(s)

    # 1. Volume family: specific / extreme / mute before relative or set
    if _VOL_MAX_RX.search(s):
        return _cmd("max_command", {}, "已调到最大音量")
    if _VOL_MIN_RX.search(s):
        return _cmd("min_command", {}, "已调到最小音量")
    if _VOL_UNMUTE_RX.search(core) or _VOL_UNMUTE_RX.search(s):
        return _cmd("unmute", {}, "已取消静音")
    if _VOL_MUTE_RX.search(core) or _VOL_MUTE_RX.search(s):
        return _cmd("mute", {}, "已静音")
    if _VOL_ASK_RX.search(s):
        return _cmd("ask_volume", {}, "当前音量")

    m_pct = _VOL_PCT_ARABIC_RX.search(s)
    if m_pct:
        pct = int(m_pct.group(1))
        if not (0 <= pct <= 100):
            return None
        lvl = _pct_to_level(pct)
        return _cmd("set_command", _vol_slots(lvl), f"音量调到{_CN_NUM_NAMES[lvl]}")

    m_cn_pct = _VOL_PCT_CN_RX.search(s)
    if m_cn_pct:
        pct = _parse_cn_0_100(m_cn_pct.group(1))
        if pct is None:
            return None
        lvl = _pct_to_level(pct)
        return _cmd("set_command", _vol_slots(lvl), f"音量调到{_CN_NUM_NAMES[lvl]}")

    # Guard against out-of-range absolute numbers like "音量调到15"
    if re.search(rf"{_VOL_WORD}[\s,，]*(?:[调調设設开開改换換整定置了]{{0,3}}[到为為成至]?)[\s第]*\d+", s, re.IGNORECASE):
        m_abs = _VOL_SET_RX.search(s)
        if not m_abs:
            return None

    vol_abs = parse_volume_command(s)
    if vol_abs is not None:
        return vol_abs

    m_up_step = _VOL_UP_STEP_RX.search(s)
    if m_up_step:
        step = _parse_0_10(m_up_step.group(1))
        if step is not None and 1 <= step <= 10:
            return _cmd("up_command", _vol_slots(step), "音量已调大")
        return None
    if re.search(rf"{_STEP_VERB_UP}[\s]*(?:0|零|〇|\d+)\s*[格档檔级級]", s):
        return None

    m_dn_step = _VOL_DOWN_STEP_RX.search(s)
    if m_dn_step:
        step = _parse_0_10(m_dn_step.group(1))
        if step is not None and 1 <= step <= 10:
            return _cmd("down_command", _vol_slots(step), "音量已调小")
        return None
    if re.search(rf"{_STEP_VERB_DN}[\s]*(?:0|零|〇|\d+)\s*[格档檔级級]", s):
        return None

    if _VOL_UP_RX.match(core) or _VOL_UP_RX.match(s):
        return _cmd("up_command", {}, "音量已调大")
    if _VOL_DOWN_RX.match(core) or _VOL_DOWN_RX.match(s):
        return _cmd("down_command", {}, "音量已调小")

    # 2. Bluetooth family (domain=general_command so h.java:124-128 reaches ah.java)
    if _BT_OPEN_RX.match(core) or _BT_OPEN_RX.match(s):
        return _cmd("open_command", {}, "正在打开蓝牙", category="bluetooth")
    if _BT_CLOSE_RX.match(core) or _BT_CLOSE_RX.match(s):
        return _cmd("close_command", {}, "正在关闭蓝牙", category="bluetooth")
    if _BT_CONNECT_RX.match(core) or _BT_CONNECT_RX.match(s):
        return _cmd("connect_command", {}, "正在连接蓝牙", category="bluetooth")

    # 3. Playback transport family
    if _PB_NEXT_RX.search(core) or _PB_NEXT_RX.search(s):
        return _cmd("next", {}, "下一首", category="playback")
    if _PB_PREV_RX.search(core) or _PB_PREV_RX.search(s):
        return _cmd("previous", {}, "上一首", category="playback")
    if _PB_PAUSE_RX.match(core) or _PB_PAUSE_RX.match(s):
        return _cmd("pause", {}, "已暂停", category="playback")
    if _PB_STOP_RX.match(core) or _PB_STOP_RX.match(s):
        return _cmd("stop", {}, "已停止", category="playback")
    if _PB_PLAY_RX.match(core) or _PB_PLAY_RX.match(s):
        return _cmd("play", {}, "继续播放", category="playback")

    return match_zero_ai_extra(core, s)
