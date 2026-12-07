"""Shared domain media track, audio stream, and playback snapshot models (zero upward imports)."""
from __future__ import annotations

from dataclasses import dataclass, field
import http.client
from typing import Any, Iterator

VALID_PLAY_MODES: tuple[str, ...] = ("sequential", "repeat_all", "repeat_one", "shuffle")
VALID_PLAY_STATES: tuple[str, ...] = ("playing", "paused", "stopped")
VALID_MEDIA_STATES: tuple[str, ...] = ("idle", "playing", "paused", "stopped", "interrupted", "error")
VALID_INTERRUPT_STATES: tuple[str, ...] = ("none", "wakeup", "alarm_local", "alarm_nag", "tts_broadcast", "mcp_voice")


def project_legacy_play_state(media_state: str) -> str:
    """Project SSOT `media_state` deterministically into legacy `play_state` CHECK domain."""
    st = str(media_state or "").strip().lower()
    if st == "playing":
        return "playing"
    if st in ("paused", "interrupted"):
        return "paused"
    return "stopped"


@dataclass(frozen=True)
class MediaTrack:
    """Canonical track metadata shared across core queues, providers, agents, and portal."""

    video_id: str
    title: str
    author: str = ""
    author_id: str = ""
    length_seconds: int = 0
    thumbnail: str = ""
    live_now: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "author": self.author,
            "author_id": self.author_id,
            "length_seconds": int(self.length_seconds or 0),
            "thumbnail": self.thumbnail,
            "live_now": bool(self.live_now),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MediaTrack:
        return cls(
            video_id=str(data.get("video_id") or "").strip(),
            title=str(data.get("title") or "").strip(),
            author=str(data.get("author") or data.get("channel_title") or "").strip(),
            author_id=str(data.get("author_id") or "").strip(),
            length_seconds=max(0, int(data.get("length_seconds") or data.get("duration_sec") or 0)),
            thumbnail=str(data.get("thumbnail") or data.get("thumb_url") or "").strip(),
            live_now=bool(data.get("live_now", False)),
        )


@dataclass
class PlaybackSnapshot:
    """Thread-safe snapshot of a device's active queue, play mode, and track list."""

    devid: str
    playlist_id: str = ""
    playlist_title: str = ""
    play_mode: str = "sequential"
    play_state: str = "stopped"
    current_index: int = 0
    track_count: int = 0
    remaining_ttl_s: int = 0
    has_next: bool = False
    has_prev: bool = False
    current_track: dict[str, Any] | None = None
    tracks: list[dict[str, Any]] = field(default_factory=list)
    state_seq: int = 0
    epoch_id: int = 0
    media_state: str = "idle"
    interrupt_state: str = "none"
    interrupted_by: str | None = None
    resume_eligible: bool = False
    error_code: str | None = None
    last_intent_id: str | None = None
    last_source: str | None = None
    last_speaker_report_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "devid": self.devid,
            "playlist_id": self.playlist_id,
            "playlist_title": self.playlist_title,
            "play_mode": self.play_mode,
            "play_state": self.play_state,
            "current_index": self.current_index,
            "track_count": self.track_count,
            "remaining_ttl_s": self.remaining_ttl_s,
            "has_next": self.has_next,
            "has_prev": self.has_prev,
            "current_track": self.current_track,
            "tracks": [dict(t) for t in self.tracks],
            "state_seq": int(self.state_seq),
            "epoch_id": int(self.epoch_id),
            "media_state": self.media_state,
            "interrupt_state": self.interrupt_state,
            "interrupted_by": self.interrupted_by,
            "resume_eligible": bool(self.resume_eligible),
            "error_code": self.error_code,
            "last_intent_id": self.last_intent_id,
            "last_source": self.last_source,
            "last_speaker_report_at": self.last_speaker_report_at,
        }


class UpstreamAudioStream:
    """Streaming HTTP response wrapper holding an open upstream connection."""

    def __init__(
        self,
        *,
        status: int,
        content_type: str,
        content_length: int | None,
        content_range: str | None,
        accept_ranges: str | None,
        resp: http.client.HTTPResponse,
        conn: http.client.HTTPConnection,
        method: str = "GET",
    ):
        self.status = int(status)
        self.content_type = content_type
        self.content_length = content_length
        self.content_range = content_range
        self.accept_ranges = accept_ranges
        self._resp = resp
        self._conn = conn
        self._method = method.upper()
        self._closed = False

    def response_headers(self) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if self.accept_ranges:
            hdrs["Accept-Ranges"] = self.accept_ranges
        if self.content_range:
            hdrs["Content-Range"] = self.content_range
        return hdrs

    def iter_chunks(self, chunk_size: int = 65536) -> Iterator[bytes]:
        if self._method == "HEAD":
            return
        try:
            while not self._closed:
                chunk = self._resp.read(chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._resp.close()
        except Exception:
            pass
        try:
            self._conn.close()
        except Exception:
            pass


__all__ = [
    "VALID_INTERRUPT_STATES",
    "VALID_MEDIA_STATES",
    "VALID_PLAY_MODES",
    "VALID_PLAY_STATES",
    "MediaTrack",
    "PlaybackSnapshot",
    "UpstreamAudioStream",
    "project_legacy_play_state",
]
