"""AgentHook interface and built-in RuleTable/Http hooks (seeded from server/replica/agent_hook.py)."""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable
import urllib.request

from baoserver.core.config import DEFAULT_RULES_PATH
from baoserver.core.rules import parse_device_command


class RuleTableHook:
    """Regex/JSON rule table hook with injected device-command parser callback (A41)."""

    def __init__(
        self,
        path: str = DEFAULT_RULES_PATH,
        media_base: str = "",
        *,
        command_parser_fn: Callable[[str], dict[str, Any] | None] | None = None,
    ):
        self.path, self.media_base = path, media_base
        self._command_parser = command_parser_fn or parse_device_command
        self.reload()

    def reload(self) -> None:
        with open(self.path, encoding="utf-8") as f:
            self.t = json.load(f)

    def _fix(self, reply: dict[str, Any]) -> dict[str, Any]:
        r = dict(reply)
        if r.get("audio_url") and r["audio_url"].startswith("@media/"):
            r["audio_url"] = self.media_base.rstrip("/") + "/" + r["audio_url"][len("@media/") :]
        return r

    def handle(self, utt: dict[str, Any]) -> dict[str, Any]:
        bi = utt.get("business_intent")
        if bi:
            return self._fix(self.t.get("business", {}).get(bi, {"kind": "none"}))
        text = utt.get("text") or ""
        for rule in self.t.get("utterances", []):
            if re.search(rule["match"], text):
                return self._fix(rule["reply"])
        cmd = self._command_parser(text)
        if cmd is not None:
            return self._fix(cmd)
        if utt.get("source") == "asr":
            return self._fix(self.t.get("asr_default", {"kind": "none"}))
        return {"kind": "none"}


class HttpHook:
    """External AgentHook. Falls back to the RuleTable on any failure."""

    def __init__(self, url: str, fallback: RuleTableHook, timeout: float = 3.0):
        self.url, self.fallback, self.timeout = url, fallback, timeout

    def handle(self, utt: dict[str, Any]) -> dict[str, Any]:
        try:
            req = urllib.request.Request(
                self.url,
                json.dumps(utt, ensure_ascii=False).encode("utf-8"),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except Exception:
            return self.fallback.handle(utt)


def utterance(
    sid: str,
    source: str,
    text: str | None = None,
    business_intent: str | None = None,
    audio_ref: str | None = None,
) -> dict[str, Any]:
    return {
        "sid": sid,
        "source": source,
        "text": text,
        "audio_ref": audio_ref,
        "business_intent": business_intent,
        "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
