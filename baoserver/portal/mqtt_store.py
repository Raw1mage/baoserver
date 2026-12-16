"""SQLite mqtt_devices credentials store and Aliyun hmacsha1 MQTT auth verifier (T8)."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets
import threading
from typing import Any, Callable
import uuid

from baoserver.portal.db import PortalDatabase, PortalValidationError, utc_now, utc_now_iso
from baoserver.portal.db_schema import table_columns

_DEVID_RX = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_PK_RX = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_UNSET = object()


def _parse_bluetooth_connected(raw: Any) -> tuple[bool | None, str | None]:
    if raw is None:
        return None, None
    if isinstance(raw, bool):
        return raw, ("1" if raw else "0")
    txt = str(raw).strip()
    if not txt:
        return None, None
    low = txt.lower()
    if low in ("1", "true", "on", "connected", "active"):
        return True, txt
    if low in ("0", "false", "off", "disconnected", "inactive", "none"):
        return False, txt
    if txt.isdigit():
        return int(txt) > 0, txt
    return None, txt


def alarm_uuid_to_int_id(alarm_id: str) -> int:
    """Map UUID string alarm_id deterministically into positive 31-bit integer for AlarmBean."""
    digest = hashlib.sha256((alarm_id or "").encode("utf-8")).hexdigest()[:12]
    return (int(digest, 16) % 2147483000) + 1


def compute_aliyun_hmacsha1_password(
    *,
    product_key: str,
    device_name: str,
    device_secret: str,
    timestamp: str,
) -> str:
    """Compute exact Aliyun LinkKit MqttNet.java hmacsha1 CONNECT password."""
    client_key = f"{device_name}&{product_key}"
    params = {
        "clientId": client_key,
        "deviceName": device_name,
        "productKey": product_key,
        "timestamp": str(timestamp),
    }
    canonical = "".join(f"{k}{params[k]}" for k in sorted(params.keys()))
    mac = hmac.new(
        device_secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha1,
    )
    return mac.hexdigest().upper()


def parse_aliyun_mqtt_client_id(raw_client_id: str) -> dict[str, str] | None:
    """Parse '<deviceName>&<productKey>|securemode=2,signmethod=hmacsha1,timestamp=<ts>|'."""
    parts = (raw_client_id or "").split("|")
    if len(parts) < 2:
        return None
    head = parts[0].strip()
    if "&" not in head:
        return None
    device_name, _, product_key = head.partition("&")
    meta: dict[str, str] = {"client_key": head, "device_name": device_name, "product_key": product_key}
    kv_str = parts[1].strip()
    for item in kv_str.split(","):
        if "=" in item:
            k, _, v = item.partition("=")
            meta[k.strip()] = v.strip()
    return meta


class MqttDeviceStore:
    """Stores per-device MQTT credentials (mqtt_devices) and verifies Aliyun CONNECT signatures."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        product_key: str = "a1baoserver",
        endpoint_host: str = "",
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        clean_pk = (product_key or "a1baoserver").strip()
        self.product_key = clean_pk if _SAFE_PK_RX.match(clean_pk) else "a1baoserver"
        self.endpoint_host = (endpoint_host or "").strip() or f"{self.product_key}.iot-as-mqtt.cn-shanghai.aliyuncs.com"
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn
        self._state_lock = threading.Lock()
        self._control_state: dict[str, dict[str, Any]] = {}
        self._persist_control_cols = {"last_volume", "mic_muted"}.issubset(table_columns(self.db, "devices"))
        self._hydrate_control_states()

    @staticmethod
    def _default_control_state() -> dict[str, Any]:
        return {"mic_muted": False, "volume": None, "bluetooth_connected": None, "bluetooth_status": None}

    def _hydrate_control_states(self) -> None:
        if not self._persist_control_cols:
            return
        rows = self.db.fetchall(
            "SELECT devid, last_volume, mic_muted FROM devices WHERE last_volume IS NOT NULL OR mic_muted != 0"
        )
        with self._state_lock:
            for row in rows:
                dev = str(row["devid"] or "").strip()
                if not dev:
                    continue
                raw_v = row.get("last_volume")
                vol = max(0, min(10, int(raw_v))) if raw_v is not None else None
                self._control_state[dev] = {
                    "mic_muted": bool(int(row.get("mic_muted") or 0)),
                    "volume": vol,
                    "bluetooth_connected": None,
                    "bluetooth_status": None,
                }

    def _load_or_default_locked(self, clean_dev: str) -> dict[str, Any]:
        if clean_dev in self._control_state:
            return dict(self._control_state[clean_dev])
        st = self._default_control_state()
        if clean_dev and self._persist_control_cols:
            row = self.db.fetchone(
                "SELECT last_volume, mic_muted FROM devices WHERE devid = ?",
                (clean_dev,),
            )
            if row is not None:
                raw_v = row.get("last_volume")
                st["volume"] = max(0, min(10, int(raw_v))) if raw_v is not None else None
                st["mic_muted"] = bool(int(row.get("mic_muted") or 0))
                self._control_state[clean_dev] = dict(st)
        return st

    def _persist_control_state_locked(self, clean_dev: str, st: dict[str, Any]) -> None:
        if not clean_dev or not self._persist_control_cols:
            return
        vol = st.get("volume")
        muted = 1 if st.get("mic_muted") else 0
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO devices (devid, owner_user_id, nickname, legacy_mode, bound_at, last_volume, mic_muted)
                VALUES (?, NULL, '', 0, '', ?, ?)
                ON CONFLICT(devid) DO UPDATE SET
                    last_volume = excluded.last_volume,
                    mic_muted = excluded.mic_muted
                """,
                (clean_dev, vol, muted),
            )

    def record_control_state(
        self,
        devid: str,
        command: str,
        *,
        volume: int | None = None,
        delta: int | None = None,
        bluetooth_status: Any = _UNSET,
    ) -> dict[str, Any]:
        """Update and persist remote control state telemetry after MQTT control, voice command, or BoxStatus report."""
        clean_dev = (devid or "").strip()
        cmd = (command or "").strip().lower()
        with self._state_lock:
            st = self._load_or_default_locked(clean_dev)
            prev_vol = st.get("volume")
            prev_muted = bool(st.get("mic_muted", False))
            if cmd == "mic_mute":
                st["mic_muted"] = True
            elif cmd == "mic_unmute":
                st["mic_muted"] = False
            elif cmd == "vol_set" and volume is not None:
                st["volume"] = max(0, min(10, int(volume)))
            elif cmd == "vol_max":
                st["volume"] = 10
            elif cmd == "vol_min":
                st["volume"] = 0
            elif cmd == "vol_up":
                step = max(1, int(delta or 1))
                if st.get("volume") is not None:
                    st["volume"] = min(10, int(st["volume"]) + step)
            elif cmd == "vol_down":
                step = max(1, int(delta or 1))
                if st.get("volume") is not None:
                    st["volume"] = max(0, int(st["volume"]) - step)
            if bluetooth_status is not _UNSET:
                bt_conn, bt_raw = _parse_bluetooth_connected(bluetooth_status)
                st["bluetooth_connected"] = bt_conn
                st["bluetooth_status"] = bt_raw
            if clean_dev:
                self._control_state[clean_dev] = dict(st)
                if st.get("volume") != prev_vol or bool(st.get("mic_muted", False)) != prev_muted:
                    self._persist_control_state_locked(clean_dev, st)
            return dict(st)

    def get_control_state(self, devid: str) -> dict[str, Any]:
        clean_dev = (devid or "").strip()
        with self._state_lock:
            return self._load_or_default_locked(clean_dev)

    def _now_iso(self) -> str:
        dt = self._now_fn()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return utc_now_iso(dt)

    def _emit(self, ev: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(ev)
            except Exception:
                pass

    def provision_device(self, devid: str) -> dict[str, Any]:
        """Get or provision durable AliyunPushConfig credentials in mqtt_devices for devid."""
        clean_dev = (devid or "").strip()
        if not clean_dev or not _DEVID_RX.match(clean_dev):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "invalid devid for MQTT provisioning")
        with self.db.transaction():
            # Ensure devices row exists to satisfy FOREIGN KEY even before user pairing.
            self.db.execute(
                """
                INSERT OR IGNORE INTO devices (devid, owner_user_id, nickname, legacy_mode, bound_at)
                VALUES (?, NULL, '', 0, '')
                """,
                (clean_dev,),
            )
            row = self.db.fetchone(
                "SELECT * FROM mqtt_devices WHERE devid = ?",
                (clean_dev,),
            )
            if row is None:
                pk = self.product_key
                dev_name = clean_dev
                dev_secret = secrets.token_hex(16)
                iot_id = secrets.token_hex(12)
                sub_topic = f"/{pk}/{dev_name}/data"
                self.db.execute(
                    """
                    INSERT INTO mqtt_devices (
                        devid, product_key, device_name, device_secret, iot_id,
                        sub_topic, last_connected_at, last_seen_at, online
                    )
                    VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, 0)
                    """,
                    (clean_dev, pk, dev_name, dev_secret, iot_id, sub_topic),
                )
                row = self.db.fetchone("SELECT * FROM mqtt_devices WHERE devid = ?", (clean_dev,))
        assert row is not None
        self._emit({"kind": "mqtt.device.provisioned", "devid": clean_dev, "product_key": row["product_key"]})
        return {
            "product_key": row["product_key"],
            "device_name": row["device_name"],
            "device_secret": row["device_secret"],
            "iot_id": row["iot_id"],
            "sub_topic": row["sub_topic"],
            "request_id": str(uuid.uuid4()),
            "success": True,
        }

    def verify_connect_auth(
        self,
        *,
        client_id: str,
        username: str,
        password: str,
    ) -> tuple[bool, str, str, bool]:
        """Verify Aliyun hmacsha1 MQTT CONNECT packet; return (ok, devid, sub_topic, previously_subscribed)."""
        parsed = parse_aliyun_mqtt_client_id(client_id)
        if parsed is None:
            return False, "", "", False
        sign_method = (parsed.get("signmethod") or "").lower()
        ts = (parsed.get("timestamp") or "").strip()
        if sign_method != "hmacsha1" or not ts:
            return False, "", "", False
        if (username or "").strip() != parsed["client_key"]:
            return False, "", "", False
        row = self.db.fetchone(
            """
            SELECT devid, product_key, device_name, device_secret, sub_topic, last_subscribed_at
            FROM mqtt_devices
            WHERE product_key = ? AND device_name = ?
            """,
            (parsed["product_key"], parsed["device_name"]),
        )
        if row is None:
            return False, "", "", False
        expected = compute_aliyun_hmacsha1_password(
            product_key=str(row["product_key"]),
            device_name=str(row["device_name"]),
            device_secret=str(row["device_secret"]),
            timestamp=ts,
        )
        provided = (password or "").strip().upper()
        if not provided or not hmac.compare_digest(provided, expected):
            return False, "", "", False
        previously_subscribed = bool(str(row.get("last_subscribed_at") or "").strip())
        return True, str(row["devid"]), str(row["sub_topic"]), previously_subscribed

    def mark_subscribed(self, devid: str, topics: list[str] | tuple[str, ...] | None = None) -> None:
        """Persist durable last_subscribed_at once a speaker completes MQTT SUBSCRIBE."""
        clean_dev = (devid or "").strip()
        if not clean_dev:
            return
        row = self.db.fetchone("SELECT sub_topic FROM mqtt_devices WHERE devid = ?", (clean_dev,))
        if row is None:
            return
        sub_topic = str(row["sub_topic"] or "")
        if topics is not None:
            clean_topics = [str(t or "").strip() for t in topics if str(t or "").strip()]
            if not clean_topics:
                return
            if sub_topic and not any(t in ("#", sub_topic) or t.endswith("/#") for t in clean_topics):
                # Allow exact match or wildcard '+' matching segment count
                matched = False
                sub_parts = sub_topic.split("/")
                for filt in clean_topics:
                    f_parts = filt.split("/")
                    if len(f_parts) == len(sub_parts) and all(fp in ("+", sp) for fp, sp in zip(f_parts, sub_parts)):
                        matched = True
                        break
                if not matched:
                    return
        now_s = self._now_iso()
        with self.db.transaction():
            self.db.execute(
                """
                UPDATE mqtt_devices
                SET last_subscribed_at = ?, last_seen_at = ?
                WHERE devid = ?
                """,
                (now_s, now_s, clean_dev),
            )

    def mark_session_state(self, devid: str, *, online: bool, connected: bool = False) -> None:
        now_s = self._now_iso()
        with self.db.transaction():
            if connected:
                self.db.execute(
                    """
                    UPDATE mqtt_devices
                    SET online = ?, last_connected_at = ?, last_seen_at = ?
                    WHERE devid = ?
                    """,
                    (1 if online else 0, now_s, now_s, devid),
                )
            else:
                self.db.execute(
                    """
                    UPDATE mqtt_devices
                    SET online = ?, last_seen_at = ?
                    WHERE devid = ?
                    """,
                    (1 if online else 0, now_s, devid),
                )

    def get_status(
        self,
        devid: str,
        *,
        live_online: bool | None = None,
        live_subscribed: bool | None = None,
    ) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM mqtt_devices WHERE devid = ?", (devid,))
        if row is None:
            return {
                "provisioned": False,
                "online": False,
                "subscribed": False,
                "product_key": self.product_key,
                "device_name": devid,
                "sub_topic": f"/{self.product_key}/{devid}/data",
                "last_connected_at": None,
                "last_seen_at": None,
                "last_subscribed_at": None,
                "endpoint_host": self.endpoint_host,
            }
        eff_online = bool(live_online) if live_online is not None else bool(int(row.get("online") or 0))
        eff_subscribed = bool(live_subscribed) if live_subscribed is not None else False
        pk = str(row["product_key"])
        return {
            "provisioned": True,
            "online": eff_online,
            "subscribed": eff_online and eff_subscribed,
            "product_key": pk,
            "device_name": row["device_name"],
            "sub_topic": row["sub_topic"],
            "last_connected_at": row.get("last_connected_at"),
            "last_seen_at": row.get("last_seen_at"),
            "last_subscribed_at": row.get("last_subscribed_at"),
            "endpoint_host": f"{pk}.iot-as-mqtt.cn-shanghai.aliyuncs.com",
        }
