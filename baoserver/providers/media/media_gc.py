"""LRU garbage collector and status inspector for SharedMediaStore."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from baoserver.providers.media.shared_store import SharedMediaStore, TMP_PREFIX

_LOGGER = logging.getLogger("baoserver.providers.media.media_gc")


class MediaGarbageCollector:
    """Enforces unpinned byte quota via LRU eviction while protecting pinned tracks."""

    def __init__(
        self,
        store: SharedMediaStore,
        *,
        max_unpinned_gb: float = 20.0,
        max_unpinned_bytes: int | None = None,
        stale_tmp_age_s: float = 3600.0,
        pinned_ids_fn: Callable[[], set[str]] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.max_unpinned_gb = max(0.0, float(max_unpinned_gb))
        self.max_unpinned_bytes_override = int(max_unpinned_bytes) if max_unpinned_bytes is not None else None
        self.stale_tmp_age_s = max(1.0, float(stale_tmp_age_s))
        self.pinned_ids_fn = pinned_ids_fn
        self._log_fn = log_fn
        self._sweep_lock = threading.Lock()

    def budget_bytes(self) -> int:
        if self.max_unpinned_bytes_override is not None:
            return max(0, self.max_unpinned_bytes_override)
        return int(self.max_unpinned_gb * (1024 ** 3))

    def _resolve_pinned(self, explicit: set[str] | None) -> set[str]:
        if explicit is not None:
            return {str(v).strip() for v in explicit if str(v).strip()}
        if self.pinned_ids_fn is not None:
            try:
                return {str(v).strip() for v in self.pinned_ids_fn() if str(v).strip()}
            except Exception:
                return set()
        return set()

    def _cleanup_stale_temps(self, now_epoch: float) -> int:
        v1 = self.store.v1_root()
        if not os.path.isdir(v1):
            return 0
        removed = 0
        cutoff = now_epoch - self.stale_tmp_age_s
        try:
            with os.scandir(v1) as shard_it:
                for shard_de in shard_it:
                    if not shard_de.is_dir(follow_symlinks=False):
                        continue
                    with os.scandir(shard_de.path) as vid_it:
                        for vid_de in vid_it:
                            if not vid_de.is_dir(follow_symlinks=False):
                                continue
                            with os.scandir(vid_de.path) as item_it:
                                for de in item_it:
                                    if not de.name.startswith(TMP_PREFIX):
                                        continue
                                    try:
                                        if de.stat(follow_symlinks=False).st_mtime < cutoff:
                                            os.unlink(de.path)
                                            removed += 1
                                    except OSError:
                                        pass
        except OSError:
            pass
        return removed

    def sweep_once(
        self,
        *,
        pinned_ids: set[str] | None = None,
        now_epoch: float | None = None,
    ) -> dict[str, Any]:
        """Sweep stale .tmp.* files and evict oldest unpinned tracks above budget."""
        budget = self.budget_bytes()
        if not self.store.is_mounted():
            return {
                "ok": True,
                "mounted": False,
                "pinned_count": 0,
                "ready_count": 0,
                "evicted_count": 0,
                "reclaimed_bytes": 0,
                "unpinned_bytes_after": 0,
                "max_unpinned_bytes": budget,
                "stale_tmp_removed": 0,
            }

        now = float(now_epoch if now_epoch is not None else time.time())
        with self._sweep_lock:
            pinned = self._resolve_pinned(pinned_ids)
            stale_removed = self._cleanup_stale_temps(now)
            entries = self.store.iter_ready_entries()

            pinned_entries = [e for e in entries if e["video_id"] in pinned]
            unpinned_entries = [e for e in entries if e["video_id"] not in pinned]
            unpinned_total = sum(int(e["total_bytes"]) for e in unpinned_entries)

            evicted_count = 0
            reclaimed_bytes = 0
            if unpinned_total > budget:
                unpinned_entries.sort(key=lambda e: (float(e["mtime"]), str(e["video_id"])))
                for victim in unpinned_entries:
                    if unpinned_total <= budget:
                        break
                    freed = self.store.remove_track(str(victim["video_id"]))
                    unpinned_total = max(0, unpinned_total - int(victim["total_bytes"]))
                    reclaimed_bytes += freed
                    evicted_count += 1

            evt = {
                "kind": "media.gc.swept",
                "pinned_count": len(pinned_entries),
                "evicted_count": evicted_count,
                "reclaimed_bytes": reclaimed_bytes,
                "unpinned_bytes_after": unpinned_total,
            }
            if self._log_fn is not None:
                try:
                    self._log_fn(evt)
                except Exception:
                    pass
            else:
                _LOGGER.info("%s", json.dumps(evt, ensure_ascii=False))
            return {
                "ok": True,
                "mounted": True,
                "pinned_count": len(pinned_entries),
                "ready_count": len(entries) - evicted_count,
                "evicted_count": evicted_count,
                "reclaimed_bytes": reclaimed_bytes,
                "unpinned_bytes_after": unpinned_total,
                "max_unpinned_bytes": budget,
                "stale_tmp_removed": stale_removed,
            }

    def compute_status(
        self,
        *,
        pinned_ids: set[str] | None = None,
        inflight_count: int = 0,
    ) -> dict[str, Any]:
        """Compute CacheStatusResponse snapshot."""
        budget = self.budget_bytes()
        configured = self.store.is_configured()
        mounted = self.store.is_mounted()
        pinned = self._resolve_pinned(pinned_ids)
        if not mounted:
            return {
                "ok": True,
                "configured": configured,
                "mounted": False,
                "shared_dir": self.store.shared_dir,
                "ready_count": 0,
                "pinned_count": len(pinned),
                "unpinned_bytes": 0,
                "max_unpinned_bytes": budget,
                "inflight_count": max(0, int(inflight_count)),
            }
        try:
            entries = self.store.iter_ready_entries()
        except Exception:
            entries = []
        ready_ids = {str(e["video_id"]) for e in entries}
        pinned_ready = len(ready_ids & pinned)
        unpinned_bytes = sum(int(e["total_bytes"]) for e in entries if e["video_id"] not in pinned)
        return {
            "ok": True,
            "configured": configured,
            "mounted": True,
            "shared_dir": self.store.shared_dir,
            "ready_count": len(entries),
            "pinned_count": pinned_ready,
            "unpinned_bytes": unpinned_bytes,
            "max_unpinned_bytes": budget,
            "inflight_count": max(0, int(inflight_count)),
        }

    def start_periodic_timer(self, interval_s: float = 3600.0) -> Callable[[], None]:
        """Start daemon GC timer running every interval_s; returns clean stop() callback."""
        stop_ev = threading.Event()
        period = max(5.0, float(interval_s))

        def _loop() -> None:
            while not stop_ev.wait(period):
                try:
                    self.sweep_once()
                except Exception:
                    pass

        th = threading.Thread(target=_loop, name="shared-media-gc", daemon=True)
        th.start()

        def _stop() -> None:
            stop_ev.set()
            th.join(timeout=2.0)

        return _stop


__all__ = ["MediaGarbageCollector"]
