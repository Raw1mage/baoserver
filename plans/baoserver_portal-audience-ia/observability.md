# Observability: baoserver_portal-audience-ia

## Events
- `portal.ia.owner_gate_blocked`: `{kind, user_id, role, path}` when a non-owner requests `/portal/info?section=media`, `/portal/ytlite`, or `/portal/users`.
- `portal.media.entitlement_blocked`: `{kind, user_id, path}` when a non-entitled member calls live YouTube channel search/resolve/preview.

## Metrics
- `portal_header_height_px`: Must remain `<= 64` px on mobile (`390x844`) and desktop (`1280x800`).
- `portal_overflow_x_px`: Must remain `0` across all three audience sections.
- `portal_static_asset_version`: Single synchronized `?v=` token across `views_shell.py` and `app.js`.
