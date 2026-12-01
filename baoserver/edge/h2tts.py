"""h2tts edge handler: jp-h2tts /text2audio and xb.asr /text-asr/v1 (seeded from server/replica/h2tts.py)."""
from __future__ import annotations

import json
import re
import urllib.parse

from baoserver.agent.hook import utterance
from baoserver.edge import nlu
from baoserver.edge.http1 import Response, json_resp, route

BACKEND = None
SEP = b"----BD**TTS++LIB"
_PCT_HEX = re.compile(r"%[0-9A-Fa-f]{2}")
_COD_CHARSET = {"0": "gb18030", "1": "big5", "2": "utf-8"}


def _decode_tex(raw_tex, cod):
    if not raw_tex:
        return ""
    if _PCT_HEX.search(raw_tex) or "+" in raw_tex:
        cs = _COD_CHARSET.get(str(cod or "2"), "utf-8")
        return urllib.parse.unquote_plus(raw_tex, encoding=cs, errors="replace")
    return raw_tex


@route("tts", "POST", r"/text2audio")
def text2audio(req):
    f = req.form
    tex = _decode_tex(f.get("tex", ""), f.get("cod", "2"))
    req.note.update(
        idx=f.get("idx"),
        tex_len=len(f.get("tex", "")),
        tex_decoded_len=len(tex),
        aue=f.get("aue"),
        rate=f.get("rate"),
    )
    if BACKEND and hasattr(BACKEND, "synthesize_tts"):
        audio, meta = BACKEND.synthesize_tts(tex, f)
        req.note.update(meta)
    else:
        audio = BACKEND.synthesize(tex, f) if BACKEND else b""
    head = json.dumps({"err_no": 0, "sn": f.get("sn", ""), "idx": -1, "percent": 100}).encode()
    return Response(
        200,
        SEP + head + SEP + audio + SEP,
        "multipart/form-data; boundary=--BD**TTS++LIB",
    )


@route("tts", "POST", r"/text-asr/v1")
def text_asr(req):
    try:
        body = json.loads(req.body or b"{}")
    except Exception:
        body = {}
    sid, text = str(body.get("sid", "")), body.get("text") or ""
    req.note.update(json_keys=sorted(body), text_len=len(text))
    reply = nlu.HOOK.handle(utterance(sid, "text_query", text))
    req.note["reply_kind"] = reply.get("kind")
    ip = nlu.build_intent_protocol(reply, sid, text)
    return json_resp(
        {
            "asr_param": {
                "sid": sid,
                "err_no": 0,
                "status": 3,
                "end_flag": 1,
                "cpid": 0,
                "single_round_sn": "",
                "single_round_end_flag": 1,
            },
            "asr_content": {
                "nbest": [text],
                "resource": json.dumps(ip, ensure_ascii=False),
                "backend": "",
            },
        }
    )
