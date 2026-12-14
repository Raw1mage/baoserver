"""Voice turn ytlite policy, playlist/play-mode synergy, RSS/topic routing, and blocklist ports (A43)."""
from __future__ import annotations

from dataclasses import dataclass, replace
import inspect
import re
import time
from typing import Any, Callable, Sequence

from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.media_models import MediaTrack, VALID_PLAY_MODES
from baoserver.core.turns import TurnReply
from baoserver.providers.media.ytlite import YtliteError

YTLITE_DISABLED_SPOKEN = "抱歉，音樂串流服務目前未啟用。"
YTLITE_MEMBER_DENIED_SPOKEN = "抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。"
YTLITE_ALL_BLOCKED_SPOKEN = "抱歉，符合的內容已被您的媒體封鎖清單過濾。"

PLAY_MODE_ALIASES: dict[str, str] = {
    "sequential": "sequential",
    "order": "sequential",
    "normal": "sequential",
    "順序": "sequential",
    "順序播放": "sequential",
    "顺序": "sequential",
    "顺序播放": "sequential",
    "repeat_all": "repeat_all",
    "loop_all": "repeat_all",
    "loop": "repeat_all",
    "all": "repeat_all",
    "全部循環": "repeat_all",
    "列表循環": "repeat_all",
    "清單循環": "repeat_all",
    "循環播放": "repeat_all",
    "全部循环": "repeat_all",
    "列表循环": "repeat_all",
    "清单循环": "repeat_all",
    "循环播放": "repeat_all",
    "repeat_one": "repeat_one",
    "single_loop": "repeat_one",
    "loop_one": "repeat_one",
    "single": "repeat_one",
    "one": "repeat_one",
    "單曲循環": "repeat_one",
    "單曲重複": "repeat_one",
    "单曲循环": "repeat_one",
    "单曲重复": "repeat_one",
    "shuffle": "shuffle",
    "random": "shuffle",
    "隨機": "shuffle",
    "隨機播放": "shuffle",
    "隨機模式": "shuffle",
    "洗牌": "shuffle",
    "随机": "shuffle",
    "随机播放": "shuffle",
    "随机模式": "shuffle",
}

PLAY_MODE_SPOKEN: dict[str, str] = {
    "sequential": "順序播放",
    "repeat_all": "全部循環",
    "repeat_one": "單曲循環",
    "shuffle": "隨機播放",
}

_SPOKEN_STRIP_RX = re.compile(r"[\x00-\x1f\x7f]")
_SPACE_COLLAPSE_RX = re.compile(r"\s+")
_PURE_MODE_RX = re.compile(
    r"^(?:請|请|幫我|帮我)?\s*(?:把播放模式|播放模式)?\s*"
    r"(?:切換(?:成|為|到)?|切换(?:成|为|到)?|改(?:成|為|為)?|設(?:成|為)?|设(?:成|为)?|開啟|开启|用)?"
    r"\s*(單曲循環|單曲重複|單曲循环|單曲重复|全部循環|列表循環|清單循環|循環播放|全部循环|列表循环|清单循环|循环播放|隨機播放|隨機|随机播放|随机|順序播放|順序|顺序播放|顺序)"
    r"\s*(?:模式)?\s*[。！!？?]*$"
)
_INLINE_MODE_TOKEN_RX = re.compile(
    r"(單曲循環|單曲重複|单曲循环|单曲重复|全部循環|列表循環|清單循環|循環播放|全部循环|列表循环|清单循环|循环播放|隨機播放|随机播放|順序播放|顺序播放)"
)
_PLAY_PREFIX_RX = re.compile(r"^(?:請|请|幫我|帮我)?\s*(?:使用|用)?\s*(?:播放|播|來首|来首|聽|听)\s*")


def _default_clean_spoken(text: str) -> str:
    return _SPOKEN_STRIP_RX.sub(" ", str(text or "")).strip()


def _norm_query_variants(text: str) -> tuple[str, str]:
    clean = _SPACE_COLLAPSE_RX.sub(" ", str(text or "").strip()).casefold()
    compact = _SPACE_COLLAPSE_RX.sub("", clean)
    return clean, compact


def filter_blocked_tracks(tracks: Sequence[MediaTrack], blocks: Sequence[dict[str, Any]]) -> tuple[list[MediaTrack], int]:
    """Pure blocklist track filter decoupled from portal storage (A43)."""
    if not blocks:
        return list(tracks), 0
    blocked_cids = {str(b.get("pattern") or "").strip() for b in blocks if b.get("block_type") == "channel"}
    blocked_kws = [
        str(b.get("pattern") or "").strip().casefold()
        for b in blocks
        if b.get("block_type") == "keyword" and str(b.get("pattern") or "").strip()
    ]
    kept: list[MediaTrack] = []
    filtered = 0
    for tr in tracks:
        if tr.author_id and tr.author_id in blocked_cids:
            filtered += 1
            continue
        hay = f"{tr.title}\n{tr.author}".casefold()
        if any(kw in hay for kw in blocked_kws):
            filtered += 1
            continue
        kept.append(tr)
    return kept, filtered


def normalize_play_mode(raw: str | None) -> str | None:
    """Normalize English/Mandarin play mode phrases into `VALID_PLAY_MODES` or None."""
    text = str(raw or "").strip()
    if not text:
        return None
    low = _SPACE_COLLAPSE_RX.sub("", text.casefold())
    if low in PLAY_MODE_ALIASES:
        return PLAY_MODE_ALIASES[low]
    if low in VALID_PLAY_MODES:
        return low
    for token in sorted(PLAY_MODE_ALIASES.keys(), key=len, reverse=True):
        if len(token) >= 2 and token in low:
            return PLAY_MODE_ALIASES[token]
    return None


def match_play_mode_fast_path(text: str) -> str | None:
    """Match pure play-mode toggle utterances deterministically (`單曲循環`/`隨機播放`/etc.)."""
    m = _PURE_MODE_RX.match(str(text or "").strip())
    if not m:
        return None
    return normalize_play_mode(m.group(1))


@dataclass(frozen=True)
class YtliteTurnPolicy:
    """Per-turn resolved ytlite entitlement, personalization prefs, playlists, and runtime flags (A4)."""

    enabled: bool
    access_allowed: bool
    refusal_text: str = ""
    public_base_url: str = "http://192.168.50.12"
    announce_track_title: bool = False
    denial_reason: str = ""
    policy_source: str = "local"
    owner_user_id: str = ""
    favorite_channels: tuple[dict[str, Any], ...] = ()
    favorite_topics: tuple[dict[str, Any], ...] = ()
    blocked_rules: tuple[dict[str, Any], ...] = ()
    saved_playlists: tuple[dict[str, Any], ...] = ()

    @property
    def is_permitted(self) -> bool:
        return bool(self.enabled and self.access_allowed)


def _format_entry_label(entry: dict[str, Any], primary_key: str, secondary_key: str) -> str:
    a, b = str(entry.get(primary_key) or "").strip(), str(entry.get(secondary_key) or "").strip()
    if a and b and a.casefold() != b.casefold():
        return f"{a}({b})"
    return a or b


def format_media_prefs_prompt_hint(
    policy: YtliteTurnPolicy,
    *,
    extra_playlists: Sequence[dict[str, Any]] = (),
) -> str:
    """Render compact favorite channel, topic, and saved playlist hints for LLM voice prompts."""
    if not policy.is_permitted:
        return ""
    lines: list[str] = []
    if policy.favorite_channels:
        ordered_ch = sorted(policy.favorite_channels, key=lambda c: (0 if c.get("pinned") else 1))
        ch_items = [lbl for ch in ordered_ch[:12] if (lbl := _format_entry_label(ch, "alias", "title"))]
        if ch_items:
            lines.append("使用者收藏頻道：" + "、".join(ch_items) + "（點播這些頻道時，play_audio_program 的 query 請直接填入對應頻道別名或名稱）。")
    if policy.favorite_topics:
        ordered_tp = sorted(policy.favorite_topics, key=lambda t: (0 if t.get("pinned") else 1))
        tp_items = [tname for tp in ordered_tp[:12] if (tname := str(tp.get("topic_name") or "").strip())]
        if tp_items:
            lines.append("使用者收藏主題：" + "、".join(tp_items) + "（點播這些主題時，play_audio_program 的 query 請直接填入對應主題名稱）。")
    playlists = policy.saved_playlists or tuple(extra_playlists or ())
    if playlists:
        pl_items = [lbl for pl in playlists[:12] if (lbl := _format_entry_label(pl, "alias", "name") or _format_entry_label(pl, "name", "title"))]
        if pl_items:
            lines.append("使用者已儲存播放清單：" + "、".join(pl_items) + "（點播清單時請呼叫 play_audio_program 並填入清單名稱/別名與可選 play_mode）。")
    return "\n".join(lines)


def _match_named_entry(
    query: str,
    entries: Sequence[dict[str, Any]],
    exact_keys: tuple[str, ...],
    sub_keys: tuple[str, ...],
    *,
    strip_at: bool = False,
) -> dict[str, Any] | None:
    if not query or not entries:
        return None
    q_clean, q_compact = _norm_query_variants(query)
    if not q_clean:
        return None
    ordered = sorted(entries, key=lambda e: (0 if e.get("pinned") else 1))
    for entry in ordered:
        for k in exact_keys:
            raw = str(entry.get(k) or "")
            vals = (raw, raw.lstrip("@")) if strip_at else (raw,)
            for cand in vals:
                c_clean, c_compact = _norm_query_variants(cand)
                if c_clean and (q_clean == c_clean or q_compact == c_compact):
                    return entry
    sub_matches: list[tuple[int, int, dict[str, Any]]] = []
    for entry in ordered:
        pin_rank = 0 if entry.get("pinned") else 1
        for k in sub_keys:
            raw = str(entry.get(k) or "")
            cand = raw.lstrip("@") if strip_at else raw
            c_clean, c_compact = _norm_query_variants(cand)
            if (len(c_compact) >= 4 or (len(c_compact) >= 2 and len(c_compact) * 2 >= len(q_compact))) and (
                c_clean in q_clean or c_compact in q_compact
            ):
                sub_matches.append((pin_rank, -len(c_compact), entry))
                break
    if sub_matches:
        sub_matches.sort(key=lambda item: (item[0], item[1]))
        return sub_matches[0][2]
    return None


def _match_favorite_channel(query: str, channels: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    return _match_named_entry(query, channels, ("alias", "title", "channel_handle", "channel_id"), ("alias", "title", "channel_handle"), strip_at=True)


def _match_favorite_topic(query: str, topics: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    return _match_named_entry(query, topics, ("topic_name",), ("topic_name",))


def _match_saved_playlist(query: str, playlists: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    return _match_named_entry(query, playlists, ("alias", "name", "title", "playlist_id"), ("alias", "name", "title"))


def _apply_topic_filters(
    tracks: Sequence[MediaTrack], *, skip_live: bool, min_duration_s: int, max_duration_s: int
) -> tuple[list[MediaTrack], bool]:
    """Enforce topic live/duration presets locally when backend doesn't filter them."""
    out: list[MediaTrack] = []
    saw_live = False
    for tr in tracks:
        if tr.live_now and skip_live:
            saw_live = True
            continue
        dur = int(getattr(tr, "length_seconds", 0) or 0)
        if (min_duration_s > 0 and not tr.live_now and dur < min_duration_s) or (max_duration_s > 0 and not tr.live_now and dur > max_duration_s):
            continue
        out.append(tr)
    return out, saw_live


def _call_with_supported_kwargs(fn: Callable[..., Any], *pos_args: Any, **opt_kwargs: Any) -> Any:
    kwargs: dict[str, Any] = {}
    try:
        params = inspect.signature(fn).parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        for k, v in opt_kwargs.items():
            if v is not None and (accepts_kw or k in params):
                kwargs[k] = v
    except (TypeError, ValueError):
        pass
    return fn(*pos_args, **kwargs)


def _coerce_tracks(items: Sequence[Any]) -> list[MediaTrack]:
    out: list[MediaTrack] = []
    for item in items:
        if isinstance(item, MediaTrack):
            out.append(item)
        elif isinstance(item, dict) and str(item.get("video_id") or "").strip():
            out.append(MediaTrack.from_dict(item))
    return out


def resolve_saved_playlists(
    policy: YtliteTurnPolicy,
    playlist_provider_fn: Callable[..., Any] | None,
    device_id: str,
) -> tuple[dict[str, Any], ...]:
    """Return `policy.saved_playlists` or query `playlist_provider_fn` when empty."""
    if policy.saved_playlists:
        return policy.saved_playlists
    if playlist_provider_fn is None:
        return ()
    try:
        res = _call_with_supported_kwargs(playlist_provider_fn, owner_user_id=policy.owner_user_id, device_id=device_id)
        if isinstance(res, Sequence) and not isinstance(res, (str, bytes)):
            pls = [dict(x) for x in res if isinstance(x, dict) and (x.get("playlist_id") or x.get("name") or x.get("alias"))]
            return tuple(pls)
    except Exception:
        pass
    return ()


def resolve_turn_ytlite_policy(
    request: Any = None,
    *,
    policy_fn: Callable[[Any], Any] | None = None,
    playlist_provider_fn: Callable[..., Any] | None = None,
    static_enabled: bool = False,
    static_public_base_url: str = "http://192.168.50.12",
) -> YtliteTurnPolicy:
    """Resolve whether ytlite is enabled and permitted for this turn/device."""
    pub = (static_public_base_url or "http://192.168.50.12").strip().rstrip("/")
    pol: YtliteTurnPolicy | None = None
    if policy_fn is not None:
        res = policy_fn(request)
        if isinstance(res, YtliteTurnPolicy):
            pol = res
        elif isinstance(res, tuple):
            enabled, allowed = bool(res[0]), bool(res[1])
            refusal = str(res[2] or "") if len(res) >= 3 else ""
            res_pub = (str(res[3] or pub) if len(res) >= 4 else pub).strip().rstrip("/")
            announce = bool(res[4]) if len(res) >= 5 else False
            reason = str(res[5] or "") if len(res) >= 6 else ("" if (enabled and allowed) else ("disabled" if not enabled else "member_owner_only"))
            pol = YtliteTurnPolicy(
                enabled=enabled, access_allowed=allowed, refusal_text=refusal,
                public_base_url=res_pub or pub, announce_track_title=announce, denial_reason=reason,
            )
    if pol is None:
        pol = YtliteTurnPolicy(
            enabled=bool(static_enabled), access_allowed=bool(static_enabled),
            refusal_text="" if static_enabled else YTLITE_DISABLED_SPOKEN,
            public_base_url=pub, announce_track_title=False,
            denial_reason="" if static_enabled else "disabled", policy_source="legacy_static",
        )
    if pol.is_permitted and not pol.saved_playlists and playlist_provider_fn is not None:
        dev_id = str(getattr(getattr(request, "device", None), "id", "") or "")
        extra_pls = resolve_saved_playlists(pol, playlist_provider_fn, dev_id)
        if extra_pls:
            pol = replace(pol, saved_playlists=extra_pls)
    return pol


def _load_playlist_tracks(
    playlist_query: str,
    playlists: Sequence[dict[str, Any]],
    playlist_provider_fn: Callable[..., Any] | None,
    *,
    device_id: str,
    owner_user_id: str,
) -> tuple[dict[str, Any] | None, list[MediaTrack]]:
    matched = _match_saved_playlist(playlist_query, playlists)
    if matched is not None:
        inline = matched.get("tracks") or matched.get("items") or ()
        if inline:
            return matched, _coerce_tracks(inline)
        if playlist_provider_fn is not None:
            pid = str(matched.get("playlist_id") or matched.get("name") or playlist_query)
            res = _call_with_supported_kwargs(playlist_provider_fn, pid, owner_user_id=owner_user_id, device_id=device_id)
            if isinstance(res, dict):
                return matched, _coerce_tracks(res.get("tracks") or res.get("items") or ())
            if isinstance(res, Sequence) and not isinstance(res, (str, bytes)):
                return matched, _coerce_tracks(res)
    elif playlist_provider_fn is not None and playlist_query:
        try:
            res = _call_with_supported_kwargs(playlist_provider_fn, playlist_query, owner_user_id=owner_user_id, device_id=device_id)
        except TypeError:
            res = None
        if isinstance(res, dict) and (res.get("tracks") or res.get("items")):
            return res, _coerce_tracks(res.get("tracks") or res.get("items") or ())
    return matched, []


def execute_play_audio_program(
    args: dict[str, Any],
    *,
    device_id: str,
    policy: YtliteTurnPolicy,
    ytlite_client: Any,
    media_queue: Any,
    filter_tracks_fn: Callable[[Sequence[MediaTrack], Sequence[dict[str, Any]]], tuple[list[MediaTrack], int]] | None = None,
    playlist_provider_fn: Callable[..., Any] | None = None,
    play_mode_fn: Callable[[str, str], Any] | None = None,
    record_search_fn: Callable[..., None] | None = None,
    record_denial_fn: Callable[[str], None] | None = None,
    record_history_fn: Callable[..., Any] | None = None,
    is_cancelled_fn: Callable[[], bool] | None = None,
    cancel_ev: Any = None,
    deadline_monotonic: float | None = None,
    playback_actor: Any = None,
    clean_spoken_fn: Callable[[str], str] | None = None,
    log_fn: Callable[[dict[str, Any]], None] | None = None,
) -> TurnReply:
    """Execute play_audio_program with playlist/play-mode synergy, RSS/topic routing, and blocklist port."""
    def _cancelled() -> bool:
        if cancel_ev is not None and cancel_ev.is_set():
            return True
        if deadline_monotonic is not None and time.monotonic() > float(deadline_monotonic):
            return True
        return bool(is_cancelled_fn is not None and is_cancelled_fn())

    class _CancelBridge:
        def is_set(self) -> bool:
            return _cancelled()

    def _timeout_abort_reply() -> TurnReply:
        if log_fn is not None:
            try:
                log_fn({"kind": "ytlite.voice.cancelled_on_timeout", "device_id": device_id})
            except Exception:
                pass
        return TurnReply(
            speak_text="剛才點播已逾時，請再說一次想聽的內容。",
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    cleaner = clean_spoken_fn or _default_clean_spoken
    if not policy.enabled or ytlite_client is None or media_queue is None:
        if record_denial_fn is not None:
            record_denial_fn("disabled")
        return TurnReply(speak_text=policy.refusal_text or YTLITE_DISABLED_SPOKEN, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
    if not policy.access_allowed:
        if record_denial_fn is not None:
            record_denial_fn(policy.denial_reason or "member_owner_only")
        return TurnReply(speak_text=policy.refusal_text or YTLITE_MEMBER_DENIED_SPOKEN, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
    if _cancelled():
        return _timeout_abort_reply()

    raw_mode = str(args.get("play_mode") or "").strip()
    eff_mode = normalize_play_mode(raw_mode) if raw_mode else None
    if raw_mode and eff_mode is None:
        return TurnReply(speak_text="目前支援順序播放、全部循環、單曲循環和隨機播放模式。", commands=[], session="end_session", domain="music", intent="set_play_mode")

    raw_playlist = str(args.get("playlist_name") or "").strip()
    raw_query = str(args.get("query") or "").strip()
    if eff_mode is None and raw_query:
        if pure_m := match_play_mode_fast_path(raw_query):
            eff_mode, raw_query = pure_m, ""
        elif inline_m := _INLINE_MODE_TOKEN_RX.search(raw_query):
            eff_mode = normalize_play_mode(inline_m.group(1))
            stripped = _SPACE_COLLAPSE_RX.sub(" ", _INLINE_MODE_TOKEN_RX.sub("", raw_query)).strip()
            raw_query = _PLAY_PREFIX_RX.sub("", stripped).strip()

    query = raw_playlist or raw_query
    if eff_mode is not None and not query:
        if _cancelled():
            return _timeout_abort_reply()
        if playback_actor is not None:
            if playback_actor.get_snapshot(device_id, hydrate=True).get("track_count"):
                playback_actor.set_play_mode(device_id, eff_mode, source="voice")
            elif play_mode_fn is not None:
                play_mode_fn(device_id, eff_mode)
        else:
            if callable(getattr(media_queue, "has_active_queue", None)) and media_queue.has_active_queue(device_id) and callable(getattr(media_queue, "set_play_mode", None)):
                media_queue.set_play_mode(device_id, eff_mode)
            if play_mode_fn is not None:
                play_mode_fn(device_id, eff_mode)
        return TurnReply(speak_text=f"已切換為{PLAY_MODE_SPOKEN[eff_mode]}。", commands=[], session="end_session", domain="music", intent="set_play_mode")

    if not query:
        return TurnReply(speak_text="請告訴我想播放的歌曲或節目名稱。", commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)

    playlists = resolve_saved_playlists(policy, playlist_provider_fn, device_id)
    matched_pl, pl_tracks = _load_playlist_tracks(query, playlists, playlist_provider_fn, device_id=device_id, owner_user_id=policy.owner_user_id)
    matched_channel = None if matched_pl is not None else _match_favorite_channel(query, policy.favorite_channels)
    matched_topic = None if (matched_pl is not None or matched_channel is not None) else _match_favorite_topic(query, policy.favorite_topics)

    route_kind, t0, raw_tracks = "raw_search", time.monotonic(), []
    playlist_id, playlist_title = "", ""
    try:
        if matched_pl is not None:
            route_kind = "saved_playlist"
            playlist_id = str(matched_pl.get("playlist_id") or matched_pl.get("id") or "")
            playlist_title = str(matched_pl.get("name") or matched_pl.get("title") or matched_pl.get("alias") or query).strip()
            raw_tracks = pl_tracks
        elif matched_channel is not None and callable(getattr(ytlite_client, "fetch_channel_videos", None)):
            route_kind = "rss_fast_path"
            raw_tracks = list(ytlite_client.fetch_channel_videos(str(matched_channel["channel_id"])))
        elif matched_topic is not None:
            route_kind = "topic_expand"
            eff_query = str(matched_topic.get("query_text") or "").strip() or query
            t_skip = bool(matched_topic.get("skip_live", True))
            t_min, t_max = max(0, int(matched_topic.get("min_duration_s") or 0)), max(0, int(matched_topic.get("max_duration_s") or 0))
            found = list(_call_with_supported_kwargs(ytlite_client.search, eff_query, skip_live=t_skip, min_duration_s=t_min, max_duration_s=t_max))
            raw_tracks, saw_live = _apply_topic_filters(found, skip_live=t_skip, min_duration_s=t_min, max_duration_s=t_max)
            if not raw_tracks and saw_live:
                raise YtliteError("live_only", f"only live streams found for topic {eff_query!r}", http_status=422)
        else:
            raw_tracks = list(ytlite_client.search(query))

        latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
        if record_search_fn is not None and route_kind != "saved_playlist":
            record_search_fn(True, latency_ms, len(raw_tracks), None)
    except YtliteError as exc:
        latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
        if record_search_fn is not None:
            record_search_fn(False, latency_ms, 0, exc.code)
        spoken = f"抱歉，目前「{query}」只有直播串流，暫時不支援播放。" if exc.code == "live_only" else "抱歉，音樂串流服務暫時無法使用，請稍後再試。"
        return TurnReply(speak_text=spoken, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)

    eff_filter = filter_tracks_fn or filter_blocked_tracks
    filtered_tracks, blocked_count = eff_filter(raw_tracks, policy.blocked_rules)
    if log_fn is not None:
        try:
            log_fn({"kind": "ytlite.voice.personalized", "device_id": device_id, "owner_user_id": policy.owner_user_id, "route_kind": route_kind, "query": query, "blocked_filtered_count": blocked_count, "queued_count": len(filtered_tracks)})
        except Exception:
            pass
    if raw_tracks and not filtered_tracks:
        return TurnReply(speak_text=YTLITE_ALL_BLOCKED_SPOKEN, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
    if not filtered_tracks:
        return TurnReply(speak_text=f"抱歉，找不到「{query}」相關的歌曲或節目。", commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)

    if _cancelled():
        return _timeout_abort_reply()

    queue_play_mode = eff_mode
    if queue_play_mode is None:
        if route_kind == "saved_playlist" and matched_pl is not None:
            queue_play_mode = normalize_play_mode(str(matched_pl.get("play_mode") or "")) or "sequential"
        else:
            queue_play_mode = "sequential"

    if playback_actor is not None:
        eff_cancel = cancel_ev if cancel_ev is not None else (_CancelBridge() if (is_cancelled_fn is not None or deadline_monotonic is not None) else None)
        p_res = playback_actor.commit_voice_queue(
            device_id, filtered_tracks, cancel_ev=eff_cancel, deadline_monotonic=deadline_monotonic,
            playlist_id=playlist_id or "", playlist_title=playlist_title or "", play_mode=queue_play_mode, source="voice",
        )
        if not p_res.committed or p_res.track is None or not p_res.token:
            return _timeout_abort_reply()
        track, token, has_next = p_res.track, p_res.token, p_res.has_next
    else:
        track, token, has_next = _call_with_supported_kwargs(
            media_queue.set_queue, device_id, filtered_tracks,
            playlist_id=playlist_id or None, playlist_title=playlist_title or None, play_mode=queue_play_mode,
        )
        if eff_mode is not None and play_mode_fn is not None:
            play_mode_fn(device_id, eff_mode)
    if record_history_fn is not None and policy.owner_user_id:
        try:
            _call_with_supported_kwargs(
                record_history_fn,
                policy.owner_user_id,
                video_id=track.video_id,
                title=track.title,
                devid=device_id,
                channel_title=track.author,
                duration_sec=track.length_seconds,
                source="speaker",
            )
        except Exception:
            pass
    pub_base = (policy.public_base_url or "http://192.168.50.12").strip().rstrip("/")
    audio_url = f"{pub_base}/ainirobot/yt/{token}.m4a"
    if policy.announce_track_title:
        mode_note = f"（{PLAY_MODE_SPOKEN[eff_mode]}）" if eff_mode else ""
        spoken = cleaner(f"為您播放{playlist_title + '，' if playlist_title else ''}{track.title}{mode_note}") or "為您播放音樂"
    else:
        spoken = ""
    title_clean = cleaner(track.title) or str(track.title or "").strip()
    if playlist_title and title_clean:
        history_summary = f"[已播放：{playlist_title} - {title_clean}]"
    elif title_clean:
        history_summary = f"[已播放：{title_clean}]"
    else:
        history_summary = "[已播放音訊]"
    return TurnReply(speak_text=spoken, commands=[], session="end_session", audio_url=audio_url, domain="music", intent="play_audio", has_next=has_next, history_summary=history_summary)


__all__ = [
    "PLAY_MODE_ALIASES", "PLAY_MODE_SPOKEN", "YTLITE_ALL_BLOCKED_SPOKEN",
    "YTLITE_DISABLED_SPOKEN", "YTLITE_MEMBER_DENIED_SPOKEN", "YtliteTurnPolicy",
    "execute_play_audio_program", "filter_blocked_tracks", "format_media_prefs_prompt_hint",
    "match_play_mode_fast_path", "normalize_play_mode", "resolve_saved_playlists",
    "resolve_turn_ytlite_policy",
]
