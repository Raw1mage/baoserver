"""SQLite v10 PlaylistStore: playlists, item reorder, playback state hydration, and history (A53)."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Callable, Sequence

from baoserver.core.media_models import (
    MediaTrack,
    VALID_INTERRUPT_STATES,
    VALID_MEDIA_STATES,
    VALID_PLAY_MODES,
    VALID_PLAY_STATES,
    project_legacy_play_state,
)
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalNotFoundError,
    PortalValidationError,
    utc_now_iso,
)
from baoserver.portal.migrations import table_columns

MAX_PLAYLIST_ITEMS = 500
MAX_PLAY_HISTORY_LIMIT = 200
VALID_HISTORY_SOURCES: tuple[str, ...] = ("speaker", "browser", "voice", "alarm")

_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")
_YT_VIDEO_ID_RX = re.compile(r"^[A-Za-z0-9_-]{6,32}$")


def _clean_text(raw: Any, field: str, *, max_len: int = 120, required: bool = False) -> str:
    txt = _CONTROL_CHARS_RX.sub(" ", str(raw or "")).strip()
    if required and not txt:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field} must not be empty")
    if len(txt) > max_len:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field} exceeds max length {max_len}")
    return txt


def _clean_video_id(raw: Any) -> str:
    vid = str(raw or "").strip()
    if not _YT_VIDEO_ID_RX.fullmatch(vid):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"invalid YouTube video_id: {raw!r}")
    return vid


def _normalize_mode(raw: Any) -> str:
    mode = str(raw or "sequential").strip().lower()
    if mode not in VALID_PLAY_MODES:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"invalid play_mode {raw!r}; expected {VALID_PLAY_MODES}")
    return mode


def _normalize_state(raw: Any) -> str:
    st = str(raw or "stopped").strip().lower()
    if st not in VALID_PLAY_STATES:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"invalid play_state {raw!r}; expected {VALID_PLAY_STATES}")
    return st


def _serialize_playlist(row: dict[str, Any]) -> dict[str, Any]:
    out = {
        "playlist_id": str(row["playlist_id"]),
        "user_id": str(row["user_id"]),
        "name": str(row["name"]),
        "alias": str(row.get("alias") or ""),
        "description": str(row.get("description") or ""),
        "source_url": str(row.get("source_url") or ""),
        "pinned": bool(row.get("pinned")),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }
    if "item_count" in row:
        out["item_count"] = int(row.get("item_count") or 0)
    return out


def _serialize_item(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "item_id": str(row["item_id"]),
        "playlist_id": str(row["playlist_id"]),
        "position": int(row["position"]),
        "video_id": str(row["video_id"]),
        "title": str(row["title"]),
        "channel_title": str(row.get("channel_title") or ""),
        "duration_sec": int(row.get("duration_sec") or 0),
        "thumb_url": str(row.get("thumb_url") or ""),
        "added_at": str(row.get("added_at") or ""),
    }


def _item_to_media_track(row: dict[str, Any]) -> MediaTrack:
    return MediaTrack(
        video_id=str(row["video_id"]),
        title=str(row["title"]),
        author=str(row.get("channel_title") or row.get("author") or ""),
        length_seconds=max(0, int(row.get("duration_sec") or row.get("length_seconds") or 0)),
        thumbnail=str(row.get("thumb_url") or row.get("thumbnail") or ""),
        live_now=bool(row.get("live_now", False)),
    )


class PlaylistStore:
    """Tenant-isolated SQLite v10 playlist, item reorder, playback state, and play history store."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        shared_store: Any = None,
        ingest_worker: Any = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self._shared_store = shared_store
        self._ingest_worker = ingest_worker
        self._log_fn = log_fn
        self._has_v13_cols = False

    def _has_v13_playback_columns(self) -> bool:
        if self._has_v13_cols:
            return True
        cols = table_columns(self.db, "device_playback_state")
        if "media_state" in cols and "state_seq" in cols and "epoch_id" in cols:
            self._has_v13_cols = True
            return True
        return False

    def configure_shared_cache(self, *, store: Any = None, ingest_worker: Any = None) -> None:
        self._shared_store = store
        self._ingest_worker = ingest_worker

    def _is_cached_offline(self, video_id: str) -> bool:
        if self._shared_store is None:
            return False
        try:
            return bool(self._shared_store.is_ready(video_id))
        except Exception:
            return False

    def _enqueue_tracks(self, items: Sequence[tuple[str, str, str, int]], *, trigger: str = "playlist") -> None:
        if self._ingest_worker is None or not items:
            return
        for vid, title, ch, dur in items:
            try:
                self._ingest_worker.enqueue(vid, title=title or None, channel_title=ch or None, duration_sec=dur, trigger=trigger)
            except Exception:
                pass

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def _require_owned_playlist(self, user_id: str, playlist_id: str) -> dict[str, Any]:
        uid, pid = (user_id or "").strip(), (playlist_id or "").strip()
        if not pid:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "playlist_id must not be empty")
        row = self.db.fetchone(
            "SELECT * FROM media_playlists WHERE playlist_id = ? AND user_id = ?",
            (pid, uid),
        )
        if row is None:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "playlist not found")
        return row

    def create_playlist(
        self,
        user_id: str,
        *,
        name: str,
        alias: str = "",
        description: str = "",
        source_url: str = "",
        pinned: bool = False,
    ) -> dict[str, Any]:
        uid = _clean_text(user_id, "user_id", max_len=128, required=True)
        clean_name = _clean_text(name, "name", max_len=120, required=True)
        clean_alias = _clean_text(alias, "alias", max_len=80)
        clean_desc = _clean_text(description, "description", max_len=500)
        clean_src = _clean_text(source_url, "source_url", max_len=512)
        now_iso = utc_now_iso()
        pid = uuid.uuid4().hex
        with self.db.transaction():
            dup = self.db.fetchone(
                "SELECT playlist_id FROM media_playlists WHERE user_id = ? AND name = ?",
                (uid, clean_name),
            )
            if dup is not None:
                raise PortalConflictError("PORTAL_CONFLICT", f"playlist {clean_name!r} already exists")
            self.db.execute(
                """
                INSERT INTO media_playlists
                    (playlist_id, user_id, name, alias, description, source_url, pinned, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, uid, clean_name, clean_alias, clean_desc, clean_src, 1 if pinned else 0, now_iso, now_iso),
            )
        row = self.db.fetchone("SELECT *, 0 AS item_count FROM media_playlists WHERE playlist_id = ?", (pid,))
        assert row is not None
        self._emit({"kind": "portal.playlists.created", "user_id": uid, "playlist_id": pid})
        return _serialize_playlist(row)

    def list_playlists(self, user_id: str) -> list[dict[str, Any]]:
        uid = (user_id or "").strip()
        if not uid:
            return []
        rows = self.db.fetchall(
            """
            SELECT p.*, COUNT(i.item_id) AS item_count
            FROM media_playlists p
            LEFT JOIN media_playlist_items i ON i.playlist_id = p.playlist_id
            WHERE p.user_id = ?
            GROUP BY p.playlist_id
            ORDER BY p.pinned DESC, p.updated_at DESC, p.name ASC
            """,
            (uid,),
        )
        return [_serialize_playlist(r) for r in rows]

    def get_playlist(self, user_id: str, playlist_id: str) -> dict[str, Any]:
        row = self._require_owned_playlist(user_id, playlist_id)
        items = self.db.fetchall(
            "SELECT * FROM media_playlist_items WHERE playlist_id = ? ORDER BY position ASC, added_at ASC",
            (row["playlist_id"],),
        )
        out = _serialize_playlist(row)
        out["items"] = [{**_serialize_item(it), "cached_offline": self._is_cached_offline(str(it["video_id"]))} for it in items]
        out["item_count"] = len(out["items"])
        return out

    def find_playlist_by_name_or_alias(self, user_id: str, query: str) -> dict[str, Any] | None:
        uid = (user_id or "").strip()
        q = _clean_text(query, "query", max_len=120).casefold()
        if not uid or not q:
            return None
        rows = self.db.fetchall(
            "SELECT * FROM media_playlists WHERE user_id = ? ORDER BY pinned DESC, updated_at DESC",
            (uid,),
        )
        for r in rows:
            for cand in (r["playlist_id"], r.get("alias") or "", r["name"]):
                if str(cand).strip().casefold() == q:
                    return self.get_playlist(uid, str(r["playlist_id"]))
        for r in rows:
            for cand in (r.get("alias") or "", r["name"]):
                c = str(cand).strip().casefold()
                if len(c) >= 2 and (c in q or q in c):
                    return self.get_playlist(uid, str(r["playlist_id"]))
        return None

    def update_playlist(
        self,
        user_id: str,
        playlist_id: str,
        *,
        name: str | None = None,
        alias: str | None = None,
        description: str | None = None,
        source_url: str | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any]:
        uid = _clean_text(user_id, "user_id", max_len=128, required=True)
        now_iso = utc_now_iso()
        with self.db.transaction():
            cur = self._require_owned_playlist(uid, playlist_id)
            eff_name = _clean_text(name, "name", max_len=120, required=True) if name is not None else str(cur["name"])
            if name is not None and eff_name != cur["name"]:
                dup = self.db.fetchone(
                    "SELECT playlist_id FROM media_playlists WHERE user_id = ? AND name = ? AND playlist_id != ?",
                    (uid, eff_name, cur["playlist_id"]),
                )
                if dup is not None:
                    raise PortalConflictError("PORTAL_CONFLICT", f"playlist {eff_name!r} already exists")
            eff_alias = _clean_text(alias, "alias", max_len=80) if alias is not None else str(cur.get("alias") or "")
            eff_desc = _clean_text(description, "description", max_len=500) if description is not None else str(cur.get("description") or "")
            eff_src = _clean_text(source_url, "source_url", max_len=512) if source_url is not None else str(cur.get("source_url") or "")
            eff_pin = (1 if pinned else 0) if pinned is not None else int(cur.get("pinned") or 0)
            self.db.execute(
                """
                UPDATE media_playlists
                SET name = ?, alias = ?, description = ?, source_url = ?, pinned = ?, updated_at = ?
                WHERE playlist_id = ? AND user_id = ?
                """,
                (eff_name, eff_alias, eff_desc, eff_src, eff_pin, now_iso, cur["playlist_id"], uid),
            )
        return self.get_playlist(uid, playlist_id)

    def delete_playlist(self, user_id: str, playlist_id: str) -> bool:
        uid = (user_id or "").strip()
        with self.db.transaction():
            cur = self._require_owned_playlist(uid, playlist_id)
            deleted = self.db.execute(
                "DELETE FROM media_playlists WHERE playlist_id = ? AND user_id = ?",
                (cur["playlist_id"], uid),
            )
        if deleted > 0:
            self._emit({"kind": "portal.playlists.deleted", "user_id": uid, "playlist_id": cur["playlist_id"]})
        return deleted > 0

    def add_items(
        self,
        user_id: str,
        playlist_id: str,
        items: Sequence[MediaTrack | dict[str, Any]],
        *,
        deduplicate: bool = True,
    ) -> dict[str, Any]:
        uid = _clean_text(user_id, "user_id", max_len=128, required=True)
        now_iso = utc_now_iso()
        added_count = 0
        skipped_duplicates = 0
        to_enqueue: list[tuple[str, str, str, int]] = []
        with self.db.transaction():
            pl = self._require_owned_playlist(uid, playlist_id)
            pid = str(pl["playlist_id"])
            existing_rows = self.db.fetchall(
                "SELECT video_id, position FROM media_playlist_items WHERE playlist_id = ? ORDER BY position ASC",
                (pid,),
            )
            seen_vids = {str(r["video_id"]) for r in existing_rows}
            next_pos = (max((int(r["position"]) for r in existing_rows), default=-1) + 1)
            to_insert: list[tuple[Any, ...]] = []
            for raw in items:
                if isinstance(raw, MediaTrack):
                    vid = _clean_video_id(raw.video_id)
                    title = _clean_text(raw.title or vid, "title", max_len=240, required=True)
                    ch = _clean_text(raw.author, "channel_title", max_len=120)
                    dur = max(0, int(raw.length_seconds or 0))
                    thumb = _clean_text(raw.thumbnail or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "thumb_url", max_len=512)
                elif isinstance(raw, dict):
                    vid = _clean_video_id(raw.get("video_id"))
                    title = _clean_text(raw.get("title") or vid, "title", max_len=240, required=True)
                    ch = _clean_text(raw.get("channel_title") or raw.get("author") or "", "channel_title", max_len=120)
                    dur = max(0, int(raw.get("duration_sec") or raw.get("length_seconds") or 0))
                    thumb = _clean_text(raw.get("thumb_url") or raw.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "thumb_url", max_len=512)
                else:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "playlist item must be MediaTrack or object")
                if deduplicate and vid in seen_vids:
                    skipped_duplicates += 1
                    continue
                if len(existing_rows) + len(to_insert) >= MAX_PLAYLIST_ITEMS:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", f"playlist exceeds max {MAX_PLAYLIST_ITEMS} items")
                seen_vids.add(vid)
                to_insert.append((uuid.uuid4().hex, pid, next_pos, vid, title, ch, dur, thumb, now_iso))
                to_enqueue.append((vid, title, ch, dur))
                next_pos += 1
            if to_insert:
                self.db.executemany(
                    """
                    INSERT INTO media_playlist_items
                        (item_id, playlist_id, position, video_id, title, channel_title, duration_sec, thumb_url, added_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    to_insert,
                )
                self.db.execute("UPDATE media_playlists SET updated_at = ? WHERE playlist_id = ?", (now_iso, pid))
                added_count = len(to_insert)
        self._enqueue_tracks(to_enqueue, trigger="playlist")
        updated = self.get_playlist(uid, playlist_id)
        return {
            "playlist_id": updated["playlist_id"],
            "added_count": added_count,
            "skipped_duplicates": skipped_duplicates,
            "items": updated["items"],
        }

    def remove_item(self, user_id: str, playlist_id: str, item_id: str) -> list[dict[str, Any]]:
        uid, iid = _clean_text(user_id, "user_id", max_len=128, required=True), (item_id or "").strip()
        now_iso = utc_now_iso()
        with self.db.transaction():
            pl = self._require_owned_playlist(uid, playlist_id)
            pid = str(pl["playlist_id"])
            deleted = self.db.execute(
                "DELETE FROM media_playlist_items WHERE playlist_id = ? AND item_id = ?",
                (pid, iid),
            )
            if deleted != 1:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "playlist item not found")
            remaining = self.db.fetchall(
                "SELECT item_id FROM media_playlist_items WHERE playlist_id = ? ORDER BY position ASC",
                (pid,),
            )
            # Two-phase offset reindex avoids transient UNIQUE(playlist_id, position) collisions.
            for idx, r in enumerate(remaining):
                self.db.execute("UPDATE media_playlist_items SET position = ? WHERE item_id = ?", (-100000 - idx, r["item_id"]))
            for idx, r in enumerate(remaining):
                self.db.execute("UPDATE media_playlist_items SET position = ? WHERE item_id = ?", (idx, r["item_id"]))
            self.db.execute("UPDATE media_playlists SET updated_at = ? WHERE playlist_id = ?", (now_iso, pid))
        return self.get_playlist(uid, pid)["items"]

    def reorder_items(self, user_id: str, playlist_id: str, ordered_item_ids: Sequence[str]) -> list[dict[str, Any]]:
        uid = _clean_text(user_id, "user_id", max_len=128, required=True)
        clean_ids = [str(i or "").strip() for i in ordered_item_ids]
        now_iso = utc_now_iso()
        with self.db.transaction():
            pl = self._require_owned_playlist(uid, playlist_id)
            pid = str(pl["playlist_id"])
            existing = self.db.fetchall(
                "SELECT item_id FROM media_playlist_items WHERE playlist_id = ? ORDER BY position ASC",
                (pid,),
            )
            existing_ids = [str(r["item_id"]) for r in existing]
            if len(clean_ids) != len(existing_ids) or set(clean_ids) != set(existing_ids):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "ordered_item_ids must contain exact playlist item_ids")
            for idx, iid in enumerate(clean_ids):
                self.db.execute("UPDATE media_playlist_items SET position = ? WHERE item_id = ?", (-100000 - idx, iid))
            for idx, iid in enumerate(clean_ids):
                self.db.execute("UPDATE media_playlist_items SET position = ? WHERE item_id = ?", (idx, iid))
            self.db.execute("UPDATE media_playlists SET updated_at = ? WHERE playlist_id = ?", (now_iso, pid))
        return self.get_playlist(uid, pid)["items"]

    def get_tracks_for_voice(
        self, playlist_id_or_name: str = "", *, owner_user_id: str = "", device_id: str = ""
    ) -> Any:
        """Voice tool port helper: returns playlists list when target empty, or MediaTrack list for matched playlist."""
        uid = (owner_user_id or "").strip()
        if not uid and device_id:
            dev = self.db.fetchone("SELECT owner_user_id FROM devices WHERE devid = ?", (device_id.strip(),))
            uid = str((dev or {}).get("owner_user_id") or "").strip()
        if not uid:
            return []
        if not playlist_id_or_name:
            return self.list_playlists(uid)
        found = self.find_playlist_by_name_or_alias(uid, playlist_id_or_name)
        if found is None:
            return []
        return [_item_to_media_track(it) for it in found.get("items") or ()]

    def save_playback_state(
        self, devid: str, snapshot: dict[str, Any], *, user_id: str | None = None
    ) -> dict[str, Any] | None:
        """Persist device queue snapshot / playback state to SQLite `device_playback_state`."""
        dev = (devid or "").strip()
        if not dev:
            return None
        dev_row = self.db.fetchone("SELECT devid, owner_user_id FROM devices WHERE devid = ?", (dev,))
        if dev_row is None:
            return None
        eff_uid = (user_id or dev_row.get("owner_user_id") or "").strip() or None
        raw_pid = str(snapshot.get("playlist_id") or "").strip() or None
        if raw_pid is not None:
            if self.db.fetchone("SELECT playlist_id FROM media_playlists WHERE playlist_id = ?", (raw_pid,)) is None:
                raw_pid = None
        play_mode = _normalize_mode(snapshot.get("play_mode") or "sequential")
        raw_media_state = str(snapshot.get("media_state") or "").strip().lower()
        if raw_media_state in VALID_MEDIA_STATES:
            media_state = raw_media_state
            play_state = project_legacy_play_state(media_state)
        else:
            play_state = _normalize_state(snapshot.get("play_state") or "stopped")
            media_state = play_state
        cur_idx = max(0, int(snapshot.get("current_index") or 0))
        cur_track = snapshot.get("current_track") if isinstance(snapshot.get("current_track"), dict) else {}
        cur_vid = str(snapshot.get("current_video_id") or cur_track.get("video_id") or "").strip()
        cur_title = str(snapshot.get("current_title") or cur_track.get("title") or "").strip()
        shuffle_json = json.dumps(list(snapshot.get("shuffle_order") or []), ensure_ascii=False)
        implicit_tracks = list(snapshot.get("tracks") or []) if raw_pid is None else []
        implicit_json = json.dumps(implicit_tracks, ensure_ascii=False)
        now_iso = utc_now_iso()
        raw_intr = str(snapshot.get("interrupt_state") or "none").strip().lower()
        intr_state = raw_intr if raw_intr in VALID_INTERRUPT_STATES else "none"
        state_seq = max(0, int(snapshot.get("state_seq") or 0))
        epoch_id = max(0, int(snapshot.get("epoch_id") or 0))
        interrupted_by = str(snapshot["interrupted_by"]).strip() if snapshot.get("interrupted_by") else None
        resume_eligible = 1 if snapshot.get("resume_eligible") else 0
        last_intent_id = str(snapshot["last_intent_id"]).strip() if snapshot.get("last_intent_id") else None
        last_source = str(snapshot["last_source"]).strip() if snapshot.get("last_source") else None
        raw_rep_at = snapshot.get("last_speaker_report_at")
        last_speaker_report_at = float(raw_rep_at) if raw_rep_at is not None else None
        error_code = str(snapshot["error_code"]).strip() if snapshot.get("error_code") else None
        with self.db.transaction():
            if self._has_v13_playback_columns():
                self.db.execute(
                    """
                    INSERT INTO device_playback_state (
                        devid, user_id, playlist_id, current_index, play_mode, play_state,
                        shuffle_order_json, implicit_queue_json, current_video_id, current_title, updated_at,
                        media_state, state_seq, epoch_id, interrupt_state, interrupted_by,
                        resume_eligible, last_intent_id, last_source, last_speaker_report_at, error_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(devid) DO UPDATE SET
                        user_id = excluded.user_id,
                        playlist_id = excluded.playlist_id,
                        current_index = excluded.current_index,
                        play_mode = excluded.play_mode,
                        play_state = excluded.play_state,
                        shuffle_order_json = excluded.shuffle_order_json,
                        implicit_queue_json = excluded.implicit_queue_json,
                        current_video_id = excluded.current_video_id,
                        current_title = excluded.current_title,
                        updated_at = excluded.updated_at,
                        media_state = excluded.media_state,
                        state_seq = excluded.state_seq,
                        epoch_id = excluded.epoch_id,
                        interrupt_state = excluded.interrupt_state,
                        interrupted_by = excluded.interrupted_by,
                        resume_eligible = excluded.resume_eligible,
                        last_intent_id = excluded.last_intent_id,
                        last_source = excluded.last_source,
                        last_speaker_report_at = excluded.last_speaker_report_at,
                        error_code = excluded.error_code
                    """,
                    (
                        dev, eff_uid, raw_pid, cur_idx, play_mode, play_state,
                        shuffle_json, implicit_json, cur_vid, cur_title, now_iso,
                        media_state, state_seq, epoch_id, intr_state, interrupted_by,
                        resume_eligible, last_intent_id, last_source, last_speaker_report_at, error_code,
                    ),
                )
            else:
                self.db.execute(
                    """
                    INSERT INTO device_playback_state (
                        devid, user_id, playlist_id, current_index, play_mode, play_state,
                        shuffle_order_json, implicit_queue_json, current_video_id, current_title, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(devid) DO UPDATE SET
                        user_id = excluded.user_id,
                        playlist_id = excluded.playlist_id,
                        current_index = excluded.current_index,
                        play_mode = excluded.play_mode,
                        play_state = excluded.play_state,
                        shuffle_order_json = excluded.shuffle_order_json,
                        implicit_queue_json = excluded.implicit_queue_json,
                        current_video_id = excluded.current_video_id,
                        current_title = excluded.current_title,
                        updated_at = excluded.updated_at
                    """,
                    (dev, eff_uid, raw_pid, cur_idx, play_mode, play_state, shuffle_json, implicit_json, cur_vid, cur_title, now_iso),
                )
        return self.get_playback_state(dev)

    def get_playback_state(self, devid: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        dev = (devid or "").strip()
        if not dev:
            return None
        if user_id is not None:
            self.db.assert_device_owner(dev, user_id)
        row = self.db.fetchone("SELECT * FROM device_playback_state WHERE devid = ?", (dev,))
        if row is None:
            return None
        try:
            shuf = json.loads(row.get("shuffle_order_json") or "[]")
        except Exception:
            shuf = []
        try:
            imp = json.loads(row.get("implicit_queue_json") or "[]")
        except Exception:
            imp = []
        return {
            "devid": str(row["devid"]),
            "user_id": row.get("user_id"),
            "playlist_id": row.get("playlist_id") or "",
            "current_index": int(row.get("current_index") or 0),
            "play_mode": str(row.get("play_mode") or "sequential"),
            "play_state": str(row.get("play_state") or "stopped"),
            "shuffle_order": shuf if isinstance(shuf, list) else [],
            "implicit_queue": imp if isinstance(imp, list) else [],
            "current_video_id": str(row.get("current_video_id") or ""),
            "current_title": str(row.get("current_title") or ""),
            "updated_at": str(row.get("updated_at") or ""),
            "media_state": str(row.get("media_state") or row.get("play_state") or "idle"),
            "state_seq": int(row.get("state_seq") or 0),
            "epoch_id": int(row.get("epoch_id") or 0),
            "interrupt_state": str(row.get("interrupt_state") or "none"),
            "interrupted_by": row.get("interrupted_by"),
            "resume_eligible": bool(row.get("resume_eligible")),
            "last_intent_id": row.get("last_intent_id"),
            "last_source": row.get("last_source"),
            "last_speaker_report_at": row.get("last_speaker_report_at"),
            "error_code": row.get("error_code"),
        }

    def hydrate_device_queue(self, devid: str) -> dict[str, Any] | None:
        """Build cold-start hydration dict for `MediaQueueManager` / `nlu_transport`."""
        state = self.get_playback_state(devid)
        if state is None:
            return None
        tracks: list[dict[str, Any]] = []
        pl_id = state.get("playlist_id") or ""
        pl_title = ""
        if pl_id:
            pl_row = self.db.fetchone("SELECT name, alias FROM media_playlists WHERE playlist_id = ?", (pl_id,))
            if pl_row is not None:
                pl_title = str(pl_row.get("name") or pl_row.get("alias") or "")
                items = self.db.fetchall(
                    "SELECT * FROM media_playlist_items WHERE playlist_id = ? ORDER BY position ASC",
                    (pl_id,),
                )
                tracks = [_item_to_media_track(it).to_dict() for it in items]
        if not tracks and state.get("implicit_queue"):
            tracks = [MediaTrack.from_dict(t).to_dict() for t in state["implicit_queue"] if isinstance(t, dict) and t.get("video_id")]
        if not tracks:
            return None
        return {
            "devid": state["devid"],
            "playlist_id": pl_id,
            "playlist_title": pl_title,
            "play_mode": state["play_mode"],
            "play_state": state["play_state"],
            "current_index": state["current_index"],
            "shuffle_order": state["shuffle_order"],
            "tracks": tracks,
            "media_state": state.get("media_state", state["play_state"]),
            "state_seq": int(state.get("state_seq") or 0),
            "epoch_id": int(state.get("epoch_id") or 0),
            "interrupt_state": str(state.get("interrupt_state") or "none"),
            "interrupted_by": state.get("interrupted_by"),
            "resume_eligible": bool(state.get("resume_eligible")),
            "last_intent_id": state.get("last_intent_id"),
            "last_source": state.get("last_source"),
            "last_speaker_report_at": state.get("last_speaker_report_at"),
            "error_code": state.get("error_code"),
        }

    def hydrate_actor_state(self, devid: str) -> dict[str, Any] | None:
        """Build cold-start hydration dict for `DevicePlaybackActor`, including monotonic counters when queue is empty."""
        state = self.get_playback_state(devid)
        if state is None:
            return None
        full = self.hydrate_device_queue(devid)
        if full is not None:
            return full
        return {**state, "playlist_title": "", "tracks": []}

    def hydrate_media_queue(self, devid: str, queue_manager: Any) -> dict[str, Any] | None:
        """Hydrate `queue_manager` from SQLite playback state and return updated snapshot."""
        data = self.hydrate_device_queue(devid)
        if not data or not data.get("tracks"):
            return None
        tracks = [MediaTrack.from_dict(t) for t in data["tracks"]]
        queue_manager.set_queue(
            devid,
            tracks,
            playlist_id=data["playlist_id"],
            playlist_title=data["playlist_title"],
            play_mode=data["play_mode"],
            current_index=data["current_index"],
            play_state=data["play_state"],
            shuffle_order=data.get("shuffle_order") or None,
        )
        return queue_manager.snapshot(devid, hydrate=False)

    def sync_playback_status(self, devid: str, status_payload: dict[str, Any]) -> dict[str, Any] | None:
        """Update stored `device_playback_state.play_state` from MQTT/speaker reportStatus."""
        dev = (devid or "").strip()
        if not dev or not isinstance(status_payload, dict):
            return None
        raw_state = status_payload.get("play_state")
        if raw_state not in VALID_PLAY_STATES:
            return None
        row = self.db.fetchone("SELECT devid FROM device_playback_state WHERE devid = ?", (dev,))
        if row is None:
            return None
        self.db.execute(
            "UPDATE device_playback_state SET play_state = ?, updated_at = ? WHERE devid = ?",
            (raw_state, utc_now_iso(), dev),
        )
        return self.get_playback_state(dev)

    def record_history(
        self,
        user_id: str,
        *,
        video_id: str,
        title: str,
        devid: str = "",
        channel_title: str = "",
        duration_sec: int = 0,
        source: str = "speaker",
    ) -> dict[str, Any]:
        uid = _clean_text(user_id, "user_id", max_len=128, required=True)
        vid = _clean_video_id(video_id)
        clean_title = _clean_text(title or vid, "title", max_len=240, required=True)
        clean_dev = _clean_text(devid, "devid", max_len=64)
        clean_ch = _clean_text(channel_title, "channel_title", max_len=120)
        src = str(source or "speaker").strip().lower()
        if src not in VALID_HISTORY_SOURCES:
            raise PortalValidationError("PORTAL_INVALID_INPUT", f"invalid history source {source!r}")
        hid = uuid.uuid4().hex
        now_iso = utc_now_iso()
        dur = max(0, int(duration_sec or 0))
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO media_play_history
                    (history_id, user_id, devid, video_id, title, channel_title, duration_sec, source, played_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (hid, uid, clean_dev, vid, clean_title, clean_ch, dur, src, now_iso),
            )
        return {
            "history_id": hid, "user_id": uid, "devid": clean_dev, "video_id": vid,
            "title": clean_title, "channel_title": clean_ch, "duration_sec": dur,
            "source": src, "played_at": now_iso,
        }

    def list_history(self, user_id: str, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        uid = (user_id or "").strip()
        if not uid:
            return []
        cap = max(1, min(MAX_PLAY_HISTORY_LIMIT, int(limit or 50)))
        off = max(0, int(offset or 0))
        rows = self.db.fetchall(
            """
            SELECT history_id, user_id, devid, video_id, title, channel_title, duration_sec, source, played_at
            FROM media_play_history
            WHERE user_id = ?
            ORDER BY played_at DESC
            LIMIT ? OFFSET ?
            """,
            (uid, cap, off),
        )
        return [dict(r) for r in rows]


__all__ = ["MAX_PLAYLIST_ITEMS", "PlaylistStore", "VALID_HISTORY_SOURCES"]
