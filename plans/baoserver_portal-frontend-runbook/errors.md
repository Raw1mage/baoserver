# Error & Outcome Codomain: XiaoBao Portal Frontend Runbook (Phase 2)

## Error Catalogue

| Code | HTTP / Layer | Trigger | Recovery / UI Behavior |
| --- | --- | --- | --- |
| `PORTAL_NOT_FOUND` | `404` (`views_shell.py`) | Request for non-allow-listed static asset or missing file | Return `404` JSON; never traverse outside `_STATIC_DIR` |
| `PORTAL_OWNER_REQUIRED` | `403` (`ytlite_routes.py`, `web_app.py`) | Non-owner accesses `/portal/admin`, `/portal/info?section=media`, or `/api/portal/admin/*` | Fail-closed `403` before any `302` or config read |
| `YTLITE_PERMISSION_DENIED` | `403` (`ytlite_routes.py`, `media_prefs_routes.py`) | Non-entitled member invokes YouTube search/resolve/preview | Fail-closed `403`; dock/media UI hides ytlite discovery |
| `PORTAL_AUTH_EXPIRED` | Client (`portal_common.js`) | `apiJson` receives `401` or `resp.redirected` / HTML login page | Surface non-blocking toast with `重新登入` action (`/portal/login`) |
| `PORTAL_GATEWAY_HTML` | Client (`portal_common.js`) | `apiJson` receives non-JSON HTML or `502`/`503`/`504` from reverse proxy | Surface retryable top-right toast (`重試`) without swallowing error |
| `PORTAL_DESTRUCTIVE_CANCELLED` | Client (`playback_studio.js`, `box_alarms.js`) | User cancels `confirmModal` before track/alarm `DELETE` | Abort `DELETE` request and keep row intact |
