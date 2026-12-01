"""A4 h2tts stub (cloud/server-replica task 2.7) + push text-query (DD-11 fallback for M1-a).

/text2audio (protocol-notes §6 & §9, com/orion/a/b/c.java:58-98,160-186): a non-JSON Content-Type answer is
split on "--" + "--BD**TTS++LIB" (the client prepends "--" to the boundary constant), giving
  SEP + json{err_no:0, sn, idx, percent} + SEP + audio + SEP.
For aue=2 (default in TTSPlayer), audio is Kratos-framed 16 kHz mono Opus (44 00 00 00 + >II plen/rng + pkt).
idx -1 marks the single/last segment.

/text-asr/v1 (orion/kratos/blades/inversecontrol/b.java:18-30, a.java:69-93): JSON body {text, sid, ...};
the response is parsed as orion.kratos.blades.asr.a.c, and asr_content.resource (a JSON string) becomes the
IntentProtocol that is dispatched as a Directive (inversecontrol/a.java:139-144).
"""
import json
import re
import urllib.parse
from front import route, Response, json_resp
import nlu
from agent_hook import utterance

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
    req.note.update(idx=f.get("idx"), tex_len=len(f.get("tex", "")), tex_decoded_len=len(tex),
                    aue=f.get("aue"), rate=f.get("rate"))
    if BACKEND and hasattr(BACKEND, "synthesize_tts"):
        audio, meta = BACKEND.synthesize_tts(tex, f)
        req.note.update(meta)
    else:
        audio = BACKEND.synthesize(tex, f) if BACKEND else b""
    head = json.dumps({"err_no": 0, "sn": f.get("sn", ""), "idx": -1, "percent": 100}).encode()
    return Response(200, SEP + head + SEP + audio + SEP, "multipart/form-data; boundary=--BD**TTS++LIB")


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
    return json_resp({"asr_param": {"sid": sid, "err_no": 0, "status": 3, "end_flag": 1, "cpid": 0,
                                    "single_round_sn": "", "single_round_end_flag": 1},
                      "asr_content": {"nbest": [text], "resource": json.dumps(ip, ensure_ascii=False), "backend": ""}})
