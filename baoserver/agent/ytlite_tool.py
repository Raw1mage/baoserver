"""Voice turn ytlite policy enforcement, personalized RSS/topic routing, and blocklist filtering (A4)."""
from __future__ import annotations

from dataclasses import dataclass
import inspect
import re
import time
from typing import Any, Callable, Sequence

from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import TurnReply
from baoserver.portal.media_prefs import MediaPrefsStore
from baoserver.providers.media.ytlite import MediaTrack, YtliteError

YTLITE_DISABLED_SPOKEN = "抱歉，音樂串流服務目前未啟用。"
YTLITE_MEMBER_DENIED_SPOKEN = "抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。"
YTLITE_ALL_BLOCKED_SPOKEN = "抱歉，符合的內容已被您的媒體封鎖清單過濾。"

_SPOKEN_STRIP_RX = re.compile(r"[\x00-\x1f\x7f]")
_SPACE_COLLAPSE_RX = re.compile(r"\s+")


def _default_clean_spoken(text: str) -> str:
    return _SPOKEN_STRIP_RX.sub(" ", str(text or "")).strip()


def _norm_query_variants(text: str) -> tuple[str, str]:
    clean = _SPACE_COLLAPSE_RX.sub(" ", str(text or "").strip()).casefold()
    compact = _SPACE_COLLAPSE_RX.sub("", clean)
    return clean, compact


@dataclass(frozen=True)
class YtliteTurnPolicy:
    """Per-turn resolved ytlite entitlement, personalization prefs, and runtime flags (A4)."""

    enabled: bool
    access_allowed: bool
    refusal_text: str = ""
    public_base_url: str = "http://192.168.50.12"
    announce_track_title: bool = True
    denial_reason: str = ""
    policy_source: str = "local"
    owner_user_id: str = ""
    favorite_channels: tuple[dict[str, Any], ...] = ()
    favorite_topics: tuple[dict[str, Any], ...] = ()
    blocked_rules: tuple[dict[str, Any], ...] = ()

    @property
    def is_permitted(self) -> bool:
        return bool(self.enabled and self.access_allowed)


def format_media_prefs_prompt_hint(policy: YtliteTurnPolicy) -> str:
    """Render compact favorite channel and topic hints for LLM voice turn prompts."""
    if not policy.is_permitted:
        return ""
    lines: list[str] = []
    if policy.favorite_channels:
        ch_items: list[str] = []
        ordered_ch = sorted(policy.favorite_channels, key=lambda c: (0 if c.get("pinned") else 1))
        for ch in ordered_ch[:12]:
            alias = str(ch.get("alias") or "").strip()
            title = str(ch.get("title") or "").strip()
            if alias and title and alias.casefold() != title.casefold():
                ch_items.append(f"{alias}({title})")
            elif alias or title:
                ch_items.append(alias or title)
        if ch_items:
            lines.append(
                "使用者收藏頻道："
                + "、".join(ch_items)
                + "（點播這些頻道時，play_audio_program 的 query 請直接填入對應頻道別名或名稱）。"
            )
    if policy.favorite_topics:
        tp_items: list[str] = []
        ordered_tp = sorted(policy.favorite_topics, key=lambda t: (0 if t.get("pinned") else 1))
        for tp in ordered_tp[:12]:
            tname = str(tp.get("topic_name") or "").strip()
            if tname:
                tp_items.append(tname)
        if tp_items:
            lines.append(
                "使用者收藏主題："
                + "、".join(tp_items)
                + "（點播這些主題時，play_audio_program 的 query 請直接填入對應主題名稱）。"
            )
    return "\n".join(lines)


def _match_favorite_channel(query: str, channels: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    if not query or not channels:
        return None
    q_clean, q_compact = _norm_query_variants(query)
    if not q_clean:
        return None
    ordered = sorted(channels, key=lambda c: (0 if c.get("pinned") else 1))

    # Pass 1: exact match on alias, title, handle, or channel_id
    for ch in ordered:
        candidates = [
            str(ch.get("alias") or ""),
            str(ch.get("title") or ""),
            str(ch.get("channel_handle") or ""),
            str(ch.get("channel_handle") or "").lstrip("@"),
            str(ch.get("channel_id") or ""),
        ]
        for cand in candidates:
            c_clean, c_compact = _norm_query_variants(cand)
            if c_clean and (q_clean == c_clean or q_compact == c_compact):
                return ch

    # Pass 2: substring containment (prefer pinned, then longer matching name)
    sub_matches: list[tuple[int, int, dict[str, Any]]] = []
    for ch in ordered:
        pin_rank = 0 if ch.get("pinned") else 1
        for cand in (str(ch.get("alias") or ""), str(ch.get("title") or ""), str(ch.get("channel_handle") or "").lstrip("@")):
            c_clean, c_compact = _norm_query_variants(cand)
            if len(c_compact) >= 2 and (c_clean in q_clean or c_compact in q_compact):
                sub_matches.append((pin_rank, -len(c_compact), ch))
                break
    if sub_matches:
        sub_matches.sort(key=lambda item: (item[0], item[1]))
        return sub_matches[0][2]
    return None


def _match_favorite_topic(query: str, topics: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    if not query or not topics:
        return None
    q_clean, q_compact = _norm_query_variants(query)
    if not q_clean:
        return None
    ordered = sorted(topics, key=lambda t: (0 if t.get("pinned") else 1))

    for tp in ordered:
        t_clean, t_compact = _norm_query_variants(str(tp.get("topic_name") or ""))
        if t_clean and (q_clean == t_clean or q_compact == t_compact):
            return tp

    sub_matches: list[tuple[int, int, dict[str, Any]]] = []
    for tp in ordered:
        pin_rank = 0 if tp.get("pinned") else 1
        t_clean, t_compact = _norm_query_variants(str(tp.get("topic_name") or ""))
        if len(t_compact) >= 2 and (t_clean in q_clean or t_compact in q_compact):
            sub_matches.append((pin_rank, -len(t_compact), tp))
    if sub_matches:
        sub_matches.sort(key=lambda item: (item[0], item[1]))
        return sub_matches[0][2]
    return None


def _apply_topic_filters(
    tracks: Sequence[MediaTrack],
    *,
    skip_live: bool,
    min_duration_s: int,
    max_duration_s: int,
) -> tuple[list[MediaTrack], bool]:
    """Enforce topic live/duration presets locally when backend doesn't filter them."""
    out: list[MediaTrack] = []
    saw_live = False
    for tr in tracks:
        if tr.live_now and skip_live:
            saw_live = True
            continue
        dur = int(getattr(tr, "length_seconds", 0) or 0)
        if min_duration_s > 0 and not tr.live_now and dur < min_duration_s:
            continue
        if max_duration_s > 0 and not tr.live_now and dur > max_duration_s:
            continue
        out.append(tr)
    return out, saw_live


def _search_with_optional_filters(
    ytlite_client: Any,
    query: str,
    *,
    skip_live: bool | None = None,
    min_duration_s: int | None = None,
    max_duration_s: int | None = None,
) -> list[MediaTrack]:
    if skip_live is None and min_duration_s is None and max_duration_s is None:
        return list(ytlite_client.search(query))
    kwargs: dict[str, Any] = {}
    try:
        params = inspect.signature(ytlite_client.search).parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if (accepts_kw or "skip_live" in params) and skip_live is not None:
            kwargs["skip_live"] = skip_live
        if (accepts_kw or "min_duration_s" in params) and min_duration_s is not None:
            kwargs["min_duration_s"] = min_duration_s
        if (accepts_kw or "max_duration_s" in params) and max_duration_s is not None:
            kwargs["max_duration_s"] = max_duration_s
    except (TypeError, ValueError):
        pass
    return list(ytlite_client.search(query, **kwargs))


def resolve_turn_ytlite_policy(
    request: Any = None,
    *,
    policy_fn: Callable[[Any], Any] | None = None,
    static_enabled: bool = False,
    static_public_base_url: str = "http://192.168.50.12",
) -> YtliteTurnPolicy:
    """Resolve whether ytlite is enabled and permitted for this turn/device."""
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
    log_fn: Callable[[dict[str, Any]], None] | None = None,
) -> TurnReply:
    """Execute play_audio_program with personalized RSS/topic routing, blocklist filtering, and queuing."""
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

    route_kind = "raw_search"
    matched_channel = _match_favorite_channel(query, policy.favorite_channels)
    matched_topic = None if matched_channel is not None else _match_favorite_topic(query, policy.favorite_topics)

    t0 = time.monotonic()
    raw_tracks: list[MediaTrack] = []
    try:
        if matched_channel is not None and callable(getattr(ytlite_client, "fetch_channel_videos", None)):
            route_kind = "rss_fast_path"
            raw_tracks = list(ytlite_client.fetch_channel_videos(str(matched_channel["channel_id"])))
        elif matched_topic is not None:
            route_kind = "topic_expand"
            eff_query = str(matched_topic.get("query_text") or "").strip() or query
            t_skip = bool(matched_topic.get("skip_live", True))
            t_min = max(0, int(matched_topic.get("min_duration_s") or 0))
            t_max = max(0, int(matched_topic.get("max_duration_s") or 0))
            found_tracks = _search_with_optional_filters(
                ytlite_client,
                eff_query,
                skip_live=t_skip,
                min_duration_s=t_min,
                max_duration_s=t_max,
            )
            raw_tracks, saw_live = _apply_topic_filters(
                found_tracks,
                skip_live=t_skip,
                min_duration_s=t_min,
                max_duration_s=t_max,
            )
            if not raw_tracks and saw_live:
                raise YtliteError("live_only", f"only live streams found for topic {eff_query!r}", http_status=422)
        else:
            raw_tracks = list(ytlite_client.search(query))

        latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
        if record_search_fn is not None:
            record_search_fn(True, latency_ms, len(raw_tracks), None)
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

    filtered_tracks, blocked_count = MediaPrefsStore.filter_tracks(raw_tracks, policy.blocked_rules)
    if log_fn is not None:
        try:
            log_fn(
                {
                    "kind": "ytlite.voice.personalized",
                    "device_id": device_id,
                    "owner_user_id": policy.owner_user_id,
                    "route_kind": route_kind,
                    "blocked_filtered_count": blocked_count,
                    "queued_count": len(filtered_tracks),
                }
            )
        except Exception:
            pass

    if raw_tracks and not filtered_tracks:
        return TurnReply(
            speak_text=YTLITE_ALL_BLOCKED_SPOKEN,
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    if not filtered_tracks:
        return TurnReply(
            speak_text=f"抱歉，找不到「{query}」相關的歌曲或節目。",
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    track, token, has_next = media_queue.set_queue(device_id, filtered_tracks)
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
    "YTLITE_ALL_BLOCKED_SPOKEN",
    "YTLITE_DISABLED_SPOKEN",
    "YTLITE_MEMBER_DENIED_SPOKEN",
    "YtliteTurnPolicy",
    "execute_play_audio_program",
    "format_media_prefs_prompt_hint",
    "resolve_turn_ytlite_policy",
]
