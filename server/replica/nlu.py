"""A3 NLU Core (cloud/server-replica task 2.4): /intent/invoke on jp-ovs, speaker API on jp-xiaobaoapispeaker.

Request (protocol-notes §3): form text, intent (JSON array from IntentArguments.toJsonArray), params, sid, sign.
Business calls (BizSpeaker.*) carry the method name in `text` (data/request/c.java a(aVar, str, ..)).
Response: IntentProtocol (IntentProtocol.java:16-72). NOTE the Gson keys: field `domain` (what getDomain()
returns and what dispatch uses) is serialized as "english_domain"; the JSON key "domain" fills domain_cn
(IntentProtocol.java:63-67, STRING.java:11,13). The builder writes both.
"""
import json, re
from front import route, json_resp, shape
import stubs

HOOK = None  # set by main.py (agent_hook.RuleTableHook / HttpHook)
LABEL_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
_CN_DIGITS = {
    "零": 0, "〇": 0,
    "一": 1, "二": 2, "兩": 2, "两": 2,
    "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10,
}
_VOL_SET_RX = re.compile(
    r"(?:音量|声音|聲音|volume)[\s,，]*(?:[调調设設开開改换換整定置了]{0,3}[到为為成至]?)[\s第]*"
    r"(10|[0-9]|[零〇一二兩两三四五六七八九十])(?![0-9零〇一二兩两三四五六七八九十%％])",
    re.IGNORECASE,
)


def parse_volume_command(text):
    """Parse 音量 N (一..十 or 0..10) into a general_command/set_command Reply dict, or None."""
    if not text:
        return None
    m = _VOL_SET_RX.search(text)
    if not m:
        return None
    tok = m.group(1)
    val = _CN_DIGITS[tok] if tok in _CN_DIGITS else int(tok)
    if not (0 <= val <= 10):
        return None
    sval = str(val)
    return {
        "kind": "command",
        "domain": "general_command",
        "intent": "set_command",
        "slots": {"command_value": [{"slot_type": "number", "text": sval, "value": sval}]},
    }


def build_intent_protocol(reply, sid, text=""):
    kind = reply.get("kind", "none")
    ip = {"code": "200", "sid": sid or "", "text": text or ""}
    dom = reply.get("domain")
    if dom:
        ip["english_domain"] = dom
        ip["domain"] = dom
    if reply.get("intent"):
        ip["intent"] = reply["intent"]
    if kind == "play":
        # AnswerBean: type contains "A" and audio non-empty -> hasMediaPlay (ContentHelper.java:113-123)
        ip["answer"] = {"type": "A", "audio": reply["audio_url"], "text": reply.get("text") or "",
                        "needHistoryReport": False}
    elif kind == "speak":
        ip["answer"] = {"type": "T", "text": reply.get("text") or ""}
    elif kind == "command":
        ip["slots"] = reply.get("slots") or {}
        ip["answer"] = {"type": "T", "text": reply.get("text") or ""}
    return ip


def business_label(text, intent_raw):
    """BizSpeaker.<method> when `text` is a method label; else None (user utterance)."""
    dom = None
    try:
        arr = json.loads(intent_raw) if intent_raw else None
        s = json.dumps(arr, ensure_ascii=False)
        m = re.search(r"\b(Biz[A-Za-z]+|DoNotDisturb|OpenPlatform|Voiceprint)\b", s)
        dom = m.group(1) if m else None
    except Exception:
        arr = None
    if text and LABEL_RX.match(text) and text != "no_TTS":
        return "%s.%s" % (dom or "BizSpeaker", text)
    if dom:
        return dom + ".*"
    return None


@route("front", "POST", r"/intent/invoke")
def intent_invoke(req):
    if "xiaobaoapispeaker" in req.host:
        return stubs.speaker_api(req)
    f = req.form
    sid, text, intent_raw = f.get("sid", ""), f.get("text", ""), f.get("intent", "")
    bi = business_label(text, intent_raw)
    req.note.update(sign_present=bool(f.get("sign")), business_intent=bi,
                    text_len=len(text), intent_shape=_intent_shape(intent_raw))
    from agent_hook import utterance
    utt = utterance(sid, "invoke", None if bi else text, bi)
    reply = HOOK.handle(utt)
    req.note["reply_kind"] = reply.get("kind")
    return json_resp(build_intent_protocol(reply, sid, text if not bi else ""))


def _intent_shape(raw):
    try:
        return shape(json.loads(raw))
    except Exception:
        return None


@route("front", "GET", r"/.*")
def front_get(req):
    if "xiaobaoapispeaker" in req.host:
        return stubs.speaker_api(req)
    return json_resp({"code": "404", "desc": "replica: no route"}, 404)


@route("front", "POST", r"/.*")
def front_post(req):
    if "xiaobaoapispeaker" in req.host:
        return stubs.speaker_api(req)
    # any other jp-ovs business endpoint: acknowledge without side effect
    return json_resp({"code": "200", "sid": req.form.get("sid", "")})
