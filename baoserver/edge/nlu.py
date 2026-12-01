"""NLU core: /intent/invoke on jp-ovs, speaker API on jp-xiaobaoapispeaker (seeded from server/replica/nlu.py)."""
from __future__ import annotations

import json
import re

from baoserver.agent.hook import utterance
from baoserver.core.rules import parse_device_command, parse_volume_command
from baoserver.edge import stubs
from baoserver.edge.http1 import json_resp, route, shape

HOOK = None  # set by baoserver.main
LABEL_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")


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
        ip["answer"] = {
            "type": "A",
            "audio": reply["audio_url"],
            "text": reply.get("text") or "",
            "needHistoryReport": False,
        }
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
    req.note.update(
        sign_present=bool(f.get("sign")),
        business_intent=bi,
        text_len=len(text),
        intent_shape=_intent_shape(intent_raw),
    )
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
    return json_resp({"code": "200", "sid": req.form.get("sid", "")})
