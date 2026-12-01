"""Session, speaker API, and OTA stubs (seeded from server/replica/stubs.py)."""
from __future__ import annotations

import secrets

from baoserver.edge.http1 import json_resp, route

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


def speaker_api(req):
    _sign_note(req, req.query or req.form)
    if req.path.rstrip("/").endswith("SmartHome/checkBindMijia"):
        return json_resp({"code": 200, "message": "", "data": {"is_bind": 0}})
    return json_resp({"code": 200, "message": "", "data": {}})


@route("ota", "GET", r"/check/.*")
def ota_check(req):
    _sign_note(req, req.query)
    return json_resp({"code": "404", "desc": "no update"})
