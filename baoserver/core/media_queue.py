"""Thread-safe per-device media queue & opaque token resolver for LAN audio playback."""
from __future__ import annotations

from dataclasses import dataclass
import secrets
import threading
import time
from typing import Callable, Sequence

from baoserver.providers.media.ytlite import MediaTrack


@dataclass
class _QueueItem:
    track: MediaTrack
    token: str


@dataclass
class _DeviceQueue:
    items: list[_QueueItem]
    index: int
    expires_at: float


@dataclass
class _TokenEntry:
    video_id: str
    expires_at: float


class MediaQueueManager:
    """Per-device thread-safe media playback queue with TTL-bounded opaque tokens."""

    def __init__(
        self,
        *,
        ttl_s: float = 7200.0,
        max_devices: int = 256,
        max_tokens: int = 4096,
        clock: Callable[[], float] | None = None,
    ):
        if float(ttl_s) <= 0:
            raise ValueError(f"ttl_s must be > 0, got {ttl_s}")
        self.ttl_s = float(ttl_s)
        self.max_devices = max(1, int(max_devices))
        self.max_tokens = max(1, int(max_tokens))
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._queues: dict[str, _DeviceQueue] = {}
        self._tokens: dict[str, _TokenEntry] = {}

    def _evict_locked(self, now: float) -> None:
        expired_devs = [dev for dev, q in self._queues.items() if now >= q.expires_at]
        for dev in expired_devs:
            self._queues.pop(dev, None)

        expired_toks = [tok for tok, ent in self._tokens.items() if now >= ent.expires_at]
        for tok in expired_toks:
            self._tokens.pop(tok, None)

        while len(self._queues) > self.max_devices:
            oldest_dev = min(self._queues, key=lambda d: self._queues[d].expires_at)
            self._queues.pop(oldest_dev, None)

        while len(self._tokens) > self.max_tokens:
            oldest_tok = min(self._tokens, key=lambda t: self._tokens[t].expires_at)
            self._tokens.pop(oldest_tok, None)

    def _new_token_locked(self) -> str:
        for _ in range(8):
            tok = secrets.token_urlsafe(16)
            if tok not in self._tokens:
                return tok
        return secrets.token_urlsafe(24)

    def set_queue(
        self,
        device_id: str,
        tracks: Sequence[MediaTrack],
    ) -> tuple[MediaTrack, str, bool]:
        dev = (device_id or "").strip()
        if not dev:
            raise ValueError("device_id must not be empty")
        track_list = list(tracks)
        if not track_list:
            raise ValueError("tracks must not be empty")

        now = self._clock()
        expires_at = now + self.ttl_s
        with self._lock:
            self._evict_locked(now)
            items: list[_QueueItem] = []
            for tr in track_list:
                tok = self._new_token_locked()
                self._tokens[tok] = _TokenEntry(video_id=tr.video_id, expires_at=expires_at)
                items.append(_QueueItem(track=tr, token=tok))
            self._queues[dev] = _DeviceQueue(items=items, index=0, expires_at=expires_at)
            self._evict_locked(now)
            first = items[0]
            has_next = len(items) > 1
            return first.track, first.token, has_next

    def has_active_queue(self, device_id: str) -> bool:
        dev = (device_id or "").strip()
        if not dev:
            return False
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._queues.get(dev)
            return q is not None and bool(q.items)

    def current_track(self, device_id: str) -> tuple[MediaTrack, str, bool] | None:
        dev = (device_id or "").strip()
        if not dev:
            return None
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._queues.get(dev)
            if q is None or not q.items:
                return None
            cur = q.items[q.index]
            has_next = (q.index + 1) < len(q.items)
            return cur.track, cur.token, has_next

    def next_track(self, device_id: str) -> tuple[MediaTrack, str, bool] | None:
        dev = (device_id or "").strip()
        if not dev:
            return None
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._queues.get(dev)
            if q is None or not q.items:
                return None
            if (q.index + 1) >= len(q.items):
                return None
            q.index += 1
            expires_at = now + self.ttl_s
            q.expires_at = expires_at
            cur = q.items[q.index]
            self._tokens[cur.token] = _TokenEntry(video_id=cur.track.video_id, expires_at=expires_at)
            has_next = (q.index + 1) < len(q.items)
            return cur.track, cur.token, has_next

    def prev_track(self, device_id: str) -> tuple[MediaTrack, str, bool] | None:
        dev = (device_id or "").strip()
        if not dev:
            return None
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._queues.get(dev)
            if q is None or not q.items:
                return None
            if q.index <= 0:
                return None
            q.index -= 1
            expires_at = now + self.ttl_s
            q.expires_at = expires_at
            cur = q.items[q.index]
            self._tokens[cur.token] = _TokenEntry(video_id=cur.track.video_id, expires_at=expires_at)
            has_next = (q.index + 1) < len(q.items)
            return cur.track, cur.token, has_next

    def resolve_token(self, token: str) -> str | None:
        tok = (token or "").strip()
        if not tok:
            return None
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            ent = self._tokens.get(tok)
            if ent is None:
                return None
            ent.expires_at = now + self.ttl_s
            return ent.video_id


__all__ = ["MediaQueueManager"]
