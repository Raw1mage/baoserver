"""Device-scoped MCP tool catalog, voice bridge hooks, and tokenless skill resource (A2)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from baoserver.core.media_models import MediaTrack
from baoserver.portal.agents import AgentAuthContext
from baoserver.portal.db import PortalError, PortalForbiddenError, PortalNotFoundError, PortalValidationError
from baoserver.portal.mqtt_routes import _is_broker_push_ready, send_device_mqtt_control, try_push_alarm, try_push_dnd
from baoserver.portal.playlist_routes import _parse_track, _push_speaker_inv, _push_speaker_track, _run_ingest

ONBOARDING_SKILL_URI = "baoserver://skill/onboarding"
TOKENLESS_PLACEHOLDER = "<YOUR_PORTAL_ISSUED_TOKEN>"
MAX_VOICE_WAIT_SECONDS = 55


class McpRpcError(Exception):
    """Structured JSON-RPC 2.0 domain error raised inside MCP tool/resource dispatch."""

    def __init__(self, rpc_code: int, code: str, message: str, *, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.rpc_code, self.code, self.message = int(rpc_code), code, message
        self.data = dict(data) if data is not None else {"code": code}


def render_onboarding_skill_markdown(origin_url: str = "https://baoserver.local") -> str:
    """Return credential-free Markdown guide using <YOUR_PORTAL_ISSUED_TOKEN> only (TV-4)."""
    base = (origin_url or "https://baoserver.local").strip().rstrip("/")
    return (
        f"# 小豹音箱（Baobao）MCP 代理操作手冊\n\n"
        f"此手冊為公開且不含真實憑證之指引（Tokenless Skill）。請向音箱擁有者在 `/portal/agents` 取得權杖後，將 `{TOKENLESS_PLACEHOLDER}` 替換為真實權杖。\n\n"
        f"## 1. Streamable HTTP 連線端點\n"
        f"- **Endpoint**: `{base}/portal/mcp`\n"
        f"- **Authorization Header（嚴格僅限 Header，禁止 Cookie 與 URL ?token=）**: `Authorization: Bearer {TOKENLESS_PLACEHOLDER}`\n"
        f"- **Session**: 先以 `POST {base}/portal/mcp` (`initialize`) 取得 `Mcp-Session-Id`，再送 `notifications/initialized`；可選開啟 `GET {base}/portal/mcp` SSE（支援 `Last-Event-ID` 續傳與 20 秒 Keepalive）；結束時送出 `DELETE {base}/portal/mcp`。\n\n"
        f"## 2. 工具清單（Capability Scopes）\n"
        f"- `read`: `bao_list_devices`, `bao_get_device_settings`\n"
        f"- `control`: `bao_update_device_settings`, `bao_tts_broadcast`\n"
        f"- `media`: `bao_manage_playlists` (`list|get|create|add_items|remove_items|import_url`), `bao_control_playback` (`status|play_playlist|next|prev|pause|resume|stop|jump|play_mode`)\n"
        f"- `alarms`: `bao_manage_alarms` (`list|create|update|delete|sync`)\n"
        f"- `voice_takeover`: `bao_acquire_voice_lease`, `bao_release_voice_lease`, `bao_wait_voice_turn` (timeout<=55s), `bao_reply_voice_turn`\n\n"
        f"## 3. 常見錯誤碼\n"
        f"- HTTP `401 MCP_AUTH_BEARER_REQUIRED`: 缺少 Bearer、夾帶 Cookie 或 URL `?token=`。\n"
        f"- JSON-RPC `-32003` (`MCP_SCOPE_FORBIDDEN`): `devid` 未授權或 scope 不足。\n"
        f"- JSON-RPC `-32004` (`VOICE_LEASE_CONFLICT`) / `-32005` (`VOICE_TURN_EXPIRED`): 租約衝突或語音回合已備援逾時。\n"
    )


def _tool_def(name: str, desc: str, props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return {"name": name, "description": desc, "inputSchema": schema}


_DEV = {"devid": {"type": "string"}}
_TOOLS_CATALOG: tuple[dict[str, Any], ...] = (
    _tool_def("bao_list_devices", "List speaker devices accessible to this agent (scope: read).", {}),
    _tool_def("bao_get_device_settings", "Get device settings and routing status for devid (scope: read).", _DEV, ["devid"]),
    _tool_def("bao_update_device_settings", "Update device settings for devid (scope: control).", {**_DEV, "updates": {"type": "object"}}, ["devid", "updates"]),
    _tool_def(
        "bao_manage_playlists",
        "Manage playlists: list, get, create, add_items, remove_items, import_url (scope: media).",
        {
            "action": {"type": "string", "enum": ["list", "get", "create", "add_items", "remove_items", "import_url"]},
            **_DEV, "playlist_id": {"type": "string"}, "name": {"type": "string"}, "source": {"type": "string"},
            "items": {"type": "array"}, "item_id": {"type": "string"}, "item_ids": {"type": "array", "items": {"type": "string"}},
        },
        ["action"],
    ),
    _tool_def(
        "bao_control_playback",
        "Control speaker playback: status, play_playlist, next, prev, pause, resume, stop, jump, play_mode (scope: media).",
        {
            **_DEV, "playlist_id": {"type": "string"}, "index": {"type": "integer"}, "play_mode": {"type": "string"}, "target": {"type": "string"},
            "action": {"type": "string", "enum": ["status", "play_playlist", "next", "prev", "pause", "resume", "stop", "jump", "play_mode"]},
        },
        ["devid", "action"],
    ),
    _tool_def(
        "bao_manage_alarms",
        "Manage speaker alarms: list, create, update, delete, sync (scope: alarms).",
        {
            **_DEV, "alarm_id": {"type": "string"}, "time_hhmm": {"type": "string"}, "repeat_mask": {"type": "string"},
            "label": {"type": "string"}, "enabled": {"type": "boolean"},
            "action": {"type": "string", "enum": ["list", "create", "update", "delete", "sync"]},
        },
        ["devid", "action"],
    ),
    _tool_def("bao_tts_broadcast", "Speak text aloud on speaker devid over MQTT TTS (scope: control).", {**_DEV, "text": {"type": "string"}}, ["devid", "text"]),
    _tool_def("bao_search_youtube", "Search YouTube videos via ytlite_bridge with pagination (scope: media).", {"query": {"type": "string"}, "page": {"type": "integer", "minimum": 1}, "limit": {"type": "integer", "minimum": 1, "maximum": 30}, "playlist_id": {"type": "string"}}, ["query"]),
    _tool_def("bao_add_playlist_track", "Add a normalized YouTube track into a user playlist (scope: media).", {"playlist_id": {"type": "string"}, "video_id": {"type": "string"}, "title": {"type": "string"}, "author": {"type": "string"}, "length_seconds": {"type": "integer", "minimum": 0}, "thumbnail": {"type": "string"}}, ["playlist_id", "video_id"]),
    _tool_def("bao_acquire_voice_lease", "Acquire exclusive voice takeover lease on devid (scope: voice_takeover).", {**_DEV, "force": {"type": "boolean"}}, ["devid"]),
    _tool_def("bao_release_voice_lease", "Release active voice takeover lease on devid (scope: voice_takeover).", _DEV, ["devid"]),
    _tool_def("bao_wait_voice_turn", "Long-poll <=55s for a speaker voice turn while re-validating auth on wake (scope: voice_takeover).", {**_DEV, "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 55}}),
    _tool_def("bao_reply_voice_turn", "Reply to pending turn_id with spoken text & optional play_url/action (scope: voice_takeover).", {"turn_id": {"type": "string"}, "text": {"type": "string"}, "play_url": {"type": "string"}, "action": {"type": "object"}}, ["turn_id", "text"]),
)


def list_tools_catalog() -> list[dict[str, Any]]:
    return [dict(item) for item in _TOOLS_CATALOG]


def list_resources_catalog() -> list[dict[str, Any]]:
    return [{"uri": ONBOARDING_SKILL_URI, "name": "Baobao Portal MCP Onboarding Guide", "description": "Tokenless Markdown guide with placeholders for /portal/mcp usage.", "mimeType": "text/markdown"}]


def read_resource(uri: str, *, origin_url: str = "https://baoserver.local") -> dict[str, Any]:
    if (clean := (uri or "").strip()) != ONBOARDING_SKILL_URI:
        raise McpRpcError(-32602, "MCP_RESOURCE_NOT_FOUND", f"unknown resource URI: {clean!r}")
    return {"contents": [{"uri": ONBOARDING_SKILL_URI, "mimeType": "text/markdown", "text": render_onboarding_skill_markdown(origin_url)}]}


def assert_scope_and_device(runtime: Any, agent_ctx: AgentAuthContext, *, required_scope: str, devid: str | None = None) -> str:
    """Enforce agent capability scope, device_locked binding list, and live DB user ownership."""
    if required_scope not in agent_ctx.scopes:
        raise McpRpcError(-32003, "MCP_SCOPE_FORBIDDEN", f"agent lacks required scope {required_scope!r}")
    if devid is None:
        return ""
    if not (clean_dev := str(devid or "").strip()):
        raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "devid is required")
    if agent_ctx.device_locked and clean_dev not in agent_ctx.allowed_devids:
        raise McpRpcError(-32003, "MCP_SCOPE_FORBIDDEN", f"device-locked agent cannot access devid {clean_dev!r}")
    try:
        runtime.db.assert_device_owner(clean_dev, agent_ctx.user_id)
    except (PortalForbiddenError, PortalNotFoundError) as exc:
        raise McpRpcError(-32003, "MCP_SCOPE_FORBIDDEN", exc.message) from exc
    return clean_dev


def _require_ytlite(agent_ctx: AgentAuthContext) -> None:
    if not agent_ctx.ytlite_entitled and agent_ctx.role.strip().lower() != "owner":
        raise McpRpcError(-32003, "YTLITE_PERMISSION_DENIED", "account is not entitled for YouTube media control")


class _RuntimeShim:
    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime


def _handle_list_devices(runtime: Any, agent_ctx: AgentAuthContext, _args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    assert_scope_and_device(runtime, agent_ctx, required_scope="read")
    broker = getattr(runtime, "mqtt_broker", None)
    sub_fn, allowed = getattr(broker, "is_device_subscribed", None), set(agent_ctx.allowed_devids)
    items: list[dict[str, Any]] = []
    for snap in runtime.telemetry.list_devices_dashboard(user_id=agent_ctx.user_id):
        it = snap.to_dict()
        dev = it["devid"]
        if agent_ctx.device_locked and dev not in allowed:
            continue
        mqtt_on = bool(broker.is_device_online(dev)) if broker is not None else False
        it.update({"mqtt_online": bool(sub_fn(dev)) if (mqtt_on and callable(sub_fn)) else mqtt_on, "routing": runtime.get_routing_summary(user_id=agent_ctx.user_id, devid=dev)})
        items.append(it)
    return {"devices": items, "device_locked": agent_ctx.device_locked}


def _handle_get_settings(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    devid = assert_scope_and_device(runtime, agent_ctx, required_scope="read", devid=str(args.get("devid") or ""))
    pol = runtime.settings.get_settings_for_user(user_id=agent_ctx.user_id, devid=devid)
    return {"devid": devid, "settings": pol.to_dict(), "routing": runtime.get_routing_summary(user_id=agent_ctx.user_id, devid=devid)}


def _handle_update_settings(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    devid = assert_scope_and_device(runtime, agent_ctx, required_scope="control", devid=str(args.get("devid") or ""))
    updates = args.get("updates")
    if not isinstance(updates, Mapping) or not updates:
        raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "updates must be a non-empty object")
    pol = runtime.settings.update_settings(user_id=agent_ctx.user_id, devid=devid, updates=dict(updates))
    out: dict[str, Any] = {"devid": devid, "settings": pol.to_dict(), "routing": runtime.get_routing_summary(user_id=agent_ctx.user_id, devid=devid)}
    if "dnd_config" in updates:
        out["mqtt_push"] = try_push_dnd(runtime, devid=devid, dnd_config=pol.dnd_config)
    return out


def _handle_manage_playlists(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    optional_dev = args.get("devid")
    assert_scope_and_device(runtime, agent_ctx, required_scope="media", devid=str(optional_dev) if optional_dev else None)
    act, store, uid = str(args.get("action") or "").strip().lower(), runtime.playlists, agent_ctx.user_id
    if act == "list":
        return {"playlists": store.list_playlists(uid)}
    if act == "get":
        if not (pid := str(args.get("playlist_id") or "").strip()):
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "playlist_id is required")
        return {"playlist": store.get_playlist(uid, pid)}
    if act == "create":
        pl = store.create_playlist(uid, name=str(args.get("name") or ""), alias=str(args.get("alias") or ""), description=str(args.get("description") or ""), source_url=str(args.get("source_url") or ""), pinned=bool(args.get("pinned", False)))
        if isinstance(args.get("items"), list) and args["items"]:
            store.add_items(uid, pl["playlist_id"], [_parse_track(x) for x in args["items"]])
            pl = store.get_playlist(uid, pl["playlist_id"])
        return {"playlist": pl}
    if act == "add_items":
        if not (pid := str(args.get("playlist_id") or "").strip()):
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "playlist_id is required")
        raw_items = args.get("items")
        tracks = [_parse_track(x) for x in raw_items] if isinstance(raw_items, list) else ([_parse_track(args)] if (args.get("video_id") or args.get("videoId")) else [])
        if not tracks:
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "items or video_id is required")
        return store.add_items(uid, pid, tracks, deduplicate=bool(args.get("deduplicate", True)))
    if act == "remove_items":
        pid, ids = str(args.get("playlist_id") or "").strip(), list(args.get("item_ids") or ([args["item_id"]] if args.get("item_id") else []))
        if not pid or not ids:
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "playlist_id and item_id/item_ids required")
        remaining: list[dict[str, Any]] = []
        for iid in ids:
            remaining = store.remove_item(uid, pid, str(iid))
        return {"playlist_id": pid, "items": remaining}
    if act == "import_url":
        _require_ytlite(agent_ctx)
        src = str(args.get("source") or args.get("url") or "").strip()
        ing = _run_ingest(_RuntimeShim(runtime), uid, src, max_items=args.get("max_items"))
        pid = str(args.get("playlist_id") or "").strip()
        if not pid and args.get("create_playlist_name"):
            pid = store.create_playlist(uid, name=str(args["create_playlist_name"]), source_url=src[:512])["playlist_id"]
        if pid and ing["tracks"]:
            return {"import": ing, **store.add_items(uid, pid, [MediaTrack.from_dict(t) for t in ing["tracks"]])}
        return {"import": ing}
    raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", f"unsupported playlist action: {act!r}")


def _handle_control_playback(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    devid = assert_scope_and_device(runtime, agent_ctx, required_scope="media", devid=str(args.get("devid") or ""))
    act, mq, store, uid = str(args.get("action") or "").strip().lower(), getattr(runtime, "media_queue", None), runtime.playlists, agent_ctx.user_id
    if act == "status":
        snap = mq.snapshot(devid, hydrate=True) if mq is not None else (store.get_playback_state(devid, user_id=uid) or {"devid": devid, "play_state": "stopped", "tracks": []})
        return {"devid": devid, "playback": snap}
    _require_ytlite(agent_ctx)
    if mq is None:
        raise McpRpcError(-32002, "MEDIA_QUEUE_UNAVAILABLE", "media queue is unavailable")
    if act == "play_playlist":
        if not (pid := str(args.get("playlist_id") or "").strip()):
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "playlist_id is required")
        pl = store.get_playlist(uid, pid)
        tracks = [MediaTrack.from_dict({"video_id": it["video_id"], "title": it["title"], "author": it.get("channel_title") or "", "length_seconds": it.get("duration_sec") or 0, "thumbnail": it.get("thumb_url") or ""}) for it in pl["items"]]
        if not tracks:
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "playlist is empty")
        tr, _tok, has_next = mq.set_queue(devid, tracks, playlist_id=pid, playlist_title=pl["name"], play_mode=args.get("play_mode"), current_index=int(args.get("index") or 0), play_state="playing")
        target = str(args.get("target") or "speaker").strip().lower()
        store.record_history(uid, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source="browser" if target == "browser" else "speaker")
        push = {"pushed": False, "reason": "browser_target"} if target == "browser" else _push_speaker_track(runtime, devid=devid, track=tr, has_next=has_next)
        return {"devid": devid, "track": tr.to_dict(), "mqtt_push": push, "playback": mq.snapshot(devid, hydrate=False)}
    if act in ("next", "prev", "jump"):
        stepped = mq.next_track(devid) if act == "next" else (mq.prev_track(devid) if act == "prev" else mq.jump_to(devid, int(args.get("index") or 0)))
        if stepped is None:
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "no track available in playback queue")
        tr, _tok, has_next = stepped
        store.record_history(uid, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source="speaker")
        return {"devid": devid, "track": tr.to_dict(), "mqtt_push": _push_speaker_track(runtime, devid=devid, track=tr, has_next=has_next), "playback": mq.snapshot(devid, hydrate=False)}
    if act in ("pause", "resume", "stop"):
        snap = mq.set_play_state(devid, "paused" if act == "pause" else ("playing" if act == "resume" else "stopped"))
        return {"devid": devid, "mqtt_push": _push_speaker_inv(runtime, devid=devid, command="play" if act == "resume" else "pause"), "playback": snap}
    if act == "play_mode":
        try:
            return {"devid": devid, "playback": runtime.set_device_play_mode(devid, str(args.get("play_mode") or ""))}
        except ValueError as exc:
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", str(exc)) from exc
    raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", f"unsupported playback action: {act!r}")


def _handle_manage_alarms(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    devid = assert_scope_and_device(runtime, agent_ctx, required_scope="alarms", devid=str(args.get("devid") or ""))
    act, store, uid = str(args.get("action") or "").strip().lower(), runtime.box_controls, agent_ctx.user_id
    if act == "list":
        return {"devid": devid, "alarms": store.list_alarms(user_id=uid, devid=devid)}
    if act == "create":
        item = store.create_alarm(user_id=uid, devid=devid, time_hhmm=str(args.get("time_hhmm") or ""), repeat_mask=str(args.get("repeat_mask") or ""), label=str(args.get("label") or ""), enabled=args.get("enabled", True), ringtone_type=str(args.get("ringtone_type") or "default"), ringtone_source=str(args.get("ringtone_source") or ""), ringtone_title=str(args.get("ringtone_title") or ""))
        push = try_push_alarm(runtime, user_id=uid, devid=devid, op="set_alarm", alarm=item) if item.get("enabled", True) else {"pushed": False, "reason": "disabled"}
        return {"devid": devid, "alarm": item, "mqtt_push": push}
    if act == "update":
        aid = str(args.get("alarm_id") or "").strip()
        prev = store.get_alarm(user_id=uid, devid=devid, alarm_id=aid)
        item = store.update_alarm(user_id=uid, devid=devid, alarm_id=aid, time_hhmm=args.get("time_hhmm"), repeat_mask=args.get("repeat_mask"), label=args.get("label"), enabled=args.get("enabled"))
        push = try_push_alarm(runtime, user_id=uid, devid=devid, op="modify_alarm" if item.get("enabled", True) else "delete_alarm", alarm=item, prev_ringtone_type=str(prev.get("ringtone_type") or "default"), prev_alarm_mode=str(prev.get("alarm_mode") or "announce"))
        return {"devid": devid, "alarm": item, "mqtt_push": push}
    if act == "delete":
        aid = str(args.get("alarm_id") or "").strip()
        prev = store.get_alarm(user_id=uid, devid=devid, alarm_id=aid)
        store.delete_alarm(user_id=uid, devid=devid, alarm_id=aid)
        push = try_push_alarm(runtime, user_id=uid, devid=devid, op="delete_alarm", alarm=prev, prev_ringtone_type=str(prev.get("ringtone_type") or "default"), prev_alarm_mode=str(prev.get("alarm_mode") or "announce"))
        return {"devid": devid, "deleted": True, "alarm_id": aid, "mqtt_push": push}
    if act == "sync":
        if not _is_broker_push_ready(getattr(runtime, "mqtt_broker", None), devid):
            return {"devid": devid, "mqtt_push": {"pushed": False, "reason": "MQTT_DEVICE_OFFLINE"}}
        return {"devid": devid, **send_device_mqtt_control(runtime, user_id=uid, devid=devid, command="alarm_sync", payload={})}
    raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", f"unsupported alarm action: {act!r}")


def _handle_tts_broadcast(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    devid = assert_scope_and_device(runtime, agent_ctx, required_scope="control", devid=str(args.get("devid") or ""))
    text = " ".join(str(args.get("text") or "").strip().split())
    if not text or len(text) > 500:
        raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "text must be 1..500 characters")
    return {"devid": devid, "delivery": send_device_mqtt_control(runtime, user_id=agent_ctx.user_id, devid=devid, command="tts_broadcast", payload={"text": text})}


def _handle_search_youtube(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    assert_scope_and_device(runtime, agent_ctx, required_scope="media")
    _require_ytlite(agent_ctx)
    bridge = getattr(runtime, "ytlite_bridge", None)
    if bridge is None:
        raise McpRpcError(-32002, "YTLITE_CORE_UNAVAILABLE", "ytlite_core bridge unavailable")
    q = str(args.get("query") or "").strip()
    if not q:
        raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "query is required")
    page = max(1, int(args.get("page") or 1))
    limit = max(1, min(30, int(args.get("limit") or 10)))
    try:
        res = bridge.search_videos(user_id=agent_ctx.user_id, query=q, page=page, limit=limit)
    except Exception as exc:
        if hasattr(exc, "code") and hasattr(exc, "message"):
            raise McpRpcError(-32002, str(getattr(exc, "code")), str(getattr(exc, "message"))) from exc
        raise
    pid = str(args.get("playlist_id") or "").strip()
    existing = {str(it.get("video_id") or "") for it in (runtime.playlists.get_playlist(agent_ctx.user_id, pid).get("items") or [])} if pid else set()
    tracks = [{**(t.to_dict() if hasattr(t, "to_dict") else dict(t)), "already_in_playlist": str(getattr(t, "video_id", "")) in existing} for t in res.get("tracks") or []]
    return {"query": res["query"], "page": res["page"], "has_more": bool(res.get("has_more")), "tracks": tracks}


def _handle_add_playlist_track(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], _sid: str) -> dict[str, Any]:
    assert_scope_and_device(runtime, agent_ctx, required_scope="media")
    if not (pid := str(args.get("playlist_id") or "").strip()):
        raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "playlist_id is required")
    track = _parse_track(args)
    return runtime.playlists.add_items(agent_ctx.user_id, pid, [track], deduplicate=bool(args.get("deduplicate", True)))


def _handle_voice_tool(name: str) -> Callable[[Any, AgentAuthContext, Mapping[str, Any], str], dict[str, Any]]:
    def _runner(runtime: Any, agent_ctx: AgentAuthContext, args: Mapping[str, Any], sid: str) -> dict[str, Any]:
        opt_dev = str(args.get("devid") or "").strip() or None
        assert_scope_and_device(runtime, agent_ctx, required_scope="voice_takeover", devid=opt_dev)
        broker = getattr(runtime, "voice_broker", None)
        if broker is None:
            raise McpRpcError(-32006, "VOICE_BRIDGE_UNAVAILABLE", "voice bridge broker is not attached to runtime yet")
        if name in ("bao_acquire_voice_lease", "bao_release_voice_lease"):
            dev = assert_scope_and_device(runtime, agent_ctx, required_scope="voice_takeover", devid=str(args.get("devid") or ""))
            if name == "bao_acquire_voice_lease":
                return broker.acquire_lease(agent_ctx=agent_ctx, devid=dev, session_id=sid, force=bool(args.get("force", False)))
            return broker.release_lease(agent_ctx=agent_ctx, devid=dev, session_id=sid)
        if name == "bao_wait_voice_turn":
            try:
                raw_t = int(args.get("timeout_seconds", MAX_VOICE_WAIT_SECONDS))
            except (TypeError, ValueError) as exc:
                raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "timeout_seconds must be an integer") from exc
            return broker.wait_turn(
                agent_ctx=agent_ctx, session_id=sid, devid=opt_dev, timeout_seconds=max(1, min(MAX_VOICE_WAIT_SECONDS, raw_t)),
                auth_check_fn=lambda: runtime.agents.reload_auth_context(agent_ctx.cred_id),
            )
        turn_id, reply_text = str(args.get("turn_id") or "").strip(), str(args.get("text") or "").strip()
        if not turn_id or not reply_text:
            raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "turn_id and text are required")
        return broker.reply_turn(agent_ctx=agent_ctx, turn_id=turn_id, text=reply_text, play_url=args.get("play_url"), action=args.get("action"))

    return _runner


_TOOL_DISPATCH: dict[str, Callable[[Any, AgentAuthContext, Mapping[str, Any], str], dict[str, Any]]] = {
    "bao_list_devices": _handle_list_devices,
    "bao_get_device_settings": _handle_get_settings,
    "bao_update_device_settings": _handle_update_settings,
    "bao_manage_playlists": _handle_manage_playlists,
    "bao_control_playback": _handle_control_playback,
    "bao_manage_alarms": _handle_manage_alarms,
    "bao_tts_broadcast": _handle_tts_broadcast,
    "bao_search_youtube": _handle_search_youtube,
    "bao_add_playlist_track": _handle_add_playlist_track,
    "bao_acquire_voice_lease": _handle_voice_tool("bao_acquire_voice_lease"),
    "bao_release_voice_lease": _handle_voice_tool("bao_release_voice_lease"),
    "bao_wait_voice_turn": _handle_voice_tool("bao_wait_voice_turn"),
    "bao_reply_voice_turn": _handle_voice_tool("bao_reply_voice_turn"),
}


def call_tool(runtime: Any, agent_ctx: AgentAuthContext, *, session_id: str, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Execute one MCP tool call under live agent/device/scope authorization."""
    tool_name = str(name or "").strip()
    if (handler := _TOOL_DISPATCH.get(tool_name)) is None:
        raise McpRpcError(-32601, "MCP_TOOL_NOT_FOUND", f"unknown MCP tool: {tool_name!r}")
    try:
        return handler(runtime, agent_ctx, dict(arguments or {}), session_id)
    except McpRpcError:
        raise
    except PortalValidationError as exc:
        raise McpRpcError(-32602, exc.code, exc.message) from exc
    except PortalForbiddenError as exc:
        raise McpRpcError(-32003, "MCP_SCOPE_FORBIDDEN", exc.message, data={"code": exc.code}) from exc
    except PortalError as exc:
        code_map = {"VOICE_LEASE_CONFLICT": -32004, "VOICE_TURN_EXPIRED": -32005, "MCP_SCOPE_FORBIDDEN": -32003}
        rpc = int(getattr(exc, "rpc_code", code_map.get(exc.code, -32002)))
        raise McpRpcError(rpc, exc.code, exc.message, data={"code": exc.code, "http_status": exc.http_status}) from exc


__all__ = [
    "MAX_VOICE_WAIT_SECONDS", "McpRpcError", "ONBOARDING_SKILL_URI", "TOKENLESS_PLACEHOLDER",
    "assert_scope_and_device", "call_tool", "list_resources_catalog", "list_tools_catalog", "read_resource", "render_onboarding_skill_markdown",
]
