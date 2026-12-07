"""Thread-safe per-device media queue & opaque token resolver for LAN audio playback."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import random
import re
import secrets
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence

from baoserver.core.media_models import (
    VALID_MEDIA_STATES,
    VALID_PLAY_MODES,
    VALID_PLAY_STATES,
    MediaTrack,
    PlaybackSnapshot,
    project_legacy_play_state,
)

_YT_VIDEO_ID_RX = re.compile(r"^[A-Za-z0-9_-]{11}$")


@dataclass
class _QueueItem:
    track: MediaTrack
    token: str


@dataclass
class _DeviceQueue:
    items: list[_QueueItem]
    index: int
    expires_at: float
    playlist_id: str = ""
    playlist_title: str = ""
    play_mode: str = "sequential"
    play_state: str = "playing"
    shuffle_order: list[int] = field(default_factory=list)
    epoch_id: int | None = None


@dataclass
class _TokenEntry:
    video_id: str
    expires_at: float
    devid: str = ""
    epoch_id: int | None = None


def _clean_choice(raw: str | None, valid: tuple[str, ...], default: str, name: str) -> str:
    val = str(raw or default).strip().lower() or default
    if val not in valid:
        raise ValueError(f"invalid {name}: {raw!r}")
    return val


def _normalize_tracks(tracks: MediaTrack | Sequence[MediaTrack]) -> list[MediaTrack]:
    if isinstance(tracks, MediaTrack):
        return [tracks]
    out = list(tracks)
    if not out:
        raise ValueError("tracks must not be empty")
    return out


class MediaQueueManager:
    """Thread-safe per-device playback queue supporting modes, mutations, and external persistence hooks."""

    def __init__(
        self, *, ttl_s: float = 7200.0, max_devices: int = 256, max_tokens: int = 4096,
        clock: Callable[[], float] | None = None, rng: random.Random | None = None,
        hydration_fn: Callable[[str], Mapping[str, Any] | None] | None = None,
        persist_fn: Callable[[str, dict[str, Any]], None] | None = None,
    ):
        if float(ttl_s) <= 0:
            raise ValueError(f"ttl_s must be > 0, got {ttl_s}")
        self.ttl_s, self.max_devices, self.max_tokens = float(ttl_s), max(1, int(max_devices)), max(1, int(max_tokens))
        self._clock, self._rng = clock or time.monotonic, rng or random.Random()
        self._hydration_fn, self._persist_fn = hydration_fn, persist_fn
        self._lock = threading.RLock()
        self._local = threading.local()
        self._queues: dict[str, _DeviceQueue] = {}
        self._tokens: dict[str, _TokenEntry] = {}

    @contextmanager
    def suppress_persistence(self) -> Iterator[None]:
        """Temporarily suppress `_persist_fn` on the calling thread for actor-owned atomic commits."""
        prev = getattr(self._local, "suppress_persist", False)
        self._local.suppress_persist = True
        try:
            yield
        finally:
            self._local.suppress_persist = prev

    def configure_persistence(
        self, *, hydration_fn: Callable[[str], Mapping[str, Any] | None] | None = None,
        persist_fn: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        """Attach optional external state hydration/persistence callbacks without upward imports."""
        with self._lock:
            self._hydration_fn, self._persist_fn = hydration_fn, persist_fn

    def _evict_locked(self, now: float, *, skip_persist_dev: str = "") -> None:
        evicted: list[tuple[str, _DeviceQueue]] = []
        for d in [k for k, q in self._queues.items() if now >= q.expires_at]:
            q = self._queues.pop(d, None)
            if q is not None:
                evicted.append((d, q))
        for t in [k for k, e in self._tokens.items() if now >= e.expires_at]:
            self._tokens.pop(t, None)
        while len(self._queues) > self.max_devices:
            oldest = min(self._queues, key=lambda d: self._queues[d].expires_at)
            q = self._queues.pop(oldest, None)
            if q is not None:
                evicted.append((oldest, q))
        while len(self._tokens) > self.max_tokens:
            self._tokens.pop(min(self._tokens, key=lambda t: self._tokens[t].expires_at), None)
        for d, q in evicted:
            for it in q.items:
                self._tokens.pop(it.token, None)
            if d == skip_persist_dev:
                continue
            q.play_state = "stopped"
            snap = self._snapshot_locked(d, q, now)
            snap["play_state"] = "stopped"
            snap["media_state"] = "stopped"
            self._persist(d, snap)

    def _new_token_locked(self) -> str:
        for _ in range(8):
            tok = secrets.token_urlsafe(16)
            if tok not in self._tokens:
                return tok
        return secrets.token_urlsafe(24)

    def _mint_items_locked(self, tracks: Sequence[MediaTrack], expires_at: float, *, devid: str = "", epoch_id: int | None = None) -> list[_QueueItem]:
        out: list[_QueueItem] = []
        for tr in tracks:
            tok = self._new_token_locked()
            self._tokens[tok] = _TokenEntry(video_id=tr.video_id, expires_at=expires_at, devid=devid, epoch_id=epoch_id)
            out.append(_QueueItem(track=tr, token=tok))
        return out

    def bind_device_epoch(self, device_id: str, epoch_id: int) -> None:
        """Bind active device queue tokens to `(device_id, epoch_id)` for proxy staleness checks."""
        dev = (device_id or "").strip()
        if not dev:
            return
        with self._lock:
            q = self._queues.get(dev)
            if q is None:
                return
            ep = int(epoch_id)
            q.epoch_id = ep
            for it in q.items:
                ent = self._tokens.get(it.token)
                if ent is not None:
                    ent.devid, ent.epoch_id = dev, ep

    def _sync_shuffle_locked(self, q: _DeviceQueue, *, reset: bool = False) -> None:
        n = len(q.items)
        if q.play_mode != "shuffle":
            q.shuffle_order = list(range(n))
        elif reset or sorted(q.shuffle_order) != list(range(n)):
            rest = [i for i in range(n) if i != q.index]
            self._rng.shuffle(rest)
            q.shuffle_order = [q.index, *rest] if 0 <= q.index < n else rest

    def _bounds_nav_locked(self, q: _DeviceQueue, *, forward: bool) -> bool:
        n = len(q.items)
        if n == 0:
            return False
        if q.play_mode in ("repeat_all", "repeat_one"):
            return True
        if q.play_mode == "shuffle":
            self._sync_shuffle_locked(q)
            pos = q.shuffle_order.index(q.index) if q.index in q.shuffle_order else 0
            return (pos + 1 < len(q.shuffle_order)) if forward else (pos > 0)
        return (q.index + 1 < n) if forward else (q.index > 0)

    def _snapshot_locked(self, dev: str, q: _DeviceQueue | None, now: float) -> dict[str, Any]:
        if q is None or not q.items:
            return PlaybackSnapshot(devid=dev, play_state="stopped", media_state="idle").to_dict()
        idx = max(0, min(q.index, len(q.items) - 1))
        tracks_out = [{"index": i, "video_id": it.track.video_id, "title": it.track.title, "author": it.track.author, "length_seconds": it.track.length_seconds, "thumbnail": it.track.thumbnail, "is_current": i == idx} for i, it in enumerate(q.items)]
        return PlaybackSnapshot(
            devid=dev, playlist_id=q.playlist_id, playlist_title=q.playlist_title, play_mode=q.play_mode,
            play_state=q.play_state, media_state=q.play_state, current_index=idx, track_count=len(q.items),
            remaining_ttl_s=max(0, int(round(q.expires_at - now))),
            has_next=self._bounds_nav_locked(q, forward=True), has_prev=self._bounds_nav_locked(q, forward=False),
            current_track=q.items[idx].track.to_dict(), tracks=tracks_out,
        ).to_dict()

    def _persist(self, dev: str, snap: dict[str, Any]) -> None:
        if getattr(self._local, "suppress_persist", False) or self._persist_fn is None:
            return
        try:
            self._persist_fn(dev, snap)
        except Exception:
            pass

    def _commit_locked(self, dev: str, q: _DeviceQueue, now: float) -> dict[str, Any]:
        q.expires_at = now + self.ttl_s
        return self._snapshot_locked(dev, q, now)

    def _maybe_hydrate_locked(self, dev: str, now: float) -> _DeviceQueue | None:
        q = self._queues.get(dev)
        if (q is not None and q.items) or self._hydration_fn is None or not dev:
            return q
        try:
            raw = self._hydration_fn(dev)
        except Exception:
            return q
        if not isinstance(raw, Mapping) or not (raw.get("tracks") or []):
            return q
        tracks = [t for t in (x if isinstance(x, MediaTrack) else MediaTrack.from_dict(dict(x)) for x in raw["tracks"]) if t.video_id]
        if not tracks:
            return q
        expires_at = now + self.ttl_s
        raw_ep = raw.get("epoch_id")
        hyd_ep = int(raw_ep) if raw_ep is not None else None
        items = self._mint_items_locked(tracks, expires_at, devid=dev, epoch_id=hyd_ep)
        shuf = [int(i) for i in (raw.get("shuffle_order") or []) if isinstance(i, int) or str(i).isdigit()]
        raw_media = str(raw.get("media_state") or "").strip().lower()
        hyd_state = (
            project_legacy_play_state(raw_media)
            if raw_media in VALID_MEDIA_STATES
            else _clean_choice(raw.get("play_state"), VALID_PLAY_STATES, "playing", "play_state")
        )
        q = _DeviceQueue(
            items=items, index=max(0, min(int(raw.get("current_index") or 0), len(items) - 1)), expires_at=expires_at,
            playlist_id=str(raw.get("playlist_id") or "").strip(), playlist_title=str(raw.get("playlist_title") or "").strip(),
            play_mode=_clean_choice(raw.get("play_mode"), VALID_PLAY_MODES, "sequential", "play_mode"),
            play_state=hyd_state,
            shuffle_order=shuf if sorted(shuf) == list(range(len(items))) else [],
            epoch_id=hyd_ep,
        )
        self._sync_shuffle_locked(q, reset=False)
        self._queues[dev] = q
        self._evict_locked(now)
        return q

    def _require_queue_locked(self, dev: str, now: float) -> _DeviceQueue:
        q = self._maybe_hydrate_locked(dev, now)
        if q is None or not q.items:
            raise ValueError("no active queue for device")
        return q

    def _activate_index_locked(self, dev: str, q: _DeviceQueue, index: int, now: float) -> tuple[MediaTrack, str, bool, dict[str, Any]]:
        q.index, q.play_state, q.expires_at = index, "playing", now + self.ttl_s
        cur = q.items[q.index]
        self._tokens[cur.token] = _TokenEntry(video_id=cur.track.video_id, expires_at=q.expires_at, devid=dev, epoch_id=q.epoch_id)
        return cur.track, cur.token, self._bounds_nav_locked(q, forward=True), self._snapshot_locked(dev, q, now)

    def set_queue(
        self, device_id: str, tracks: Sequence[MediaTrack], *,
        playlist_id: str = "", playlist_title: str = "", play_mode: str | None = None,
        current_index: int = 0, play_state: str = "playing", shuffle_order: Sequence[int] | None = None,
    ) -> tuple[MediaTrack, str, bool]:
        dev = (device_id or "").strip()
        if not dev:
            raise ValueError("device_id must not be empty")
        track_list, eff_state, now = _normalize_tracks(tracks), _clean_choice(play_state, VALID_PLAY_STATES, "playing", "play_state"), self._clock()
        expires_at = now + self.ttl_s
        with self._lock:
            self._evict_locked(now, skip_persist_dev=dev)
            eff_mode = _clean_choice(play_mode, VALID_PLAY_MODES, "sequential", "play_mode") if play_mode is not None else "sequential"
            items = self._mint_items_locked(track_list, expires_at, devid=dev)
            idx = max(0, min(int(current_index), len(items) - 1))
            shuf = [int(i) for i in (shuffle_order or [])]
            q = _DeviceQueue(
                items=items, index=idx, expires_at=expires_at, playlist_id=str(playlist_id or "").strip(),
                playlist_title=str(playlist_title or "").strip(), play_mode=eff_mode, play_state=eff_state,
                shuffle_order=shuf if sorted(shuf) == list(range(len(items))) else [],
            )
            self._sync_shuffle_locked(q, reset=(eff_mode == "shuffle" and not q.shuffle_order))
            self._queues[dev] = q
            self._evict_locked(now, skip_persist_dev=dev)
            snap, cur, has_next = self._snapshot_locked(dev, q, now), items[idx], self._bounds_nav_locked(q, forward=True)
            self._persist(dev, snap)
        return cur.track, cur.token, has_next

    def issue_preview_token(self, video_id: str, *, ttl_s: float = 300.0) -> str:
        """Issue an ephemeral stream token for a YouTube video without modifying any device queue."""
        vid = str(video_id or "").strip()
        if not _YT_VIDEO_ID_RX.fullmatch(vid):
            raise ValueError(f"invalid video_id: {video_id!r}")
        if float(ttl_s) <= 0:
            raise ValueError(f"ttl_s must be > 0, got {ttl_s}")
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            tok = self._new_token_locked()
            self._tokens[tok] = _TokenEntry(video_id=vid, expires_at=now + float(ttl_s))
            self._evict_locked(now)
            return tok

    def has_active_queue(self, device_id: str) -> bool:
        dev, now = (device_id or "").strip(), self._clock()
        if not dev:
            return False
        with self._lock:
            self._evict_locked(now)
            q = self._queues.get(dev)
            return q is not None and bool(q.items)

    def current_track(self, device_id: str) -> tuple[MediaTrack, str, bool] | None:
        dev, now = (device_id or "").strip(), self._clock()
        if not dev:
            return None
        with self._lock:
            self._evict_locked(now)
            q = self._maybe_hydrate_locked(dev, now)
            if q is None or not q.items:
                return None
            return q.items[q.index].track, q.items[q.index].token, self._bounds_nav_locked(q, forward=True)

    def _step_track(self, device_id: str, direction: int) -> tuple[MediaTrack, str, bool] | None:
        dev, now = (device_id or "").strip(), self._clock()
        if not dev:
            return None
        with self._lock:
            self._evict_locked(now)
            q = self._maybe_hydrate_locked(dev, now)
            if q is None or not q.items:
                return None
            n = len(q.items)
            if q.play_mode == "repeat_one":
                target_idx = q.index
            elif q.play_mode == "repeat_all":
                target_idx = (q.index + direction) % n
            elif q.play_mode == "shuffle":
                self._sync_shuffle_locked(q)
                pos = (q.shuffle_order.index(q.index) if q.index in q.shuffle_order else 0) + direction
                if not (0 <= pos < len(q.shuffle_order)):
                    return None
                target_idx = q.shuffle_order[pos]
            else:
                target_idx = q.index + direction
                if not (0 <= target_idx < n):
                    return None
            tr, tok, has_next, snap = self._activate_index_locked(dev, q, target_idx, now)
            self._persist(dev, snap)
        return tr, tok, has_next

    def _update_attr(self, device_id: str, *, play_mode: str | None = None, play_state: str | None = None) -> dict[str, Any]:
        dev = (device_id or "").strip()
        if not dev:
            raise ValueError("device_id must not be empty")
        mode = _clean_choice(play_mode, VALID_PLAY_MODES, "sequential", "play_mode") if play_mode is not None else None
        state = _clean_choice(play_state, VALID_PLAY_STATES, "stopped", "play_state") if play_state is not None else None
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._maybe_hydrate_locked(dev, now)
            if q is None:
                return PlaybackSnapshot(devid=dev, play_mode=mode or "sequential", play_state=state or "stopped", media_state=state or "idle").to_dict()
            if mode is not None:
                q.play_mode = mode
                self._sync_shuffle_locked(q, reset=(mode == "shuffle"))
            if state is not None:
                q.play_state = state
            q.expires_at = now + self.ttl_s
            snap = self._snapshot_locked(dev, q, now)
            self._persist(dev, snap)
        return snap

    def set_play_mode(self, device_id: str, play_mode: str) -> dict[str, Any]: return self._update_attr(device_id, play_mode=play_mode)
    def set_play_state(self, device_id: str, play_state: str) -> dict[str, Any]: return self._update_attr(device_id, play_state=play_state)
    def next_track(self, device_id: str) -> tuple[MediaTrack, str, bool] | None: return self._step_track(device_id, +1)
    def prev_track(self, device_id: str) -> tuple[MediaTrack, str, bool] | None: return self._step_track(device_id, -1)
    def insert_next(self, device_id: str, tracks: MediaTrack | Sequence[MediaTrack]) -> dict[str, Any]: return self._insert_tracks(device_id, tracks, at_end=False)
    def append(self, device_id: str, tracks: MediaTrack | Sequence[MediaTrack]) -> dict[str, Any]: return self._insert_tracks(device_id, tracks, at_end=True)

    def _insert_tracks(self, device_id: str, tracks: MediaTrack | Sequence[MediaTrack], *, at_end: bool) -> dict[str, Any]:
        dev = (device_id or "").strip()
        if not dev:
            raise ValueError("device_id must not be empty")
        new_tracks, now = _normalize_tracks(tracks), self._clock()
        expires_at = now + self.ttl_s
        with self._lock:
            self._evict_locked(now)
            q = self._maybe_hydrate_locked(dev, now)
            if q is None or not q.items:
                self.set_queue(dev, new_tracks)
                return self.snapshot(dev, hydrate=False)
            new_items = self._mint_items_locked(new_tracks, expires_at, devid=dev, epoch_id=q.epoch_id)
            insert_at = len(q.items) if at_end else (q.index + 1)
            q.items[insert_at:insert_at] = new_items
            shifted = [i + len(new_items) if i >= insert_at else i for i in q.shuffle_order]
            new_indices = list(range(insert_at, insert_at + len(new_items)))
            if q.play_mode == "shuffle" and not at_end:
                pos = shifted.index(q.index) if q.index in shifted else 0
                shifted[pos + 1 : pos + 1] = new_indices
            else:
                shifted.extend(new_indices)
            q.shuffle_order = shifted
            snap = self._commit_locked(dev, q, now)
            self._persist(dev, snap)
        return snap

    def reorder(self, device_id: str, from_index: int, to_index: int) -> dict[str, Any]:
        dev, now = (device_id or "").strip(), self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._require_queue_locked(dev, now)
            if not (0 <= from_index < len(q.items)) or not (0 <= to_index < len(q.items)):
                raise IndexError("track index out of range")
            if from_index != to_index:
                indexed = list(enumerate(q.items))
                indexed.insert(to_index, indexed.pop(from_index))
                old_to_new = {old_i: new_i for new_i, (old_i, _) in enumerate(indexed)}
                q.items, q.index = [it for _, it in indexed], old_to_new[q.index]
                q.shuffle_order = [old_to_new[i] for i in q.shuffle_order if i in old_to_new]
            snap = self._commit_locked(dev, q, now)
            self._persist(dev, snap)
        return snap

    def jump_to(self, device_id: str, index: int) -> tuple[MediaTrack, str, bool]:
        dev, now = (device_id or "").strip(), self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._require_queue_locked(dev, now)
            if not (0 <= index < len(q.items)):
                raise IndexError("track index out of range")
            tr, tok, has_next, snap = self._activate_index_locked(dev, q, index, now)
            self._persist(dev, snap)
        return tr, tok, has_next

    def remove(self, device_id: str, index: int) -> dict[str, Any]:
        dev, now = (device_id or "").strip(), self._clock()
        with self._lock:
            self._evict_locked(now)
            q = self._require_queue_locked(dev, now)
            if not (0 <= index < len(q.items)):
                raise IndexError("track index out of range")
            self._tokens.pop(q.items.pop(index).token, None)
            if not q.items:
                self._queues.pop(dev, None)
                snap = self._snapshot_locked(dev, None, now)
            else:
                if index < q.index:
                    q.index -= 1
                elif q.index >= len(q.items):
                    q.index = len(q.items) - 1
                q.shuffle_order = [i - 1 if i > index else i for i in q.shuffle_order if i != index]
                self._sync_shuffle_locked(q, reset=False)
                snap = self._commit_locked(dev, q, now)
            self._persist(dev, snap)
        return snap

    def snapshot(self, device_id: str, *, hydrate: bool = True) -> dict[str, Any]:
        dev, now = (device_id or "").strip(), self._clock()
        if not dev: return PlaybackSnapshot(devid="", play_state="stopped").to_dict()
        with self._lock:
            self._evict_locked(now)
            return self._snapshot_locked(dev, self._maybe_hydrate_locked(dev, now) if hydrate else self._queues.get(dev), now)

    def resolve_token_context(self, token: str) -> tuple[str, str, int | None] | None:
        """Resolve an opaque stream token into `(video_id, devid, epoch_id)` and refresh TTL."""
        tok, now = (token or "").strip(), self._clock()
        if not tok:
            return None
        with self._lock:
            self._evict_locked(now)
            ent = self._tokens.get(tok)
            if ent is None:
                return None
            ent.expires_at = now + self.ttl_s
            return ent.video_id, ent.devid, ent.epoch_id

    def resolve_token(self, token: str) -> str | None:
        ctx = self.resolve_token_context(token)
        return ctx[0] if ctx is not None else None

    def update_limits(self, *, ttl_s: float | None = None, max_devices: int | None = None, max_tokens: int | None = None) -> None:
        now = self._clock()
        with self._lock:
            if ttl_s is not None:
                if float(ttl_s) <= 0: raise ValueError(f"ttl_s must be > 0, got {ttl_s}")
                self.ttl_s = float(ttl_s)
            if max_devices is not None: self.max_devices = max(1, int(max_devices))
            if max_tokens is not None: self.max_tokens = max(1, int(max_tokens))
            self._evict_locked(now)

    def stats(self) -> dict[str, int]:
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            return {"active_queues": len(self._queues), "active_tokens": len(self._tokens)}

    def list_queues(self) -> list[dict[str, Any]]:
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            return [{**self._snapshot_locked(d, self._queues[d], now), "current_title": self._queues[d].items[self._queues[d].index].track.title if self._queues[d].items else ""} for d in sorted(self._queues.keys())]

    def clear_device(self, device_id: str) -> dict[str, Any]:
        dev, now = (device_id or "").strip(), self._clock()
        if not dev:
            return {"cleared": False, "cleared_queues": 0, "cleared_tokens": 0}
        with self._lock:
            self._evict_locked(now, skip_persist_dev=dev)
            q = self._queues.pop(dev, None)
            tok_cnt = sum(1 for it in q.items if self._tokens.pop(it.token, None) is not None) if q is not None else 0
            cleared_snap = self._snapshot_locked(dev, None, now)
            cleared_snap["play_state"] = "stopped"
            cleared_snap["media_state"] = "idle"
            self._persist(dev, cleared_snap)
            if q is None:
                return {"cleared": False, "cleared_queues": 0, "cleared_tokens": 0}
            return {"cleared": True, "cleared_queues": 1, "cleared_tokens": tok_cnt}

    def clear_all(self) -> dict[str, int]:
        with self._lock:
            q_cnt, t_cnt = len(self._queues), len(self._tokens)
            self._queues.clear(), self._tokens.clear()
            return {"cleared_queues": q_cnt, "cleared_tokens": t_cnt}


__all__ = ["MediaQueueManager"]
