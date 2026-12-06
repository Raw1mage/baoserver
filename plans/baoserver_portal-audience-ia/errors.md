# Error & Outcome Codomain: baoserver_portal-audience-ia

## Error Catalogue
- `PORTAL_OWNER_REQUIRED`: Non-owner member attempted to access `/portal/users`, `/portal/ytlite`, `/portal/info?section=media`, or admin APIs (`403`).
- `YTLITE_PERMISSION_DENIED`: Non-entitled member attempted to invoke live YouTube channel search/resolve/preview (`403`).
- `PORTAL_NOT_FOUND`: Unknown route or static asset not in `_ALLOWED_STATIC` (`404`).

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| views_shell | shell_rendered | ok | 3-audience sidebar and CSP shell rendered | baoserver/portal/views_shell.py |
| views_shell | PORTAL_NOT_FOUND | failed | Unlisted static asset requested | baoserver/portal/views_shell.py |
| views_shell | n/a (anonymous_topbar) | empty | Unauthenticated pages render minimal topbar without sidebar | baoserver/portal/views_shell.py |
| views_shell | n/a (always_renders) | not-run | Shell renderer always executes for HTML responses | baoserver/portal/views_shell.py |
| views_shell | n/a (sync_string_builder) | indeterminate | Pure synchronous HTML builder never indeterminate | baoserver/portal/views_shell.py |
| media_prefs_routes | channel_resolved | ok | Entitled user searched, resolved, or previewed channel | baoserver/portal/media_prefs_routes.py |
| media_prefs_routes | YTLITE_PERMISSION_DENIED | failed | Non-entitled member denied live YouTube channel search/resolve/preview | baoserver/portal/media_prefs_routes.py |
| media_prefs_routes | channels_empty | empty | User has no saved favorite channels yet | baoserver/portal/media_prefs_routes.py |
| media_prefs_routes | n/a (route_matched) | not-run | Route handler runs only when path matches /api/portal/media/* | baoserver/portal/media_prefs_routes.py |
| media_prefs_routes | n/a (sync_json_handler) | indeterminate | Request returns deterministic JSON status or error | baoserver/portal/media_prefs_routes.py |
| info_page | info_rendered | ok | Read-only system info page rendered with user or owner scope | baoserver/portal/info_page.py |
| info_page | PORTAL_OWNER_REQUIRED | failed | Non-owner requested /portal/info?section=media | baoserver/portal/info_page.py |
| info_page | no_devices_bound | empty | User has zero paired speakers on /portal/info#devices | baoserver/portal/info_page.py |
| info_page | n/a (ssr_route_dispatched) | not-run | SSR builder runs only on authenticated GET /portal/info | baoserver/portal/info_page.py |
| info_page | n/a (sync_ssr_builder) | indeterminate | Synchronous SSR builder is deterministic | baoserver/portal/info_page.py |
