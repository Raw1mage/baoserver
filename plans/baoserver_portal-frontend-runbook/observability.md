# Observability: XiaoBao Portal Frontend Runbook Compliance (Phase 2)

## Events
- `PORTAL_AUTH_EXPIRED` / `PORTAL_GATEWAY_HTML`: Emitted in client `apiJson` and surfaced via `#portal-toast-stack` with retry / re-login action.
- `PORTAL_STATIC_NOT_MODIFIED`: `304 Not Modified` emitted by `serve_portal_static()` when `If-None-Match` matches `sha256[:12]` ETag under `Cache-Control: no-cache`.

## Metrics
- **Asset Cache & Manifest**: `Cache-Control: no-cache` + `ETag` on `/portal/static/*` and `v=<sha12>` across all SSR HTML links and `meta[name="portal-asset-manifest"]`.
- **CDP Gate Metrics**: `headerH <= 64`, `topChromeH <= 140`, `overflowX === 0`, touch targets `>= 44px` (`>= 52px` primary controls), and zero console/network errors across `390x844@3`, `375x667@2`, `820x1180`, `1280x800`, and `1440x900` in both `light` and `dark` themes.
