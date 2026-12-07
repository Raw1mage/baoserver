"""Thread-safe per-device SSE event bus for real-time playback state synchronization."""
from __future__ import annotations

from collections import deque
import json
import queue
import threading
from typing import Any, Callable, Iterator, Mapping

DEFAULT_QUEUE_MAXSIZE = 32
DEFAULT_KEEPALIVE_S = 15.0
DEFAULT_REPLAY_LIMIT = 64
KEEPALIVE_FRAME = b": keepalive\n\n"
_STOP = object()


def format_sse_snapshot(payload: Mapping[str, Any], *, event: str = "snapshot") -> bytes:
    """Format a playback snapshot payload as one SSE `bytes` frame."""
    seq = int(payload.get("state_seq") or 0)
    data = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\nid: {seq}\ndata: {data}\n\n".encode("utf-8")


def _parse_last_event_id(raw: str | int | None) -> int | None:
    if raw is None:
        return None
    txt = str(raw).strip()
    if not txt:
        return None
    try:
        val = int(txt)
        return val if val >= 0 else None
    except ValueError:
        return None


def _clone_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    for k in ("tracks", "active_nags"):
        if isinstance(out.get(k), list):
            out[k] = [dict(t) if isinstance(t, Mapping) else t for t in out[k]]
    for k in ("current_track", "playback", "mqtt"):
        if isinstance(out.get(k), Mapping):
            nested = dict(out[k])
            if isinstance(nested.get("tracks"), list):
                nested["tracks"] = [dict(t) if isinstance(t, Mapping) else t for t in nested["tracks"]]
            if isinstance(nested.get("current_track"), Mapping):
                nested["current_track"] = dict(nested["current_track"])
            out[k] = nested
    return out


class _Subscriber:
    __slots__ = ("queue", "closed", "_put_lock")

    def __init__(self, maxsize: int) -> None:
        self.queue: queue.Queue[Any] = queue.Queue(maxsize=maxsize)
        self.closed = False
        self._put_lock = threading.Lock()

    def push_latest(self, item: Any) -> None:
        with self._put_lock:
            if self.closed:
                return
            try:
                self.queue.put_nowait(item)
            except queue.Full:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.queue.put_nowait(item)
                except queue.Full:
                    pass

    def close(self) -> None:
        with self._put_lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.queue.put_nowait(_STOP)
            except queue.Full:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.queue.put_nowait(_STOP)
                except queue.Full:
                    pass


class PlaybackEventBus:
    """Per-device SSE fan-out bus with bounded coalesce-latest subscriber queues."""

    def __init__(
        self,
        *,
        max_queue_size: int = DEFAULT_QUEUE_MAXSIZE,
        keepalive_s: float = DEFAULT_KEEPALIVE_S,
        replay_limit: int = DEFAULT_REPLAY_LIMIT,
        enrich_fn: Callable[[str, Mapping[str, Any]], Mapping[str, Any]] | None = None,
    ) -> None:
        self.max_queue_size = max(1, int(max_queue_size))
        self.keepalive_s = max(0.01, float(keepalive_s))
        self.replay_limit = max(1, int(replay_limit))
        self._enrich_fn = enrich_fn
        self._lock = threading.Lock()
        self._subs: dict[str, set[_Subscriber]] = {}
        self._latest: dict[str, dict[str, Any]] = {}
        self._history: dict[str, deque[dict[str, Any]]] = {}

    def set_enricher(self, enrich_fn: Callable[[str, Mapping[str, Any]], Mapping[str, Any]] | None) -> None:
        with self._lock:
            self._enrich_fn = enrich_fn

    def _apply_enricher(self, dev: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        fn = self._enrich_fn
        raw = fn(dev, payload) if fn is not None else payload
        return _clone_payload(raw)

    def publish(self, devid: str, snapshot_payload: Mapping[str, Any]) -> int:
        """Publish an immutable snapshot copy to all active subscribers of `devid`."""
        dev = (devid or "").strip()
        if not dev:
            return 0
        snap = self._apply_enricher(dev, snapshot_payload)
        with self._lock:
            self._latest[dev] = snap
            hist = self._history.setdefault(dev, deque(maxlen=self.replay_limit))
            hist.append(snap)
            subs = list(self._subs.get(dev) or ())
        for sub in subs:
            sub.push_latest(snap)
        return len(subs)

    def latest_snapshot(self, devid: str) -> dict[str, Any] | None:
        dev = (devid or "").strip()
        if not dev:
            return None
        with self._lock:
            snap = self._latest.get(dev)
            return _clone_payload(snap) if snap is not None else None

    def subscriber_count(self, devid: str | None = None) -> int:
        with self._lock:
            if devid is not None:
                return len(self._subs.get((devid or "").strip()) or ())
            return sum(len(s) for s in self._subs.values())

    def _unsubscribe(self, dev: str, sub: _Subscriber) -> None:
        sub.close()
        with self._lock:
            bucket = self._subs.get(dev)
            if bucket is not None:
                bucket.discard(sub)
                if not bucket:
                    self._subs.pop(dev, None)

    def _seed_initial_frames(
        self,
        dev: str,
        last_seq: int | None,
        initial_snapshot: Mapping[str, Any] | None,
    ) -> tuple[list[dict[str, Any]], int]:
        latest = self._latest.get(dev)
        hist = list(self._history.get(dev) or ())
        fallback = latest or (self._apply_enricher(dev, initial_snapshot) if initial_snapshot is not None else None)
        if last_seq is None:
            return ([fallback] if fallback is not None else []), -1
        if latest is None:
            if fallback is not None and int(fallback.get("state_seq") or 0) != last_seq:
                return [fallback], -1
            return [], last_seq
        latest_seq = int(latest.get("state_seq") or 0)
        if last_seq == latest_seq:
            return [], last_seq
        if last_seq > latest_seq:
            return [latest], -1
        if hist and int(hist[0].get("state_seq") or 0) <= last_seq + 1:
            return [item for item in hist if int(item.get("state_seq") or 0) > last_seq], last_seq
        return [latest], -1

    def subscribe(
        self,
        devid: str,
        *,
        last_event_id: str | int | None = None,
        initial_snapshot: Mapping[str, Any] | None = None,
        keepalive_s: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> Iterator[bytes]:
        """Yield SSE-encoded snapshot and keepalive byte chunks until client disconnect."""
        dev = (devid or "").strip()
        if not dev:
            return
        eff_keepalive = self.keepalive_s if keepalive_s is None else max(0.01, float(keepalive_s))
        last_seq = _parse_last_event_id(last_event_id)
        sub = _Subscriber(self.max_queue_size)
        with self._lock:
            seed, sent_seq = self._seed_initial_frames(dev, last_seq, initial_snapshot)
            self._subs.setdefault(dev, set()).add(sub)

        try:
            for item in seed:
                seq = int(item.get("state_seq") or 0)
                if seq > sent_seq or sent_seq < 0:
                    yield format_sse_snapshot(item)
                    sent_seq = max(sent_seq, seq)
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    evt = sub.queue.get(timeout=eff_keepalive)
                except queue.Empty:
                    if stop_event is not None and stop_event.is_set():
                        break
                    yield KEEPALIVE_FRAME
                    continue
                if evt is _STOP or sub.closed:
                    break
                seq = int(evt.get("state_seq") or 0)
                if seq <= sent_seq and sent_seq >= 0:
                    continue
                yield format_sse_snapshot(evt)
                sent_seq = seq
        finally:
            self._unsubscribe(dev, sub)

    def close(self) -> None:
        with self._lock:
            all_subs = [sub for bucket in self._subs.values() for sub in bucket]
            self._subs.clear()
        for sub in all_subs:
            sub.close()


__all__ = [
    "DEFAULT_KEEPALIVE_S",
    "DEFAULT_QUEUE_MAXSIZE",
    "KEEPALIVE_FRAME",
    "PlaybackEventBus",
    "format_sse_snapshot",
]
