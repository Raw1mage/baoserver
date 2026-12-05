"""Per-box SQLite alarms and countdown timers repository (Layer 4 / v7)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable
import urllib.parse
import uuid

from baoserver.portal.db import (
    PortalDatabase,
    PortalNotFoundError,
    PortalValidationError,
    utc_now,
    utc_now_iso,
)

_HHMM_RX = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_REPEAT_RX = re.compile(r"^(?:|daily|weekdays|weekends|[1-7](?:,[1-7]){0,6})$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")
_YT_VIDEO_ID_RX = re.compile(r"^[A-Za-z0-9_-]{11}$")
_SAFE_ALARM_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_YT_WATCH_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"})
VALID_RINGTONE_TYPES = frozenset({"default", "youtube", "tts"})
VALID_ALARM_MODES = frozenset({"announce", "nag"})


def clean_tts_alarm_text(raw_input: Any) -> str:
    """Validate 1..200 char scheduled TTS broadcast text and strip control characters."""
    txt = _CONTROL_CHARS_RX.sub(" ", str(raw_input if raw_input is not None else "")).strip()
    if not txt or len(txt) > 200:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "合成語音提醒內容需介於 1 到 200 字之間")
    return txt


def parse_youtube_alarm_video_id(raw_input: Any) -> str:
    """Validate and extract canonical 11-char YouTube video_id from URL or bare ID."""
    raw = str(raw_input if raw_input is not None else "").strip()
    if not raw or _CONTROL_CHARS_RX.search(raw):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "請輸入有效的 YouTube 影片網址或 11 碼影片 ID")
    if _YT_VIDEO_ID_RX.fullmatch(raw):
        return raw
    if not (raw.startswith("http://") or raw.startswith("https://")):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "請輸入有效的 YouTube 影片網址或 11 碼影片 ID")
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p]
    vid = ""
    if host == "youtu.be":
        vid = parts[0] if parts else ""
    elif host in _YT_WATCH_HOSTS:
        if parsed.path in ("/watch", "/watch/"):
            q = urllib.parse.parse_qs(parsed.query)
            vid = str((q.get("v") or [""])[0] or "").strip()
        elif len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
            vid = parts[1].strip()
    if not _YT_VIDEO_ID_RX.fullmatch(vid):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "無法辨識該 YouTube 影片網址（需為 watch / shorts / live / youtu.be）")
    return vid


def _clean_ringtone_type(raw: Any) -> str:
    val = str(raw if raw is not None else "default").strip().lower() or "default"
    if val not in VALID_RINGTONE_TYPES:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "ringtone_type must be 'default', 'youtube', or 'tts'")
    return val


def _clean_ringtone_title(raw: Any) -> str:
    return _CONTROL_CHARS_RX.sub(" ", str(raw or "")).strip()[:120]


def _clean_time_hhmm(raw: str) -> str:
    val = str(raw or "").strip()
    if not _HHMM_RX.match(val):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "time_hhmm must be HH:MM (00:00..23:59)")
    return val


def _clean_repeat_mask(raw: str) -> str:
    val = str(raw or "").strip().lower()
    if not _REPEAT_RX.match(val):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "repeat_mask must be '', 'daily', 'weekdays', 'weekends', or comma-separated 1..7",
        )
    return val


def _clean_label(raw: Any) -> str:
    return _CONTROL_CHARS_RX.sub("", str(raw or "")).strip()[:64]


def _clean_alarm_mode(raw: Any, *, default: str = "announce") -> str:
    if raw is None or str(raw).strip() == "":
        return default
    val = str(raw).strip().lower()
    if val not in VALID_ALARM_MODES:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "alarm_mode must be 'announce' or 'nag'")
    return val


def _clean_nag_int(raw: Any, *, field: str, lo: int, hi: int, default: int) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field} must be an integer")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field} must be an integer") from exc
    if not (lo <= val <= hi):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{field} must be between {lo} and {hi}")
    return val


def _clean_override_dnd(raw: Any, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    raise PortalValidationError("PORTAL_INVALID_INPUT", "override_dnd must be a boolean")


def _serialize_alarm(row: dict[str, Any]) -> dict[str, Any]:
    rtype = str(row.get("ringtone_type") or "default").strip().lower()
    if rtype not in VALID_RINGTONE_TYPES:
        rtype = "default"
    rsrc = str(row.get("ringtone_source") or "").strip()
    rtitle = str(row.get("ringtone_title") or "").strip()
    vid = ""
    if rtype == "youtube" and rsrc:
        try:
            vid = parse_youtube_alarm_video_id(rsrc)
        except PortalValidationError:
            vid = ""
    return {
        "alarm_id": row["alarm_id"],
        "user_id": row["user_id"],
        "devid": row["devid"],
        "time_hhmm": row["time_hhmm"],
        "repeat_mask": row.get("repeat_mask") or "",
        "label": row.get("label") or "",
        "enabled": bool(int(row.get("enabled", 1))),
        "ringtone_type": rtype,
        "ringtone_source": rsrc if rtype in ("youtube", "tts") else "",
        "ringtone_title": rtitle if rtype in ("youtube", "tts") else "",
        "ringtone_video_id": vid,
        "alarm_mode": "nag" if str(row.get("alarm_mode") or "announce").strip().lower() == "nag" else "announce",
        "nag_interval_s": int(row["nag_interval_s"]) if row.get("nag_interval_s") is not None else 60,
        "nag_max_attempts": int(row["nag_max_attempts"]) if row.get("nag_max_attempts") is not None else 10,
        "override_dnd": bool(int(row.get("override_dnd", 0) or 0)),
        "synced_at": row.get("synced_at"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _serialize_timer(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "timer_id": row["timer_id"],
        "user_id": row["user_id"],
        "devid": row["devid"],
        "duration_sec": int(row["duration_sec"]),
        "fire_at": row["fire_at"],
        "label": row.get("label") or "",
        "status": row["status"],
        "created_at": row["created_at"],
    }


class BoxControlsStore:
    """Tenant-isolated CRUD store for per-device box_alarms and box_timers."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        now_fn: Callable[[], datetime] | None = None,
        resolve_video_title_fn: Callable[[str], str] | None = None,
        shared_store: Any = None,
        ingest_worker: Any = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self._now_fn = now_fn or utc_now
        self._resolve_video_title_fn = resolve_video_title_fn
        self._shared_store, self._ingest_worker, self._tts_cache = shared_store, ingest_worker, None
        self._log_fn = log_fn

    def configure_shared_cache(self, *, store: Any = None, ingest_worker: Any = None, tts_cache: Any = None) -> None:
        self._shared_store, self._ingest_worker, self._tts_cache = store, ingest_worker, tts_cache

    def _enrich_alarm(self, alarm: dict[str, Any]) -> dict[str, Any]:
        rtype = alarm.get("ringtone_type")
        vid = str(alarm.get("ringtone_video_id") or "").strip()
        cached = False
        if rtype == "youtube" and vid and self._shared_store is not None:
            try:
                cached = bool(self._shared_store.is_ready(vid))
            except Exception:
                cached = False
        elif rtype == "tts" and self._tts_cache is not None:
            try:
                cached = bool(self._tts_cache.is_cached(alarm))
            except Exception:
                cached = False
        alarm["cached_offline"] = cached
        return alarm

    def _enqueue_alarm_ingest(self, alarm: dict[str, Any]) -> None:
        rtype = alarm.get("ringtone_type")
        aid = str(alarm.get("alarm_id") or "").strip()
        vid = str(alarm.get("ringtone_video_id") or "").strip()
        if rtype == "youtube" and vid and self._ingest_worker is not None:
            try:
                self._ingest_worker.enqueue(vid, title=alarm.get("ringtone_title") or None, trigger="alarm")
            except Exception:
                pass
        elif rtype == "tts" and self._tts_cache is not None:
            try:
                self._tts_cache.prerender_async(alarm)
            except Exception:
                pass
        elif rtype != "tts" and aid and self._tts_cache is not None:
            try:
                self._tts_cache.cleanup_alarm(aid)
            except Exception:
                pass

    def _now(self) -> datetime:
        dt = self._now_fn()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def list_alarms(self, *, user_id: str, devid: str) -> list[dict[str, Any]]:
        self.db.assert_device_owner(devid, user_id)
        rows = self.db.fetchall("SELECT * FROM box_alarms WHERE user_id = ? AND devid = ? ORDER BY time_hhmm ASC, created_at ASC", (user_id, devid))
        return [self._enrich_alarm(_serialize_alarm(r)) for r in rows]

    def get_alarm(self, *, user_id: str, devid: str, alarm_id: str) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        row = self.db.fetchone("SELECT * FROM box_alarms WHERE alarm_id = ? AND user_id = ? AND devid = ?", ((alarm_id or "").strip(), user_id, devid))
        if row is None:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "alarm not found")
        return self._enrich_alarm(_serialize_alarm(row))

    def get_alarm_by_id_for_audio(self, alarm_id: str) -> dict[str, Any] | None:
        """Look up alarm by alarm_id for LAN audio playback (verified ringtone endpoint)."""
        clean_aid = (alarm_id or "").strip()
        if not clean_aid or not _SAFE_ALARM_ID_RX.fullmatch(clean_aid):
            return None
        row = self.db.fetchone("SELECT * FROM box_alarms WHERE alarm_id = ?", (clean_aid,))
        return _serialize_alarm(row) if row is not None else None

    def list_all_enabled_nag_alarms(self) -> list[dict[str, Any]]:
        """List all enabled nag-mode alarms across devices for server-side scheduling."""
        rows = self.db.fetchall("SELECT * FROM box_alarms WHERE enabled = 1 AND alarm_mode = 'nag' ORDER BY time_hhmm ASC, created_at ASC")
        return [_serialize_alarm(r) for r in rows]

    def list_alarms_for_device(self, devid: str) -> list[dict[str, Any]]:
        """List enabled alarms for the device's current active owner (for BizSpeaker/alarm_list)."""
        dev = self.db.fetchone("SELECT owner_user_id FROM devices WHERE devid = ?", (devid,))
        owner_uid = str((dev or {}).get("owner_user_id") or "").strip()
        if not owner_uid:
            return []
        rows = self.db.fetchall("SELECT * FROM box_alarms WHERE user_id = ? AND devid = ? AND enabled = 1 ORDER BY time_hhmm ASC, created_at ASC", (owner_uid, devid))
        return [_serialize_alarm(r) for r in rows]

    def _prepare_ringtone(self, *, ringtone_type: str, ringtone_source: str, ringtone_title: str) -> tuple[str, str, str]:
        rtype = _clean_ringtone_type(ringtone_type)
        if rtype == "default":
            return "default", "", ""
        if rtype == "tts":
            txt = clean_tts_alarm_text(ringtone_source)
            return "tts", txt, _clean_ringtone_title(ringtone_title) or _clean_ringtone_title(txt)[:36]
        vid = parse_youtube_alarm_video_id(ringtone_source)
        title = _clean_ringtone_title(ringtone_title)
        if not title and self._resolve_video_title_fn is not None:
            try:
                title = _clean_ringtone_title(self._resolve_video_title_fn(vid))
            except Exception:
                title = ""
        return "youtube", f"https://www.youtube.com/watch?v={vid}", title

    def create_alarm(
        self,
        *,
        user_id: str,
        devid: str,
        time_hhmm: str,
        repeat_mask: str = "",
        label: str = "",
        enabled: bool = True,
        ringtone_type: str = "default",
        ringtone_source: str = "",
        ringtone_title: str = "",
        alarm_mode: str = "announce",
        nag_interval_s: int | None = None,
        nag_max_attempts: int | None = None,
        override_dnd: bool = False,
    ) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        hhmm = _clean_time_hhmm(time_hhmm)
        rep = _clean_repeat_mask(repeat_mask)
        lbl = _clean_label(label)
        if not isinstance(enabled, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "enabled must be a boolean")
        mode = _clean_alarm_mode(alarm_mode)
        n_int = _clean_nag_int(nag_interval_s, field="nag_interval_s", lo=15, hi=300, default=60)
        n_max = _clean_nag_int(nag_max_attempts, field="nag_max_attempts", lo=1, hi=30, default=10)
        ov_dnd = _clean_override_dnd(override_dnd, default=False)
        rtype, rsrc, rtitle = self._prepare_ringtone(
            ringtone_type=ringtone_type,
            ringtone_source=ringtone_source,
            ringtone_title=ringtone_title,
        )
        alarm_id = str(uuid.uuid4())
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO box_alarms (
                    alarm_id, user_id, devid, time_hhmm, repeat_mask, label,
                    enabled, ringtone_type, ringtone_source, ringtone_title,
                    alarm_mode, nag_interval_s, nag_max_attempts, override_dnd,
                    synced_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    alarm_id, user_id, devid, hhmm, rep, lbl, 1 if enabled else 0, rtype, rsrc, rtitle,
                    mode, n_int, n_max, 1 if ov_dnd else 0, now_s, now_s,
                ),
            )
            row = self.db.fetchone("SELECT * FROM box_alarms WHERE alarm_id = ?", (alarm_id,))
        assert row is not None
        self._emit({"kind": "portal.box.alarm_created", "user_id": user_id, "devid": devid, "alarm_id": alarm_id, "ringtone_type": rtype, "alarm_mode": mode})
        out = self._enrich_alarm(_serialize_alarm(row))
        self._enqueue_alarm_ingest(out)
        return out

    def update_alarm(
        self,
        *,
        user_id: str,
        devid: str,
        alarm_id: str,
        time_hhmm: str | None = None,
        repeat_mask: str | None = None,
        label: str | None = None,
        enabled: bool | None = None,
        ringtone_type: str | None = None,
        ringtone_source: str | None = None,
        ringtone_title: str | None = None,
        alarm_mode: str | None = None,
        nag_interval_s: int | None = None,
        nag_max_attempts: int | None = None,
        override_dnd: bool | None = None,
    ) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        clean_aid = (alarm_id or "").strip()
        with self.db.transaction():
            row = self.db.fetchone(
                "SELECT * FROM box_alarms WHERE alarm_id = ? AND user_id = ? AND devid = ?",
                (clean_aid, user_id, devid),
            )
            if row is None:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "alarm not found")
            new_time = row["time_hhmm"] if time_hhmm is None else _clean_time_hhmm(time_hhmm)
            new_rep = row["repeat_mask"] if repeat_mask is None else _clean_repeat_mask(repeat_mask)
            new_lbl = row["label"] if label is None else _clean_label(label)
            if enabled is not None and not isinstance(enabled, bool):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "enabled must be a boolean")
            new_en = int(row["enabled"]) if enabled is None else (1 if enabled else 0)
            new_mode = str(row.get("alarm_mode") or "announce") if alarm_mode is None else _clean_alarm_mode(alarm_mode)
            cur_int = int(row["nag_interval_s"]) if row.get("nag_interval_s") is not None else 60
            cur_max = int(row["nag_max_attempts"]) if row.get("nag_max_attempts") is not None else 10
            new_int = cur_int if nag_interval_s is None else _clean_nag_int(nag_interval_s, field="nag_interval_s", lo=15, hi=300, default=cur_int)
            new_max = cur_max if nag_max_attempts is None else _clean_nag_int(nag_max_attempts, field="nag_max_attempts", lo=1, hi=30, default=cur_max)
            cur_ov = bool(int(row.get("override_dnd", 0) or 0))
            new_ov = 1 if (cur_ov if override_dnd is None else _clean_override_dnd(override_dnd, default=cur_ov)) else 0
            eff_rtype = (row.get("ringtone_type") or "default") if ringtone_type is None else _clean_ringtone_type(ringtone_type)
            eff_rsrc_in = (row.get("ringtone_source") or "") if ringtone_source is None else ringtone_source
            if ringtone_title is not None:
                eff_rtitle_in = ringtone_title
            elif ringtone_source is not None and str(ringtone_source).strip() != str(row.get("ringtone_source") or "").strip():
                eff_rtitle_in = ""
            else:
                eff_rtitle_in = str(row.get("ringtone_title") or "")
            new_rtype, new_rsrc, new_rtitle = self._prepare_ringtone(
                ringtone_type=eff_rtype,
                ringtone_source=eff_rsrc_in,
                ringtone_title=eff_rtitle_in,
            )
            now_s = utc_now_iso(self._now())
            self.db.execute(
                """
                UPDATE box_alarms
                SET time_hhmm = ?, repeat_mask = ?, label = ?, enabled = ?,
                    ringtone_type = ?, ringtone_source = ?, ringtone_title = ?,
                    alarm_mode = ?, nag_interval_s = ?, nag_max_attempts = ?, override_dnd = ?,
                    updated_at = ?
                WHERE alarm_id = ? AND user_id = ? AND devid = ?
                """,
                (
                    new_time, new_rep, new_lbl, new_en, new_rtype, new_rsrc, new_rtitle,
                    new_mode, new_int, new_max, new_ov, now_s, clean_aid, user_id, devid,
                ),
            )
            if new_en == 0 or new_mode != "nag":
                self.db.execute(
                    "UPDATE alarm_nag_state SET status = 'acked', ack_reason = 'alarm_updated', acked_at = ?, next_nag_at = NULL, updated_at = ? WHERE alarm_id = ? AND status = 'nagging'",
                    (now_s, now_s, clean_aid),
                )
            elif new_time != row["time_hhmm"]:
                self.db.execute(
                    "UPDATE alarm_nag_state SET last_fired_minute = '', updated_at = ? WHERE alarm_id = ?",
                    (now_s, clean_aid),
                )
            updated = self.db.fetchone("SELECT * FROM box_alarms WHERE alarm_id = ?", (clean_aid,))
        assert updated is not None
        out = self._enrich_alarm(_serialize_alarm(updated))
        self._enqueue_alarm_ingest(out)
        return out

    def mark_alarm_synced(self, *, user_id: str, devid: str, alarm_id: str) -> None:
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self.db.execute(
                "UPDATE box_alarms SET synced_at = ? WHERE alarm_id = ? AND user_id = ? AND devid = ?",
                (now_s, (alarm_id or "").strip(), user_id, devid),
            )

    def delete_alarm(self, *, user_id: str, devid: str, alarm_id: str) -> bool:
        self.db.assert_device_owner(devid, user_id)
        clean_aid = (alarm_id or "").strip()
        with self.db.transaction():
            cnt = self.db.execute("DELETE FROM box_alarms WHERE alarm_id = ? AND user_id = ? AND devid = ?", (clean_aid, user_id, devid))
        if cnt <= 0:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "alarm not found")
        if self._tts_cache is not None:
            try:
                self._tts_cache.cleanup_alarm(clean_aid)
            except Exception:
                pass
        self._emit({"kind": "portal.box.alarm_deleted", "user_id": user_id, "devid": devid, "alarm_id": clean_aid})
        return True

    def set_alarm_ringtone_from_track(
        self, user_id: str, devid: str, alarm_id_or_payload: str | dict[str, Any] = "", *,
        alarm_id: str = "", video_id: str = "", title: str = "", time_hhmm: str = "",
        repeat_mask: str = "", label: str = "", enabled: bool = True,
    ) -> dict[str, Any]:
        """Bind a YouTube playlist track as ringtone on an existing or newly created box alarm."""
        payload = dict(alarm_id_or_payload) if isinstance(alarm_id_or_payload, dict) else {}
        eff_aid = str(alarm_id or payload.get("alarm_id") or (alarm_id_or_payload if isinstance(alarm_id_or_payload, str) else "")).strip()
        eff_src = str(video_id or payload.get("video_id") or payload.get("ringtone_source") or "").strip()
        eff_title = str(title or payload.get("title") or payload.get("ringtone_title") or "").strip()
        eff_hhmm = str(time_hhmm or payload.get("time_hhmm") or "").strip()
        eff_rep = str(repeat_mask or payload.get("repeat_mask") or "")
        eff_lbl = str(label or payload.get("label") or "")
        eff_en = bool(payload["enabled"]) if "enabled" in payload else enabled
        clean_vid = parse_youtube_alarm_video_id(eff_src)
        if eff_aid:
            return self.update_alarm(user_id=user_id, devid=devid, alarm_id=eff_aid, ringtone_type="youtube", ringtone_source=clean_vid, ringtone_title=eff_title)
        return self.create_alarm(user_id=user_id, devid=devid, time_hhmm=eff_hhmm, repeat_mask=eff_rep, label=eff_lbl, enabled=eff_en, ringtone_type="youtube", ringtone_source=clean_vid, ringtone_title=eff_title)

    def list_timers(self, *, user_id: str, devid: str) -> list[dict[str, Any]]:
        self.db.assert_device_owner(devid, user_id)
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self.db.execute(
                """
                UPDATE box_timers
                SET status = 'fired'
                WHERE user_id = ? AND devid = ? AND status = 'armed' AND fire_at <= ?
                """,
                (user_id, devid, now_s),
            )
            rows = self.db.fetchall(
                """
                SELECT * FROM box_timers
                WHERE user_id = ? AND devid = ?
                ORDER BY created_at DESC
                """,
                (user_id, devid),
            )
        return [_serialize_timer(r) for r in rows]

    def create_timer(
        self,
        *,
        user_id: str,
        devid: str,
        duration_sec: int,
        label: str = "",
    ) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        if isinstance(duration_sec, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "duration_sec must be an integer")
        try:
            dur = int(duration_sec)
        except (TypeError, ValueError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "duration_sec must be an integer") from exc
        if dur < 1 or dur > 86400:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "duration_sec must be 1..86400")
        lbl = _clean_label(label)
        now_dt = self._now()
        now_s = utc_now_iso(now_dt)
        fire_s = utc_now_iso(now_dt + timedelta(seconds=dur))
        timer_id = str(uuid.uuid4())
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO box_timers (
                    timer_id, user_id, devid, duration_sec, fire_at, label, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'armed', ?)
                """,
                (timer_id, user_id, devid, dur, fire_s, lbl, now_s),
            )
            row = self.db.fetchone("SELECT * FROM box_timers WHERE timer_id = ?", (timer_id,))
        assert row is not None
        self._emit({"kind": "portal.box.timer_created", "user_id": user_id, "devid": devid, "timer_id": timer_id})
        return _serialize_timer(row)

    def cancel_timer(self, *, user_id: str, devid: str, timer_id: str) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        clean_tid = (timer_id or "").strip()
        with self.db.transaction():
            cnt = self.db.execute(
                """
                UPDATE box_timers
                SET status = 'cancelled'
                WHERE timer_id = ? AND user_id = ? AND devid = ?
                """,
                (clean_tid, user_id, devid),
            )
            row = self.db.fetchone("SELECT * FROM box_timers WHERE timer_id = ?", (clean_tid,))
        if cnt <= 0 or row is None:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "timer not found")
        self._emit({"kind": "portal.box.timer_cancelled", "user_id": user_id, "devid": devid, "timer_id": clean_tid})
        return _serialize_timer(row)
