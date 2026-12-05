"""Stateless YouTube playlist, Mix, M3U/batch, and channel playlists importer (A33)."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Callable, Iterable
import urllib.parse

from baoserver.core.media_models import MediaTrack
from baoserver.providers.media.ytlite import YtliteError

_YT_ID_RX = re.compile(r"^[A-Za-z0-9_-]{11}$")
_LIST_ID_RX = re.compile(r"^[A-Za-z0-9_-]{2,128}$")
_EXTINF_TITLE_RX = re.compile(r"^#EXTINF:[^,]*,(.*)$", re.IGNORECASE)
_URL_TOKEN_RX = re.compile(r"https?://[^\s<>'\"]+")

DEFAULT_MAX_PLAYLIST_ITEMS = 200
DEFAULT_MAX_MIX_ITEMS = 50
DEFAULT_MAX_CHANNEL_PLAYLISTS = 30


def normalize_youtube_thumbnail(video_id: str, raw_thumb: str = "") -> str:
    clean_vid = (video_id or "").strip()
    if _YT_ID_RX.fullmatch(clean_vid):
        return f"https://i.ytimg.com/vi/{clean_vid}/hqdefault.jpg"
    return (raw_thumb or "").strip()


def extract_video_id(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if _YT_ID_RX.fullmatch(text):
        return text
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    host = parsed.netloc.lower().split(":")[0]
    if host == "youtu.be":
        cand = parsed.path.lstrip("/").split("/", 1)[0]
        return cand if _YT_ID_RX.fullmatch(cand) else None
    if host.endswith(("youtube.com", "youtube-nocookie.com")):
        qs = urllib.parse.parse_qs(parsed.query)
        if v := (qs.get("v") or [None])[0]:
            return v if _YT_ID_RX.fullmatch(v) else None
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v") and _YT_ID_RX.fullmatch(parts[1]):
            return parts[1]
    return None


def extract_playlist_id(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith(("PL", "OL", "UU", "RD", "LL")) and _LIST_ID_RX.fullmatch(text):
        return text
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme in ("http", "https"):
        lst = (urllib.parse.parse_qs(parsed.query).get("list") or [None])[0]
        if lst and _LIST_ID_RX.fullmatch(lst):
            return lst
    return None


def classify_ingest_source(source: str) -> str:
    text = (source or "").strip()
    if not text:
        raise YtliteError("invalid_input", "import source must not be empty", http_status=400)
    if "#EXTM3U" in text.upper() or "\n" in text or "\r" in text:
        return "m3u"
    low = text.lower()
    if re.search(r"youtube\.com/(?:channel/|c/|user/|@)[^/]+/playlists", low):
        return "channel_playlists"
    if (list_id := extract_playlist_id(text)) is not None:
        return "mix" if list_id.startswith("RD") else "playlist"
    if extract_video_id(text) is not None:
        return "single"
    raise YtliteError("invalid_input", "unsupported YouTube playlist, channel, URL, or M3U input", http_status=400)


def _has_playable_140(item: dict[str, Any]) -> bool:
    avail = str(item.get("availability") or "").strip().lower()
    if avail in ("private", "premium_only", "subscriber_only", "needs_auth"):
        return False
    if item.get("is_unavailable") or item.get("unavailable"):
        return False
    if isinstance(fmts := item.get("formats"), list) and fmts:
        for fmt in fmts:
            if not isinstance(fmt, dict):
                continue
            fid = str(fmt.get("format_id") or "").strip()
            ext = str(fmt.get("ext") or "").strip().lower()
            acodec = str(fmt.get("acodec") or "").strip().lower()
            vcodec = str(fmt.get("vcodec") or "").strip().lower()
            if fid == "140" or (acodec not in ("", "none") and (ext == "m4a" or vcodec == "none")):
                return True
        return False
    return True


def _parse_duration_s(item: dict[str, Any]) -> int:
    for key in ("lengthSeconds", "length_seconds", "duration"):
        val = item.get(key)
        if val is not None and str(val).strip() != "":
            try:
                return max(0, int(float(val)))
            except (TypeError, ValueError):
                pass
    return 0


@dataclass
class PlaylistIngestResult:
    source_kind: str
    title: str
    tracks: list[MediaTrack] = field(default_factory=list)
    channel_playlists: list[dict[str, Any]] = field(default_factory=list)
    skipped_live: int = 0
    skipped_duplicates: int = 0
    skipped_blocked: int = 0
    skipped_invalid: int = 0
    truncated: bool = False


class PlaylistIngestor:
    """Stateless YouTube PL/RD/Mix, M3U/batch URL, single video, and channel playlists importer."""

    def __init__(
        self,
        *,
        ytdlp_module: Any = None,
        playlist_extractor_fn: Callable[[str, int], dict[str, Any]] | None = None,
        video_metadata_fn: Callable[[str], dict[str, Any]] | None = None,
        channel_playlists_fn: Callable[[str, int], list[dict[str, Any]]] | None = None,
        max_playlist_items: int = DEFAULT_MAX_PLAYLIST_ITEMS,
        max_mix_items: int = DEFAULT_MAX_MIX_ITEMS,
        timeout_s: float = 15.0,
        deno_bin: str = "/usr/local/bin/deno",
        ytlite_bridge: Any = None,
    ) -> None:
        self._ytdlp_module = ytdlp_module
        self._playlist_extractor_fn = playlist_extractor_fn
        self._video_metadata_fn = video_metadata_fn
        self._channel_playlists_fn = channel_playlists_fn
        self._ytlite_bridge = ytlite_bridge
        self.max_playlist_items = max(1, int(max_playlist_items))
        self.max_mix_items = max(1, int(max_mix_items))
        self.timeout_s = max(1.0, float(timeout_s))
        self.deno_bin = (deno_bin or "").strip()

    def _get_ytdlp(self) -> Any:
        if self._ytdlp_module is not None:
            return self._ytdlp_module
        try:
            import yt_dlp  # type: ignore[import-not-found]
            return yt_dlp
        except ImportError as exc:
            raise YtliteError("ytdlp_missing", "yt-dlp is not installed", http_status=503) from exc

    def _extract_info(self, url: str, opts: dict[str, Any]) -> dict[str, Any]:
        yt_dlp = self._get_ytdlp()
        base_opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "socket_timeout": self.timeout_s}
        base_opts.update(opts)
        try:
            with yt_dlp.YoutubeDL(base_opts) as ydl:
                res = ydl.extract_info(url, download=False)
            return res if isinstance(res, dict) else {}
        except YtliteError:
            raise
        except Exception as exc:
            raise YtliteError("ingest_failed", f"yt-dlp playlist extract failed: {exc}", http_status=502) from exc

    def _normalize_entries(
        self,
        entries: Iterable[dict[str, Any]],
        *,
        limit: int,
        blocked_check: Callable[[MediaTrack], bool] | None = None,
        check_formats: bool = True,
    ) -> tuple[list[MediaTrack], dict[str, int], bool]:
        tracks: list[MediaTrack] = []
        seen: set[str] = set()
        counts = {"skipped_live": 0, "skipped_duplicates": 0, "skipped_blocked": 0, "skipped_invalid": 0}
        truncated = False
        for item in entries:
            if not isinstance(item, dict):
                counts["skipped_invalid"] += 1
                continue
            raw_id = str(item.get("videoId") or item.get("video_id") or item.get("id") or item.get("url") or "").strip()
            vid = extract_video_id(raw_id) or (raw_id if _YT_ID_RX.fullmatch(raw_id) else None)
            if not vid:
                counts["skipped_invalid"] += 1
                continue
            live_status = str(item.get("live_status") or "").strip().lower()
            if bool(item.get("liveNow") or item.get("is_live") or live_status == "is_live"):
                counts["skipped_live"] += 1
                continue
            if check_formats and not _has_playable_140(item):
                counts["skipped_invalid"] += 1
                continue
            if vid in seen:
                counts["skipped_duplicates"] += 1
                continue
            seen.add(vid)
            track = MediaTrack(
                video_id=vid,
                title=str(item.get("title") or vid).strip() or vid,
                author=str(item.get("author") or item.get("channel") or item.get("uploader") or "").strip(),
                author_id=str(item.get("authorId") or item.get("author_id") or item.get("channel_id") or "").strip(),
                length_seconds=_parse_duration_s(item),
                thumbnail=normalize_youtube_thumbnail(vid, str(item.get("thumbnail") or "")),
                live_now=False,
            )
            if blocked_check is not None and blocked_check(track):
                counts["skipped_blocked"] += 1
                continue
            if len(tracks) >= limit:
                truncated = True
                break
            tracks.append(track)
        return tracks, counts, truncated

    def _parse_m3u_or_batch(self, raw_text: str) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        pending_title = ""
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if m_inf := _EXTINF_TITLE_RX.match(line):
                pending_title = m_inf.group(1).strip()
                continue
            if line.startswith("#"):
                continue
            tokens = _URL_TOKEN_RX.findall(line) or [tok.strip(",;") for tok in line.split()]
            for tok in tokens:
                if vid := extract_video_id(tok):
                    entries.append({"videoId": vid, "title": pending_title or vid})
                    pending_title = ""
                else:
                    entries.append({"videoId": tok})
        return entries

    def discover_channel_playlists(self, channel_url: str, *, max_playlists: int = DEFAULT_MAX_CHANNEL_PLAYLISTS, user_id: str = "system") -> list[dict[str, Any]]:
        eff_max = max(1, min(50, int(max_playlists)))
        if self._channel_playlists_fn is not None:
            raw_list = list(self._channel_playlists_fn(channel_url, eff_max))[:eff_max]
        elif self._ytlite_bridge is not None:
            raw_list = list(self._ytlite_bridge.get_channel_playlists(user_id=user_id, channel_id_or_handle=channel_url))[:eff_max]
        else:
            info = self._extract_info(channel_url, {"extract_flat": "in_playlist", "skip_download": True, "playlistend": eff_max})
            raw_list = list(info.get("entries") or [])[:eff_max]
        out: list[dict[str, Any]] = []
        for row in raw_list:
            if not isinstance(row, dict):
                continue
            pid = str(row.get("playlist_id") or extract_playlist_id(str(row.get("id") or row.get("url") or "")) or "").strip()
            url = str(row.get("url") or (f"https://www.youtube.com/playlist?list={pid}" if pid else "")).strip()
            if pid or url:
                out.append({
                    "playlist_id": pid,
                    "title": str(row.get("title") or pid or "Channel Playlist").strip(),
                    "url": url,
                    "item_count": int(row.get("playlist_count") or row.get("item_count") or 0),
                })
        return out

    def ingest(
        self,
        source: str,
        *,
        blocked_check: Callable[[MediaTrack], bool] | None = None,
        max_items: int | None = None,
        user_id: str = "system",
    ) -> PlaylistIngestResult:
        kind = classify_ingest_source(source)
        clean = source.strip()

        if kind == "channel_playlists":
            pls = self.discover_channel_playlists(clean, user_id=user_id)
            return PlaylistIngestResult(source_kind=kind, title="Channel Playlists", channel_playlists=pls)

        if kind == "m3u":
            limit = max(1, min(self.max_playlist_items, int(max_items or self.max_playlist_items)))
            raw_entries = self._parse_m3u_or_batch(clean)
            tracks, counts, trunc = self._normalize_entries(raw_entries, limit=limit, blocked_check=blocked_check, check_formats=False)
            return PlaylistIngestResult(source_kind=kind, title="M3U / Batch Import", tracks=tracks, truncated=trunc, **counts)

        if kind == "single":
            vid = extract_video_id(clean) or clean
            if self._video_metadata_fn is not None:
                raw_item = self._video_metadata_fn(vid)
            elif self._ytlite_bridge is not None:
                meta = self._ytlite_bridge.get_video_metadata(user_id=user_id, video_id=vid)
                first = (meta.get("tracks") or [{}])[0]
                raw_item = first.to_dict() if hasattr(first, "to_dict") else dict(first)
            elif self._ytdlp_module is not None:
                raw_item = self._extract_info(f"https://www.youtube.com/watch?v={urllib.parse.quote(vid, safe='')}", {"skip_download": True})
            else:
                raw_item = {"videoId": vid, "title": vid}
            if isinstance(raw_item, dict) and not raw_item.get("videoId") and not raw_item.get("id"):
                raw_item = {**raw_item, "videoId": vid}
            tracks, counts, _ = self._normalize_entries([raw_item], limit=1, blocked_check=blocked_check)
            title = tracks[0].title if tracks else vid
            return PlaylistIngestResult(source_kind=kind, title=title, tracks=tracks, **counts)

        list_id = extract_playlist_id(clean) or clean
        default_cap = self.max_mix_items if kind == "mix" else self.max_playlist_items
        limit = max(1, min(default_cap, int(max_items if max_items is not None else default_cap)))
        url = clean if clean.startswith(("http://", "https://")) else f"https://www.youtube.com/playlist?list={urllib.parse.quote(list_id, safe='')}"
        if self._playlist_extractor_fn is not None:
            info = self._playlist_extractor_fn(url, limit + 1)
        elif self._ytlite_bridge is not None and kind == "playlist":
            det = self._ytlite_bridge.get_playlist_details(user_id=user_id, playlist_id=list_id)
            info = {"title": det.get("title") or list_id, "entries": [t.to_dict() if hasattr(t, "to_dict") else dict(t) for t in det.get("tracks") or []]}
        else:
            info = self._extract_info(url, {"extract_flat": "in_playlist", "skip_download": True, "playlistend": limit + 1})
        raw_entries = list(info.get("entries") or [])
        tracks, counts, trunc = self._normalize_entries(raw_entries, limit=limit, blocked_check=blocked_check)
        title = str(info.get("title") or list_id).strip() or list_id
        return PlaylistIngestResult(source_kind=kind, title=title, tracks=tracks, truncated=trunc, **counts)
