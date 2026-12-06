# Error & Outcome Codomain: baoserver_portal-audience-ia

## Error Catalogue
- `PORTAL_OWNER_REQUIRED`: Non-owner member attempted to access `/portal/admin`, `/portal/users`, `/portal/ytlite`, `/portal/info?section=media`, or admin APIs (`403`).
- `YTLITE_PERMISSION_DENIED`: Non-entitled member attempted to invoke YouTube queue/cast or live channel search/resolve/preview (`403`).
- `PORTAL_NOT_FOUND`: Unknown route or static asset not in `_ALLOWED_STATIC` (`404`).

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| views_shell | shell_rendered | ok | 2-group 7-item sidebar and top #global-playback-dock rendered | baoserver/portal/views_shell.py |
| views_shell | PORTAL_NOT_FOUND | failed | Unlisted static asset requested | baoserver/portal/views_shell.py |
| views_shell | n/a (anonymous_topbar) | empty | Unauthenticated pages render minimal topbar without dock or sidebar | baoserver/portal/views_shell.py |
| views_shell | n/a (always_renders) | not-run | Shell renderer always executes for HTML responses | baoserver/portal/views_shell.py |
| views_shell | n/a (sync_string_builder) | indeterminate | Synchronous HTML builder never indeterminate | baoserver/portal/views_shell.py |
| global_playback_dock | dock_synced | ok | Top dock synced target speaker state, queue, or TTS broadcast | baoserver/portal/static/global_playback_dock.js |
| global_playback_dock | dock_action_failed | failed | MQTT/queue/TTS API returned non-2xx error surfaced in dock banner | baoserver/portal/static/global_playback_dock.js |
| global_playback_dock | no_bound_speaker | empty | User has zero bound speakers; dock shows onboarding hint | baoserver/portal/static/global_playback_dock.js |
| global_playback_dock | dock_skipped_unauth | not-run | Dock initializer returns early when #global-playback-dock absent | baoserver/portal/static/global_playback_dock.js |
| global_playback_dock | n/a (event_driven_sse) | indeterminate | SSE/DOM events settle deterministically to state or error | baoserver/portal/static/global_playback_dock.js |
| web_app | route_dispatched | ok | Canonical route or owner-verified 302 redirect served | baoserver/portal/web_app.py |
| web_app | PORTAL_OWNER_REQUIRED | failed | Non-owner denied /portal/admin, /portal/users, /portal/ytlite, or /portal/info?section=media | baoserver/portal/web_app.py |
| web_app | n/a (always_returns_resp) | empty | HTTP dispatcher always returns a status response | baoserver/portal/web_app.py |
| web_app | n/a (entry_router) | not-run | Dispatcher runs on every incoming HTTP request | baoserver/portal/web_app.py |
| web_app | n/a (sync_dispatch) | indeterminate | Synchronous router dispatch never indeterminate | baoserver/portal/web_app.py |
