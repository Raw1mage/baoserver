# Observability: baoserver_portal-audience-ia

## Events
- `portal.ia.owner_gate_blocked`: `{kind, user_id, role, path}` when a non-owner requests `/portal/admin`, `/portal/users`, `/portal/ytlite`, or `/portal/info?section=media`.
- `portal.media.entitlement_blocked`: `{kind, user_id, path}` when a non-entitled member calls live YouTube channel search/resolve/preview or playlist/queue APIs.

## Metrics
- `portal_header_height_px`: Must remain `<= 64` px on mobile (`390x844`, `375x667`) and desktop (`1280x800`).
- `portal_top_chrome_height_px`: `.portal-topbar` + collapsed `#global-playback-dock` MUST remain `<= 140` px on mobile (`390x844`, `375x667`).
- `portal_overflow_x_px`: Must remain `0` across all 7 canonical pages and tab switches.
- `portal_static_asset_version`: Synchronized `?v=33` across `views_shell.py` and `app.js`.
