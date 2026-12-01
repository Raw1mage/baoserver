"""AgentHook (cloud/server-replica task 2.4, DD-8): handle(Utterance) -> Reply.

Built-in implementation: the static RuleTable in rules.json. An external agent (agent/voice-agent)
can replace it over HTTP: POST <agent_url> with the Utterance JSON, answer a Reply JSON. The external
call is optional and off by default; on any error the RuleTable answers.
"""
import json, os, re, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


class RuleTableHook:
    def __init__(self, path=os.path.join(HERE, "rules.json"), media_base=""):
        self.path, self.media_base = path, media_base
        self.reload()

    def reload(self):
        with open(self.path, encoding="utf-8") as f:
            self.t = json.load(f)

    def _fix(self, reply):
        r = dict(reply)
        if r.get("audio_url") and r["audio_url"].startswith("@media/"):
            r["audio_url"] = self.media_base.rstrip("/") + "/" + r["audio_url"][len("@media/"):]
        return r

    def handle(self, utt):
        bi = utt.get("business_intent")
        if bi:
            return self._fix(self.t.get("business", {}).get(bi, {"kind": "none"}))
        text = utt.get("text") or ""
        for rule in self.t.get("utterances", []):
            if re.search(rule["match"], text):
                return self._fix(rule["reply"])
        import nlu
        vol = nlu.parse_volume_command(text)
        if vol is not None:
            return self._fix(vol)
        if utt.get("source") == "asr":
            return self._fix(self.t.get("asr_default", {"kind": "none"}))
        return {"kind": "none"}


class HttpHook:
    """External AgentHook (agent/voice-agent). Falls back to the RuleTable on any failure."""

    def __init__(self, url, fallback, timeout=3.0):
        self.url, self.fallback, self.timeout = url, fallback, timeout

    def handle(self, utt):
        try:
            req = urllib.request.Request(self.url, json.dumps(utt, ensure_ascii=False).encode("utf-8"),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except Exception:
            return self.fallback.handle(utt)


def utterance(sid, source, text=None, business_intent=None, audio_ref=None):
    return {"sid": sid, "source": source, "text": text, "audio_ref": audio_ref,
            "business_intent": business_intent,
            "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
