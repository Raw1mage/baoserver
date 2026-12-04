"""Zero-auth YouTube Atom RSS XML client & safe channel resolver (A3)."""
from __future__ import annotations

from dataclasses import dataclass
import re
import socket
import threading
import time
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from baoserver.providers.media.ytlite import MediaTrack, YtliteError

CHANNEL_ID_RX = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_HANDLE_RX = re.compile(r"^@[A-Za-z0-9._-]{2,80}$")
_VIDEO_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")
_SPACE_COLLAPSE_RX = re.compile(r"\s+")
_SAFE_THUMB_HOSTS = frozenset({"i.ytimg.com", "yt3.ggpht.com", "yt3.googleusercontent.com"})
MAX_RSS_BYTES = 1024 * 1024
_UNSAFE_XML_RX = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

_ATOM_NS = "http://www.w3.org/2005/Atom"
_YT_NS = "http://www.youtube.com/xml/schemas/2015"
_MEDIA_NS = "http://search.yahoo.com/mrss/"


@dataclass(frozen=True)
class ResolvedChannel:
    """Canonical YouTube channel identity resolved from UC ID, @handle, or channel URL."""

    channel_id: str
    channel_handle: str
    title: str


@dataclass(frozen=True)
class ChannelSearchResult:
    """YouTube channel candidate aggregated from ytsearch flat results."""

    channel_id: str
    channel_handle: str
    title: str
    subscriber_count: int | None = None
    description: str = ""
    sample_video_title: str = ""
    thumbnail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel_id": self.channel_id,
            "channel_handle": self.channel_handle,
            "title": self.title,
            "subscriber_count": self.subscriber_count,
            "description": self.description,
            "sample_video_title": self.sample_video_title,
            "thumbnail": self.thumbnail,
        }


@dataclass
class _RssCacheEntry:
    tracks: list[MediaTrack]
    channel_title: str
    expires_at: float


def validate_channel_id(raw_id: str) -> str:
    clean = (raw_id or "").strip()
    if not CHANNEL_ID_RX.fullmatch(clean):
        raise YtliteError("invalid_channel_id", f"channel_id must match UC[A-Za-z0-9_-]{{22}}: {raw_id!r}", http_status=400)
    return clean


def parse_atom_feed(xml_bytes: bytes, *, limit: int = 15) -> tuple[str, list[MediaTrack]]:
    """Safely parse YouTube Atom XML feed rejecting DTD/ENTITY payloads and returning (channel_title, tracks)."""
    if not isinstance(xml_bytes, (bytes, bytearray)):
        raise YtliteError("rss_unsafe_xml", "Atom feed response must be bytes", http_status=502)
    if len(xml_bytes) > MAX_RSS_BYTES:
        raise YtliteError("rss_unsafe_xml", "Atom feed exceeded 1 MiB safety limit", http_status=502)
    if _UNSAFE_XML_RX.search(xml_bytes):
        raise YtliteError("rss_unsafe_xml", "Atom feed contains forbidden DTD/ENTITY declaration", http_status=502)

    try:
        root = ET.fromstring(bytes(xml_bytes))
    except ET.ParseError as exc:
        raise YtliteError("rss_parse_error", f"invalid Atom XML: {exc}", http_status=502) from exc

    feed_title_el = root.find(f"{{{_ATOM_NS}}}title")
    feed_title = (feed_title_el.text or "").strip() if feed_title_el is not None else ""

    capped = max(1, min(50, int(limit)))
    tracks: list[MediaTrack] = []
    for entry in root.findall(f"{{{_ATOM_NS}}}entry"):
        vid_el = entry.find(f"{{{_YT_NS}}}videoId")
        vid = (vid_el.text or "").strip() if vid_el is not None else ""
        if not vid or not _VIDEO_ID_RX.fullmatch(vid):
            continue
        title_el = entry.find(f"{{{_ATOM_NS}}}title")
        title = (title_el.text or "").strip() if title_el is not None else vid
        author_name_el = entry.find(f"{{{_ATOM_NS}}}author/{{{_ATOM_NS}}}name")
        author = (author_name_el.text or "").strip() if author_name_el is not None else feed_title
        chan_el = entry.find(f"{{{_YT_NS}}}channelId")
        author_id = (chan_el.text or "").strip() if chan_el is not None else ""
        thumb_el = entry.find(f"{{{_MEDIA_NS}}}group/{{{_MEDIA_NS}}}thumbnail")
        thumb = str(thumb_el.attrib.get("url") or "").strip() if thumb_el is not None else ""
        tracks.append(
            MediaTrack(
                video_id=vid,
                title=title or vid,
                author=author,
                author_id=author_id,
                length_seconds=0,
                thumbnail=thumb,
                live_now=False,
            )
        )
        if len(tracks) >= capped:
            break
    return feed_title, tracks


def _default_rss_http_get(url: str, timeout_s: float) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "baoserver-rss/1.0", "Accept": "application/atom+xml,application/xml;q=0.9"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status = int(resp.status)
            if status != 200:
                raise YtliteError(f"rss_http_{status}", f"YouTube Atom RSS returned HTTP {status}", http_status=502)
            raw = resp.read(MAX_RSS_BYTES + 1)
            if len(raw) > MAX_RSS_BYTES:
                raise YtliteError("rss_unsafe_xml", "Atom feed exceeded 1 MiB safety limit", http_status=502)
            return raw
    except YtliteError:
        raise
    except (TimeoutError, socket.timeout) as exc:
        raise YtliteError("rss_timeout", f"Atom RSS fetch timed out after {timeout_s}s", http_status=504) from exc
    except urllib.error.HTTPError as exc:
        raise YtliteError(f"rss_http_{exc.code}", f"YouTube Atom RSS HTTP {exc.code}", http_status=502) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise YtliteError("rss_network_error", f"Atom RSS fetch failed: {exc}", http_status=502) from exc


def extract_direct_channel_id(raw_input: str) -> str | None:
    """Return canonical UC... ID if raw_input is directly a UC ID or /channel/UC... URL."""
    clean = (raw_input or "").strip()
    if CHANNEL_ID_RX.fullmatch(clean):
        return clean
    if clean.startswith("http://") or clean.startswith("https://"):
        parsed = urllib.parse.urlsplit(clean)
        host = (parsed.hostname or "").lower()
        if host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2 and parts[0] == "channel" and CHANNEL_ID_RX.fullmatch(parts[1]):
                return parts[1]
    return None


def _normalize_handle_target(raw_input: str) -> tuple[str, str]:
    clean = (raw_input or "").strip()
    if _HANDLE_RX.fullmatch(clean):
        return clean, f"https://www.youtube.com/{clean}/videos"
    if clean.startswith("http://") or clean.startswith("https://"):
        parsed = urllib.parse.urlsplit(clean)
        host = (parsed.hostname or "").lower()
        if host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
            parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p]
            if parts and _HANDLE_RX.fullmatch(parts[0]):
                return parts[0], f"https://www.youtube.com/{parts[0]}/videos"
            if len(parts) >= 2 and parts[0] in ("c", "user"):
                return "", f"https://www.youtube.com/{parts[0]}/{parts[1]}/videos"
    raise YtliteError(
        "invalid_channel_input",
        "請輸入有效的 UC 頻道 ID、@handle 或 youtube.com 頻道網址",
        http_status=400,
    )


def _default_resolve_with_ytdlp(target_url: str, timeout_s: float) -> ResolvedChannel:
    try:
        import yt_dlp  # type: ignore[import-not-found]
    except ImportError as exc:
        raise YtliteError(
            "ytdlp_missing",
            "yt-dlp 尚未安裝，無法解析 @handle；請改直接輸入 UC... 頻道 ID 或安裝 yt-dlp",
            http_status=503,
        ) from exc

    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "playlist_items": "1",
        "socket_timeout": max(2.0, float(timeout_s)),
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target_url, download=False)
    except Exception as exc:
        raise YtliteError("channel_resolve_failed", f"無法解析頻道：{exc}", http_status=502) from exc

    if not isinstance(info, dict):
        raise YtliteError("channel_resolve_failed", "yt-dlp 未回傳頻道資訊", http_status=502)
    cid = str(info.get("channel_id") or info.get("uploader_id") or "").strip()
    if not cid and isinstance(info.get("entries"), list) and info["entries"]:
        first = info["entries"][0] or {}
        if isinstance(first, dict):
            cid = str(first.get("channel_id") or first.get("uploader_id") or "").strip()
    cid = validate_channel_id(cid)
    title = str(info.get("channel") or info.get("uploader") or info.get("title") or cid).strip()
    handle = str(info.get("uploader_id") or "").strip()
    if handle and not handle.startswith("@"):
        handle = ""
    return ResolvedChannel(channel_id=cid, channel_handle=handle, title=title[:120] or cid)


def _clean_search_text(val: Any, *, max_len: int) -> str:
    txt = _CONTROL_CHARS_RX.sub(" ", str(val if val is not None else ""))
    txt = _SPACE_COLLAPSE_RX.sub(" ", txt).strip()
    return txt[:max_len]


def _normalize_thumb_url(raw_url: Any) -> str:
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = f"https:{url}"
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        return ""
    if (parsed.hostname or "").lower() not in _SAFE_THUMB_HOSTS:
        return ""
    return url


def _extract_entry_thumbnail(entry: Mapping[str, Any]) -> str:
    thumbs = entry.get("thumbnails")
    if isinstance(thumbs, Sequence) and not isinstance(thumbs, (str, bytes)):
        for item in reversed(thumbs):
            if isinstance(item, Mapping):
                norm = _normalize_thumb_url(item.get("url"))
                if norm:
                    return norm
    return _normalize_thumb_url(entry.get("thumbnail"))


def _aggregate_channel_search_entries(
    raw_entries: Sequence[Any],
    query: str,
    *,
    limit: int,
) -> list[ChannelSearchResult]:
    acc: dict[str, dict[str, Any]] = {}
    for entry in raw_entries:
        if not isinstance(entry, Mapping):
            continue
        ie_key = str(entry.get("ie_key") or "").strip()
        raw_id = str(entry.get("id") or "").strip()
        cid = str(entry.get("channel_id") or "").strip()
        if not CHANNEL_ID_RX.fullmatch(cid):
            if CHANNEL_ID_RX.fullmatch(raw_id):
                cid = raw_id
            else:
                cid = extract_direct_channel_id(str(entry.get("channel_url") or entry.get("url") or "")) or ""
        if not cid or not CHANNEL_ID_RX.fullmatch(cid):
            continue

        is_tab = (ie_key == "YoutubeTab") or (raw_id == cid and str(entry.get("_type") or "") == "url")
        raw_handle = str(entry.get("uploader_id") or "").strip()
        handle = raw_handle if (raw_handle.startswith("@") and len(raw_handle) <= 80) else ""
        if is_tab:
            raw_title = entry.get("channel") or entry.get("uploader") or entry.get("title") or cid
        else:
            raw_title = entry.get("channel") or entry.get("uploader") or cid
        title = _clean_search_text(raw_title, max_len=120) or cid

        sub_raw = entry.get("channel_follower_count")
        sub_count: int | None = None
        if isinstance(sub_raw, int) and not isinstance(sub_raw, bool) and sub_raw >= 0:
            sub_count = sub_raw

        desc = _clean_search_text(entry.get("description"), max_len=160) if is_tab else ""
        sample_vid = _clean_search_text(entry.get("title"), max_len=120) if not is_tab else ""
        thumb = _extract_entry_thumbnail(entry)

        bucket = acc.get(cid)
        if bucket is None:
            acc[cid] = {
                "channel_id": cid,
                "channel_handle": handle,
                "title": title,
                "title_from_tab": is_tab and bool(title != cid),
                "subscriber_count": sub_count,
                "description": desc,
                "sample_video_title": sample_vid,
                "thumbnail": thumb,
                "thumb_from_tab": is_tab and bool(thumb),
                "saw_tab": is_tab,
                "hits": 1,
                "order": len(acc),
            }
            continue

        bucket["hits"] += 1
        if is_tab:
            bucket["saw_tab"] = True
            if title != cid:
                bucket["title"] = title
                bucket["title_from_tab"] = True
        elif not bucket["title_from_tab"] and bucket["title"] == cid and title != cid:
            bucket["title"] = title

        if handle and not bucket["channel_handle"]:
            bucket["channel_handle"] = handle
        if sub_count is not None and (bucket["subscriber_count"] is None or sub_count > bucket["subscriber_count"]):
            bucket["subscriber_count"] = sub_count
        if desc and (is_tab or not bucket["description"]):
            bucket["description"] = desc
        if sample_vid and not bucket["sample_video_title"]:
            bucket["sample_video_title"] = sample_vid
        if thumb and (is_tab and not bucket["thumb_from_tab"] or not bucket["thumbnail"]):
            bucket["thumbnail"] = thumb
            if is_tab:
                bucket["thumb_from_tab"] = True

    q_norm = _SPACE_COLLAPSE_RX.sub("", query).casefold()

    def _rank_key(item: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
        t_norm = _SPACE_COLLAPSE_RX.sub("", item["title"]).casefold()
        h_norm = _SPACE_COLLAPSE_RX.sub("", item["channel_handle"].lstrip("@")).casefold()
        exact = 1 if (q_norm and (q_norm == t_norm or (h_norm and q_norm == h_norm))) else 0
        contains = 1 if (q_norm and (q_norm in t_norm or (h_norm and q_norm in h_norm))) else 0
        tab_score = 1 if item["saw_tab"] else 0
        subs = int(item["subscriber_count"] or 0)
        return (exact, contains, tab_score, item["hits"], subs, -item["order"])

    ordered = sorted(acc.values(), key=_rank_key, reverse=True)[:limit]
    return [
        ChannelSearchResult(
            channel_id=it["channel_id"],
            channel_handle=it["channel_handle"],
            title=it["title"],
            subscriber_count=it["subscriber_count"],
            description=it["description"],
            sample_video_title=it["sample_video_title"],
            thumbnail=it["thumbnail"],
        )
        for it in ordered
    ]


def _default_search_channels_with_ytdlp(query: str, fetch_limit: int, timeout_s: float) -> list[dict[str, Any]]:
    try:
        import yt_dlp  # type: ignore[import-not-found]
    except ImportError as exc:
        raise YtliteError(
            "ytdlp_missing",
            "yt-dlp 尚未安裝，無法搜尋頻道；請改貼上 UC... 頻道 ID 或安裝 yt-dlp",
            http_status=503,
        ) from exc

    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "socket_timeout": max(2.0, float(timeout_s)),
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{int(fetch_limit)}:{query}", download=False)
    except Exception as exc:
        raise YtliteError("channel_search_failed", f"無法搜尋頻道：{exc}", http_status=502) from exc

    if not isinstance(info, Mapping):
        return []
    raw_entries = info.get("entries")
    if not isinstance(raw_entries, Sequence) or isinstance(raw_entries, (str, bytes)):
        return []
    return [e for e in raw_entries if isinstance(e, Mapping)]


class RssChannelClient:
    """Cached zero-auth YouTube Atom XML channel client + safe handle resolver."""

    def __init__(
        self,
        *,
        cache_ttl_s: int = 300,
        timeout_s: float = 8.0,
        http_get_fn: Callable[[str, float], bytes] | None = None,
        resolve_fn: Callable[[str, float], ResolvedChannel] | None = None,
        search_channels_fn: Callable[[str, int, float], Sequence[Mapping[str, Any]]] | None = None,
        search_cache_ttl_s: int = 180,
        clock: Callable[[], float] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.cache_ttl_s = max(60, min(3600, int(cache_ttl_s)))
        self.search_cache_ttl_s = max(30, min(1800, int(search_cache_ttl_s)))
        self.timeout_s = max(1.0, min(15.0, float(timeout_s)))
        self._http_get_fn = http_get_fn or _default_rss_http_get
        self._resolve_fn = resolve_fn
        self._search_channels_fn = search_channels_fn
        self._clock = clock or time.monotonic
        self._log_fn = log_fn
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, int], _RssCacheEntry] = {}
        self._search_cache: dict[tuple[str, int], tuple[list[ChannelSearchResult], float]] = {}
        self.cache_hits = 0
        self.fetches = 0
        self.last_latency_ms = 0

    def configure(self, *, cache_ttl_s: int, timeout_s: float) -> None:
        with self._lock:
            self.cache_ttl_s = max(60, min(3600, int(cache_ttl_s)))
            self.timeout_s = max(1.0, min(15.0, float(timeout_s)))

    def _emit(self, payload: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(payload)
            except Exception:
                pass

    def fetch_channel_videos_with_title(self, channel_id: str, *, limit: int = 15) -> tuple[str, list[MediaTrack]]:
        cid = validate_channel_id(channel_id)
        capped = max(1, min(50, int(limit)))
        now = self._clock()
        with self._lock:
            ent = self._cache.get((cid, capped))
            if ent is not None and now < ent.expires_at:
                self.cache_hits += 1
                self._emit(
                    {
                        "kind": "ytlite.rss.fetch",
                        "channel_id": cid,
                        "cache_hit": True,
                        "latency_ms": 0,
                        "entry_count": len(ent.tracks),
                        "ok": True,
                    }
                )
                return ent.channel_title, list(ent.tracks)
            timeout_s = self.timeout_s
            ttl_s = self.cache_ttl_s

        t0 = time.monotonic()
        feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={urllib.parse.quote(cid, safe='')}"
        try:
            raw = self._http_get_fn(feed_url, timeout_s)
            title, tracks = parse_atom_feed(raw, limit=capped)
        except YtliteError as exc:
            lat_ms = max(0, int((time.monotonic() - t0) * 1000))
            with self._lock:
                self.fetches += 1
                self.last_latency_ms = lat_ms
            self._emit(
                {
                    "kind": "ytlite.rss.fetch",
                    "channel_id": cid,
                    "cache_hit": False,
                    "latency_ms": lat_ms,
                    "entry_count": 0,
                    "ok": False,
                    "error_code": exc.code,
                }
            )
            raise

        lat_ms = max(0, int((time.monotonic() - t0) * 1000))
        with self._lock:
            self.fetches += 1
            self.last_latency_ms = lat_ms
            self._cache[(cid, capped)] = _RssCacheEntry(
                tracks=list(tracks),
                channel_title=title,
                expires_at=self._clock() + float(ttl_s),
            )
        self._emit(
            {
                "kind": "ytlite.rss.fetch",
                "channel_id": cid,
                "cache_hit": False,
                "latency_ms": lat_ms,
                "entry_count": len(tracks),
                "ok": True,
            }
        )
        return title, list(tracks)

    def fetch_channel_videos(self, channel_id: str, *, limit: int = 15) -> list[MediaTrack]:
        _title, tracks = self.fetch_channel_videos_with_title(channel_id, limit=limit)
        return tracks

    def resolve_channel(self, raw_input: str) -> ResolvedChannel:
        direct_cid = extract_direct_channel_id(raw_input)
        if direct_cid is not None:
            title = direct_cid
            try:
                feed_title, tracks = self.fetch_channel_videos_with_title(direct_cid, limit=1)
                if feed_title:
                    title = feed_title
                elif tracks and tracks[0].author:
                    title = tracks[0].author
            except YtliteError:
                pass
            return ResolvedChannel(channel_id=direct_cid, channel_handle="", title=title[:120])

        handle_hint, target_url = _normalize_handle_target(raw_input)
        if self._resolve_fn is not None:
            res = self._resolve_fn(target_url, self.timeout_s)
        else:
            res = _default_resolve_with_ytdlp(target_url, self.timeout_s)
        cid = validate_channel_id(res.channel_id)
        return ResolvedChannel(
            channel_id=cid,
            channel_handle=res.channel_handle or handle_hint,
            title=(res.title or handle_hint or cid)[:120],
        )

    def search_channels(self, query: str, *, limit: int = 6) -> list[ChannelSearchResult]:
        """Search YouTube channels by keyword using flat ytsearch aggregation and TTL cache."""
        raw_q = str(query if query is not None else "")
        if _CONTROL_CHARS_RX.search(raw_q):
            raise YtliteError("invalid_query", "搜尋關鍵字包含無效控制字元", http_status=400)
        q = _SPACE_COLLAPSE_RX.sub(" ", raw_q).strip()
        if not q or len(q) > 100:
            raise YtliteError("invalid_query", "搜尋關鍵字需介於 1 到 100 字元之間", http_status=400)
        capped = max(1, min(10, int(limit)))
        cache_key = (q.casefold(), capped)
        now = self._clock()
        with self._lock:
            cached = self._search_cache.get(cache_key)
            if cached is not None and now < cached[1]:
                self._emit(
                    {
                        "kind": "ytlite.rss.channel_search",
                        "cache_hit": True,
                        "latency_ms": 0,
                        "result_count": len(cached[0]),
                        "ok": True,
                    }
                )
                return list(cached[0])
            timeout_s = self.timeout_s
            ttl_s = self.search_cache_ttl_s

        t0 = time.monotonic()
        fetch_limit = min(24, max(12, capped * 3))
        try:
            if self._search_channels_fn is not None:
                raw_entries = self._search_channels_fn(q, fetch_limit, timeout_s)
            else:
                raw_entries = _default_search_channels_with_ytdlp(q, fetch_limit, timeout_s)
            results = _aggregate_channel_search_entries(raw_entries, q, limit=capped)
        except YtliteError as exc:
            lat_ms = max(0, int((time.monotonic() - t0) * 1000))
            self._emit(
                {
                    "kind": "ytlite.rss.channel_search",
                    "cache_hit": False,
                    "latency_ms": lat_ms,
                    "result_count": 0,
                    "ok": False,
                    "error_code": exc.code,
                }
            )
            raise

        lat_ms = max(0, int((time.monotonic() - t0) * 1000))
        with self._lock:
            self._search_cache[cache_key] = (list(results), self._clock() + float(ttl_s))
        self._emit(
            {
                "kind": "ytlite.rss.channel_search",
                "cache_hit": False,
                "latency_ms": lat_ms,
                "result_count": len(results),
                "ok": True,
            }
        )
        return list(results)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            active = sum(1 for e in self._cache.values() if now < e.expires_at)
            return {
                "rss_cache_entries": active,
                "rss_cache_hits": self.cache_hits,
                "rss_fetches": self.fetches,
                "rss_last_latency_ms": self.last_latency_ms,
            }
