"""Per-user media preferences store (favorite channels, keyword topics, blocklist) scoped by user_id (A2)."""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable, Sequence
import uuid

from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalNotFoundError,
    PortalQuotaError,
    PortalValidationError,
    utc_now_iso,
)
from baoserver.providers.media.ytlite import MediaTrack

MAX_CHANNELS_PER_USER = 50
MAX_TOPICS_PER_USER = 50
MAX_BLOCKS_PER_USER = 100
CHANNEL_ID_RX = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")


def _clean_text(val: Any, *, field_name: str, min_len: int, max_len: int) -> str:
    txt = str(val if val is not None else "").strip()
    if _CONTROL_CHARS_RX.search(txt):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field_name} contains control characters")
    if len(txt) < min_len or len(txt) > max_len:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"{field_name} length must be between {min_len} and {max_len}",
        )
    return txt


def validate_uc_channel_id(raw_id: Any) -> str:
    cid = str(raw_id if raw_id is not None else "").strip()
    if not CHANNEL_ID_RX.fullmatch(cid):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "channel_id must match canonical YouTube UC[A-Za-z0-9_-]{22} format",
        )
    return cid


def validate_block_input(block_type: Any, pattern: Any, label: Any = "") -> tuple[str, str, str]:
    btype = str(block_type if block_type is not None else "").strip().lower()
    if btype not in ("channel", "keyword"):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "block_type must be 'channel' or 'keyword'")
    if btype == "channel":
        clean_pat = validate_uc_channel_id(pattern)
    else:
        clean_pat = _clean_text(pattern, field_name="pattern", min_len=1, max_len=120)
    clean_label = _clean_text(label, field_name="label", min_len=0, max_len=80)
    return btype, clean_pat, clean_label


def _validate_topic_fields(
    *,
    topic_name: Any,
    query_text: Any,
    skip_live: Any,
    min_duration_s: Any,
    max_duration_s: Any,
    pinned: Any,
) -> tuple[str, str, bool, int, int, bool]:
    clean_name = _clean_text(topic_name, field_name="topic_name", min_len=1, max_len=60)
    clean_query = _clean_text(query_text, field_name="query_text", min_len=1, max_len=120)
    if not isinstance(skip_live, bool):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "skip_live must be boolean")
    if not isinstance(pinned, bool):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "pinned must be boolean")
    if isinstance(min_duration_s, bool) or isinstance(max_duration_s, bool):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "duration bounds must be integers")
    try:
        min_d = int(min_duration_s)
        max_d = int(max_duration_s)
    except (TypeError, ValueError) as exc:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "duration bounds must be integers") from exc
    if not (0 <= min_d <= 86400) or not (0 <= max_d <= 86400):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "duration bounds must be within 0..86400")
    if max_d > 0 and min_d > max_d:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "min_duration_s cannot exceed max_duration_s")
    return clean_name, clean_query, skip_live, min_d, max_d, pinned


class MediaPrefsStore:
    """Thread-safe, user_id-isolated store for favorite YouTube channels, topics, and blocks."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        cache_ttl_s: float = 60.0,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.cache_ttl_s = max(1.0, float(cache_ttl_s))
        self._log_fn = log_fn
        self._cache_lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _emit(self, payload: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(payload)
            except Exception:
                pass

    def invalidate_user(self, user_id: str) -> None:
        with self._cache_lock:
            self._cache.pop((user_id or "").strip(), None)

    @staticmethod
    def _row_to_channel(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": r["id"],
            "channel_id": r["channel_id"],
            "channel_handle": r.get("channel_handle") or "",
            "title": r["title"],
            "alias": r.get("alias") or "",
            "pinned": bool(r.get("pinned", 0)),
            "created_at": r["created_at"],
        }

    @staticmethod
    def _row_to_topic(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": r["id"],
            "topic_name": r["topic_name"],
            "query_text": r["query_text"],
            "skip_live": bool(r.get("skip_live", 1)),
            "min_duration_s": int(r.get("min_duration_s") or 0),
            "max_duration_s": int(r.get("max_duration_s") or 0),
            "pinned": bool(r.get("pinned", 0)),
            "created_at": r["created_at"],
        }

    @staticmethod
    def _row_to_block(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": r["id"],
            "block_type": r["block_type"],
            "pattern": r["pattern"],
            "label": r.get("label") or "",
            "created_at": r["created_at"],
        }

    def list_preferences(self, user_id: str) -> dict[str, Any]:
        uid = (user_id or "").strip()
        if not uid:
            return {"user_id": "", "channels": [], "topics": [], "blocks": []}
        now = time.monotonic()
        with self._cache_lock:
            cached = self._cache.get(uid)
            if cached is not None and now < cached[0]:
                snap = cached[1]
                return {
                    "user_id": snap["user_id"],
                    "channels": [dict(x) for x in snap["channels"]],
                    "topics": [dict(x) for x in snap["topics"]],
                    "blocks": [dict(x) for x in snap["blocks"]],
                }

        ch_rows = self.db.fetchall(
            """
            SELECT id, channel_id, channel_handle, title, alias, pinned, created_at
            FROM user_media_channels
            WHERE user_id = ?
            ORDER BY pinned DESC, created_at DESC
            """,
            (uid,),
        )
        tp_rows = self.db.fetchall(
            """
            SELECT id, topic_name, query_text, skip_live, min_duration_s, max_duration_s, pinned, created_at
            FROM user_media_topics
            WHERE user_id = ?
            ORDER BY pinned DESC, created_at DESC
            """,
            (uid,),
        )
        bl_rows = self.db.fetchall(
            """
            SELECT id, block_type, pattern, label, created_at
            FROM user_media_blocks
            WHERE user_id = ?
            ORDER BY created_at DESC
            """,
            (uid,),
        )
        snap = {
            "user_id": uid,
            "channels": [self._row_to_channel(r) for r in ch_rows],
            "topics": [self._row_to_topic(r) for r in tp_rows],
            "blocks": [self._row_to_block(r) for r in bl_rows],
        }
        with self._cache_lock:
            self._cache[uid] = (time.monotonic() + self.cache_ttl_s, snap)
        return {
            "user_id": uid,
            "channels": [dict(x) for x in snap["channels"]],
            "topics": [dict(x) for x in snap["topics"]],
            "blocks": [dict(x) for x in snap["blocks"]],
        }

    def get_channel(self, user_id: str, row_id: str) -> dict[str, Any]:
        uid = (user_id or "").strip()
        rid = (row_id or "").strip()
        row = self.db.fetchone(
            """
            SELECT id, channel_id, channel_handle, title, alias, pinned, created_at
            FROM user_media_channels
            WHERE id = ? AND user_id = ?
            """,
            (rid, uid),
        )
        if row is None:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "channel preference not found")
        return self._row_to_channel(row)

    def add_channel(
        self,
        user_id: str,
        *,
        channel_id: str,
        title: str,
        channel_handle: str = "",
        alias: str = "",
        pinned: bool = False,
    ) -> dict[str, Any]:
        uid = (user_id or "").strip()
        cid = validate_uc_channel_id(channel_id)
        clean_title = _clean_text(title, field_name="title", min_len=1, max_len=120)
        clean_handle = _clean_text(channel_handle, field_name="channel_handle", min_len=0, max_len=80)
        clean_alias = _clean_text(alias, field_name="alias", min_len=0, max_len=40)
        row_id = str(uuid.uuid4())
        now_s = utc_now_iso()

        with self.db.transaction():
            cnt = int(
                self.db.scalar("SELECT COUNT(*) FROM user_media_channels WHERE user_id = ?", (uid,), default=0) or 0
            )
            if cnt >= MAX_CHANNELS_PER_USER:
                raise PortalQuotaError(
                    "PORTAL_QUOTA_LIMIT",
                    f"maximum {MAX_CHANNELS_PER_USER} favorite channels reached",
                    http_status=400,
                )
            dup = self.db.fetchone(
                "SELECT id FROM user_media_channels WHERE user_id = ? AND channel_id = ?",
                (uid, cid),
            )
            if dup is not None:
                raise PortalConflictError("PORTAL_CONFLICT", f"channel {cid} is already in favorites")
            self.db.execute(
                """
                INSERT INTO user_media_channels (id, user_id, channel_id, channel_handle, title, alias, pinned, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row_id, uid, cid, clean_handle, clean_title, clean_alias, 1 if pinned else 0, now_s),
            )
        self.invalidate_user(uid)
        item = {
            "id": row_id,
            "channel_id": cid,
            "channel_handle": clean_handle,
            "title": clean_title,
            "alias": clean_alias,
            "pinned": bool(pinned),
            "created_at": now_s,
        }
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "channel", "action": "add", "row_id": row_id})
        return item

    def set_channel_pinned(self, user_id: str, row_id: str, *, pinned: bool) -> dict[str, Any]:
        uid = (user_id or "").strip()
        rid = (row_id or "").strip()
        if not isinstance(pinned, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "pinned must be boolean")
        with self.db.transaction():
            updated = self.db.execute(
                "UPDATE user_media_channels SET pinned = ? WHERE id = ? AND user_id = ?",
                (1 if pinned else 0, rid, uid),
            )
            if updated != 1:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "channel preference not found")
            row = self.db.fetchone(
                "SELECT id, channel_id, channel_handle, title, alias, pinned, created_at FROM user_media_channels WHERE id = ? AND user_id = ?",
                (rid, uid),
            )
        self.invalidate_user(uid)
        assert row is not None
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "channel", "action": "pin", "row_id": rid})
        return self._row_to_channel(row)

    def delete_channel(self, user_id: str, row_id: str) -> None:
        uid = (user_id or "").strip()
        rid = (row_id or "").strip()
        with self.db.transaction():
            deleted = self.db.execute(
                "DELETE FROM user_media_channels WHERE id = ? AND user_id = ?",
                (rid, uid),
            )
            if deleted != 1:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "channel preference not found")
        self.invalidate_user(uid)
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "channel", "action": "delete", "row_id": rid})

    def add_topic(
        self,
        user_id: str,
        *,
        topic_name: str,
        query_text: str,
        skip_live: bool = True,
        min_duration_s: int = 0,
        max_duration_s: int = 0,
        pinned: bool = False,
    ) -> dict[str, Any]:
        uid = (user_id or "").strip()
        clean_name, clean_query, clean_skip, min_d, max_d, clean_pin = _validate_topic_fields(
            topic_name=topic_name,
            query_text=query_text,
            skip_live=skip_live,
            min_duration_s=min_duration_s,
            max_duration_s=max_duration_s,
            pinned=pinned,
        )

        row_id = str(uuid.uuid4())
        now_s = utc_now_iso()
        with self.db.transaction():
            cnt = int(
                self.db.scalar("SELECT COUNT(*) FROM user_media_topics WHERE user_id = ?", (uid,), default=0) or 0
            )
            if cnt >= MAX_TOPICS_PER_USER:
                raise PortalQuotaError(
                    "PORTAL_QUOTA_LIMIT",
                    f"maximum {MAX_TOPICS_PER_USER} favorite topics reached",
                    http_status=400,
                )
            dup = self.db.fetchone(
                "SELECT id FROM user_media_topics WHERE user_id = ? AND topic_name = ?",
                (uid, clean_name),
            )
            if dup is not None:
                raise PortalConflictError("PORTAL_CONFLICT", f"topic '{clean_name}' already exists")
            self.db.execute(
                """
                INSERT INTO user_media_topics (
                    id, user_id, topic_name, query_text, skip_live, min_duration_s, max_duration_s, pinned, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row_id, uid, clean_name, clean_query, 1 if clean_skip else 0, min_d, max_d, 1 if clean_pin else 0, now_s),
            )
        self.invalidate_user(uid)
        item = {
            "id": row_id,
            "topic_name": clean_name,
            "query_text": clean_query,
            "skip_live": clean_skip,
            "min_duration_s": min_d,
            "max_duration_s": max_d,
            "pinned": clean_pin,
            "created_at": now_s,
        }
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "topic", "action": "add", "row_id": row_id})
        return item

    def update_topic(
        self,
        user_id: str,
        row_id: str,
        *,
        topic_name: Any = None,
        query_text: Any = None,
        skip_live: Any = None,
        min_duration_s: Any = None,
        max_duration_s: Any = None,
        pinned: Any = None,
    ) -> dict[str, Any]:
        uid = (user_id or "").strip()
        rid = (row_id or "").strip()
        if (
            topic_name is None
            and query_text is None
            and skip_live is None
            and min_duration_s is None
            and max_duration_s is None
            and pinned is None
        ):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "at least one topic field must be provided")

        with self.db.transaction():
            existing = self.db.fetchone(
                """
                SELECT id, topic_name, query_text, skip_live, min_duration_s, max_duration_s, pinned, created_at
                FROM user_media_topics
                WHERE id = ? AND user_id = ?
                """,
                (rid, uid),
            )
            if existing is None:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "topic preference not found")
            cur = self._row_to_topic(existing)
            clean_name, clean_query, next_skip, next_min, next_max, next_pin = _validate_topic_fields(
                topic_name=cur["topic_name"] if topic_name is None else topic_name,
                query_text=cur["query_text"] if query_text is None else query_text,
                skip_live=cur["skip_live"] if skip_live is None else skip_live,
                min_duration_s=cur["min_duration_s"] if min_duration_s is None else min_duration_s,
                max_duration_s=cur["max_duration_s"] if max_duration_s is None else max_duration_s,
                pinned=cur["pinned"] if pinned is None else pinned,
            )
            dup = self.db.fetchone(
                "SELECT id FROM user_media_topics WHERE user_id = ? AND topic_name = ? AND id != ?",
                (uid, clean_name, rid),
            )
            if dup is not None:
                raise PortalConflictError("PORTAL_CONFLICT", f"topic '{clean_name}' already exists")
            self.db.execute(
                """
                UPDATE user_media_topics
                SET topic_name = ?, query_text = ?, skip_live = ?, min_duration_s = ?, max_duration_s = ?, pinned = ?
                WHERE id = ? AND user_id = ?
                """,
                (clean_name, clean_query, 1 if next_skip else 0, next_min, next_max, 1 if next_pin else 0, rid, uid),
            )
            row_after = self.db.fetchone(
                """
                SELECT id, topic_name, query_text, skip_live, min_duration_s, max_duration_s, pinned, created_at
                FROM user_media_topics
                WHERE id = ? AND user_id = ?
                """,
                (rid, uid),
            )
        self.invalidate_user(uid)
        item = self._row_to_topic(row_after) if row_after is not None else {
            "id": rid,
            "topic_name": clean_name,
            "query_text": clean_query,
            "skip_live": next_skip,
            "min_duration_s": next_min,
            "max_duration_s": next_max,
            "pinned": next_pin,
            "created_at": cur["created_at"],
        }
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "topic", "action": "update", "row_id": rid})
        return item

    def delete_topic(self, user_id: str, row_id: str) -> None:
        uid = (user_id or "").strip()
        rid = (row_id or "").strip()
        with self.db.transaction():
            deleted = self.db.execute(
                "DELETE FROM user_media_topics WHERE id = ? AND user_id = ?",
                (rid, uid),
            )
            if deleted != 1:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "topic preference not found")
        self.invalidate_user(uid)
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "topic", "action": "delete", "row_id": rid})

    def add_block(
        self,
        user_id: str,
        *,
        block_type: str,
        pattern: str,
        label: str = "",
    ) -> dict[str, Any]:
        uid = (user_id or "").strip()
        btype, clean_pat, clean_label = validate_block_input(block_type, pattern, label)
        row_id = str(uuid.uuid4())
        now_s = utc_now_iso()
        with self.db.transaction():
            cnt = int(
                self.db.scalar("SELECT COUNT(*) FROM user_media_blocks WHERE user_id = ?", (uid,), default=0) or 0
            )
            if cnt >= MAX_BLOCKS_PER_USER:
                raise PortalQuotaError(
                    "PORTAL_QUOTA_LIMIT",
                    f"maximum {MAX_BLOCKS_PER_USER} block rules reached",
                    http_status=400,
                )
            dup = self.db.fetchone(
                "SELECT id FROM user_media_blocks WHERE user_id = ? AND block_type = ? AND pattern = ?",
                (uid, btype, clean_pat),
            )
            if dup is not None:
                raise PortalConflictError("PORTAL_CONFLICT", "block rule already exists")
            self.db.execute(
                """
                INSERT INTO user_media_blocks (id, user_id, block_type, pattern, label, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (row_id, uid, btype, clean_pat, clean_label, now_s),
            )
        self.invalidate_user(uid)
        item = {
            "id": row_id,
            "block_type": btype,
            "pattern": clean_pat,
            "label": clean_label,
            "created_at": now_s,
        }
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "block", "action": "add", "row_id": row_id})
        return item

    def delete_block(self, user_id: str, row_id: str) -> None:
        uid = (user_id or "").strip()
        rid = (row_id or "").strip()
        with self.db.transaction():
            deleted = self.db.execute(
                "DELETE FROM user_media_blocks WHERE id = ? AND user_id = ?",
                (rid, uid),
            )
            if deleted != 1:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "block rule not found")
        self.invalidate_user(uid)
        self._emit({"kind": "portal.media_prefs.updated", "user_id": uid, "preference_kind": "block", "action": "delete", "row_id": rid})

    @staticmethod
    def filter_tracks(tracks: Sequence[MediaTrack], blocks: Sequence[dict[str, Any]]) -> tuple[list[MediaTrack], int]:
        """Exclude any track matching a blocked channel_id or case-insensitive title/author keyword."""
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
