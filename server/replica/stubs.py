"""A2 Session & Stubs (cloud/server-replica task 2.3).

passport :8888 (protocol-notes §1.5, §4), speaker API (§1.5, §7), OTA no-update (§7).
Tokens are opaque per-process random strings: the client never verifies them, and the replica holds
no vendor secret (DD-3). Signs are logged as present/absent only.
"""
import secrets
from front import route, json_resp

_TOK = {"access": "rpl-" + secrets.token_hex(12), "refresh": "rpl-" + secrets.token_hex(12),
        "open_id": "rpl-open-" + secrets.token_hex(6), "user_id": "rpl-user-" + secrets.token_hex(6)}


def _sign_note(req, src):
    req.note["sign_present"] = bool(src.get("sign"))


# ---- passport :8888 (role "passport") ----
@route("passport", "POST", r"/oauth2/token")
def oauth2_token(req):
    _sign_note(req, req.form)
    req.note["grant_type"] = req.form.get("grant_type")
    # error_code <= 0 is success; access_token/refresh_token/expires_in/open_id are stored (sauth/b.java:114-160)
    return json_resp({"error_code": 0, "error": "", "access_token": _TOK["access"], "refresh_token": _TOK["refresh"],
                      "expires_in": 2592000, "open_id": _TOK["open_id"]})


@route("passport", "GET", r"/ucenter/foundation/user")
def foundation_user(req):
    _sign_note(req, req.query)
    # only data != null is checked (sauth/c.java:43-53)
    return json_resp({"code": 0, "desc": "", "data": {"open_id": _TOK["open_id"], "user_id": _TOK["user_id"]}})


# ---- speaker API on jp-xiaobaoapispeaker:443 (role "front", host-routed in nlu.py's dispatcher) ----
def speaker_api(req):
    _sign_note(req, req.query or req.form)
    # HTTP 200 and ResponseBean.code == 200 (data/request/d.java:64; smarthome/data/request/a.java:21-66)
    if req.path.rstrip("/").endswith("SmartHome/checkBindMijia"):
        return json_resp({"code": 200, "message": "", "data": {"is_bind": 0}})
    return json_resp({"code": 200, "message": "", "data": {}})


# ---- OTA on jp-api.update:80 (role "ota") ----
@route("ota", "GET", r"/check/.*")
def ota_check(req):
    _sign_note(req, req.query)
    # only code == "200" (string) starts an upgrade evaluation (upgrade/a/e.java:40-54,78-96)
    return json_resp({"code": "404", "desc": "no update"})
