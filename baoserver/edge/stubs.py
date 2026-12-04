"""Session, speaker API, and OTA stubs (seeded from server/replica/stubs.py)."""
from __future__ import annotations

import json
import secrets
from typing import Any, Callable

from baoserver.edge.http1 import json_resp, route
from baoserver.portal.settings import extract_device_id

ALARMS_LIST_PROVIDER: Callable[[str], list[dict[str, Any]]] | None = None
MQTT_REGISTER_PROVIDER: Callable[[str], dict[str, Any]] | None = None


def configure_stubs(
    *,
    alarms_provider: Callable[[str], list[dict[str, Any]]] | None = None,
    mqtt_register_provider: Callable[[str], dict[str, Any]] | None = None,
) -> None:
    global ALARMS_LIST_PROVIDER, MQTT_REGISTER_PROVIDER
    if alarms_provider is not None:
        ALARMS_LIST_PROVIDER = alarms_provider
    else:
        ALARMS_LIST_PROVIDER = None
    MQTT_REGISTER_PROVIDER = mqtt_register_provider

_TOK = {
    "access": "rpl-" + secrets.token_hex(12),
    "refresh": "rpl-" + secrets.token_hex(12),
    "open_id": "rpl-open-" + secrets.token_hex(6),
    "user_id": "rpl-user-" + secrets.token_hex(6),
}


def _sign_note(req, src):
    req.note["sign_present"] = bool(src.get("sign"))


@route("passport", "POST", r"/oauth2/token")
def oauth2_token(req):
    _sign_note(req, req.form)
    req.note["grant_type"] = req.form.get("grant_type")
    return json_resp(
        {
            "error_code": 0,
            "error": "",
            "access_token": _TOK["access"],
            "refresh_token": _TOK["refresh"],
            "expires_in": 2592000,
            "open_id": _TOK["open_id"],
        }
    )


@route("passport", "GET", r"/ucenter/foundation/user")
def foundation_user(req):
    _sign_note(req, req.query)
    return json_resp(
        {
            "code": 0,
            "desc": "",
            "data": {"open_id": _TOK["open_id"], "user_id": _TOK["user_id"]},
        }
    )


def _extract_devid_from_push_reg(req: Any, default_id: str = "") -> str:
    src = req.form or req.query or {}
    sentinel = "__NO_DEVID__"
    devid = extract_device_id(hdr=req.headers, form=src, default_id=sentinel)
    if devid and devid != sentinel:
        return devid
    raw_intent = str(src.get("intent") or "").strip()
    if raw_intent:
        try:
            parsed = json.loads(raw_intent)
            items = parsed if isinstance(parsed, list) else [parsed]
            for it in items:
                if not isinstance(it, dict):
                    continue
                data = it.get("data")
                if isinstance(data, dict) and data.get("device_name"):
                    return str(data["device_name"]).strip()
                if isinstance(it.get("device_name"), str) and it.get("device_name"):
                    return str(it["device_name"]).strip()
        except Exception:
            pass
    return (default_id or "").strip() or extract_device_id(hdr=req.headers, form=src)


def handle_push_service_register(req: Any, *, devid: str = "") -> Any:
    """Handle BizSpeaker/pushServiceRegister returning AliyunPushConfig inside IntentProtocol."""
    eff_devid = _extract_devid_from_push_reg(req, default_id=devid)
    sid = str((req.form or req.query or {}).get("sid") or "").strip()
    req.note["business_intent"] = "BizSpeaker.pushServiceRegister"
    req.note["devid"] = eff_devid
    if MQTT_REGISTER_PROVIDER is None:
        return json_resp(
            {
                "code": 503,
                "sid": sid,
                "message": "MQTT broker provisioning not configured",
                "data": {"success": False},
            },
            503,
        )
    creds = MQTT_REGISTER_PROVIDER(eff_devid)
    return json_resp({"code": 200, "sid": sid, "message": "", "data": creds})


def _is_push_service_register_request(req: Any) -> bool:
    tail = req.path.rstrip("/")
    if tail.endswith("BizSpeaker/pushServiceRegister"):
        return True
    src = req.form or req.query or {}
    if str(src.get("text") or "").strip() == "pushServiceRegister":
        return True
    raw_intent = str(src.get("intent") or "")
    return "pushServiceRegister" in raw_intent


def speaker_api(req):
    _sign_note(req, req.query or req.form)
    tail = req.path.rstrip("/")
    if _is_push_service_register_request(req):
        return handle_push_service_register(req)
    if tail.endswith("SmartHome/checkBindMijia"):
        return json_resp({"code": 200, "message": "", "data": {"is_bind": 0}})
    if tail.endswith("BizSpeaker/alarm_list"):
        devid = extract_device_id(hdr=req.headers, form=(req.query or req.form or {}))
        items = ALARMS_LIST_PROVIDER(devid) if ALARMS_LIST_PROVIDER is not None else []
        req.note["alarm_count"] = len(items)
        return json_resp({"code": 200, "message": "", "data": {"alarms": items, "list": items}})
    return json_resp({"code": 200, "message": "", "data": {}})


@route("ota", "GET", r"/check/.*")
def ota_check(req):
    _sign_note(req, req.query)
    return json_resp({"code": "404", "desc": "no update"})
