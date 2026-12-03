"""Voice turn ytlite policy enforcement and play_audio_program executor (A4)."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable

from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import TurnReply
from baoserver.providers.media.ytlite import YtliteError

YTLITE_DISABLED_SPOKEN = "抱歉，音樂串流服務目前未啟用。"
YTLITE_MEMBER_DENIED_SPOKEN = "抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。"

_SPOKEN_STRIP_RX = re.compile(r"[\x00-\x1f\x7f]")


def _default_clean_spoken(text: str) -> str:
    return _SPOKEN_STRIP_RX.sub(" ", str(text or "")).strip()


@dataclass(frozen=True)
class YtliteTurnPolicy:
    """Per-turn resolved ytlite entitlement and runtime flags (extensible DD-1 seam)."""

    enabled: bool
    access_allowed: bool
    refusal_text: str = ""
    public_base_url: str = "http://192.168.50.12"
    announce_track_title: bool = True
    denial_reason: str = ""
    policy_source: str = "local"

    @property
    def is_permitted(self) -> bool:
        return bool(self.enabled and self.access_allowed)


def resolve_turn_ytlite_policy(
    request: Any = None,
    *,
    policy_fn: Callable[[Any], Any] | None = None,
    static_enabled: bool = False,
    static_public_base_url: str = "http://192.168.50.12",
) -> YtliteTurnPolicy:
    """Resolve whether ytlite is enabled and permitted for this turn/device.

    Kept as a clean policy seam so future unified ytlite+baoserver membership tracks can
    evaluate per-user/account entitlement without changing DB schema or caller contracts.
    """
    pub = (static_public_base_url or "http://192.168.50.12").strip().rstrip("/")
    if policy_fn is not None:
        res = policy_fn(request)
        if isinstance(res, YtliteTurnPolicy):
            return res
        if isinstance(res, tuple):
            enabled = bool(res[0])
            allowed = bool(res[1])
            refusal = str(res[2] or "") if len(res) >= 3 else ""
            res_pub = (str(res[3] or pub) if len(res) >= 4 else pub).strip().rstrip("/")
            announce = bool(res[4]) if len(res) >= 5 else True
            reason = str(res[5] or "") if len(res) >= 6 else ("" if (enabled and allowed) else ("disabled" if not enabled else "member_owner_only"))
            return YtliteTurnPolicy(
                enabled=enabled,
                access_allowed=allowed,
                refusal_text=refusal,
                public_base_url=res_pub or pub,
                announce_track_title=announce,
                denial_reason=reason,
            )
    return YtliteTurnPolicy(
        enabled=bool(static_enabled),
        access_allowed=bool(static_enabled),
        refusal_text="" if static_enabled else YTLITE_DISABLED_SPOKEN,
        public_base_url=pub,
        announce_track_title=True,
        denial_reason="" if static_enabled else "disabled",
        policy_source="legacy_static",
    )


def execute_play_audio_program(
    args: dict[str, Any],
    *,
    device_id: str,
    policy: YtliteTurnPolicy,
    ytlite_client: Any,
    media_queue: Any,
    record_search_fn: Callable[..., None] | None = None,
    record_denial_fn: Callable[[str], None] | None = None,
    clean_spoken_fn: Callable[[str], str] | None = None,
) -> TurnReply:
    """Execute play_audio_program under live policy, recording telemetry and queueing tracks."""
    cleaner = clean_spoken_fn or _default_clean_spoken
    if not policy.enabled or ytlite_client is None or media_queue is None:
        if record_denial_fn is not None:
            record_denial_fn("disabled")
        return TurnReply(
            speak_text=policy.refusal_text or YTLITE_DISABLED_SPOKEN,
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )
    if not policy.access_allowed:
        if record_denial_fn is not None:
            record_denial_fn(policy.denial_reason or "member_owner_only")
        return TurnReply(
            speak_text=policy.refusal_text or YTLITE_MEMBER_DENIED_SPOKEN,
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    query = str(args.get("query") or "").strip()
    if not query:
        return TurnReply(
            speak_text="請告訴我想播放的歌曲或節目名稱。",
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    import time

    t0 = time.monotonic()
    try:
        tracks = ytlite_client.search(query)
        latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
        if record_search_fn is not None:
            record_search_fn(True, latency_ms, len(tracks), None)
    except YtliteError as exc:
        latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
        if record_search_fn is not None:
            record_search_fn(False, latency_ms, 0, exc.code)
        if exc.code == "live_only":
            spoken = f"抱歉，目前「{query}」只有直播串流，暫時不支援播放。"
        else:
            spoken = "抱歉，音樂串流服務暫時無法使用，請稍後再試。"
        return TurnReply(
            speak_text=spoken,
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    if not tracks:
        return TurnReply(
            speak_text=f"抱歉，找不到「{query}」相關的歌曲或節目。",
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    track, token, has_next = media_queue.set_queue(device_id, tracks)
    pub_base = (policy.public_base_url or "http://192.168.50.12").strip().rstrip("/")
    audio_url = f"{pub_base}/ainirobot/yt/{token}.m4a"
    if policy.announce_track_title:
        spoken = cleaner(f"為您播放{track.title}") or "為您播放音樂"
    else:
        spoken = "為您播放音樂"
    return TurnReply(
        speak_text=spoken,
        commands=[],
        session="end_session",
        audio_url=audio_url,
        domain="music",
        intent="play_audio",
        has_next=has_next,
    )


__all__ = [
    "YTLITE_DISABLED_SPOKEN",
    "YTLITE_MEMBER_DENIED_SPOKEN",
    "YtliteTurnPolicy",
    "execute_play_audio_program",
    "resolve_turn_ytlite_policy",
]
