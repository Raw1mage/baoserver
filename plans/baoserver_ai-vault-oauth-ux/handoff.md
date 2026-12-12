# Handoff: AI Vault <=3-Field Separated UI & Vertex AI Google OAuth

## Execution Contract

- **Plan Package**: `plans/baoserver_ai-vault-oauth-ux/` (target state: `planned`)
- **IDEF0 / GRAFCET**: [idef0.json](idef0.json), [idef0.A0.svg](idef0.A0.svg), [grafcet.json](grafcet.json), [grafcet.svg](grafcet.svg), [grafcet.S1.svg](grafcet.S1.svg)
- **Milestones**:
  - **M1**: Backend `[portal.google_oauth]` config, SQLite v14 `oauth_states` migration, `vertex_oauth` vault + OAuth endpoints, LLM/TTS execution + cache key isolation, and unit tests.
  - **M2**: Separated `<= 3` field per-pipeline UI (`settings_page.py`, `credentials.js`, `settings_ctrl.js`, `style_base.css`), in-place `編輯` UI for all slots, test lock updates, and Playwright/CDP visual QA (`390x844` & `1280x800`).
  - **M3**: Operator GCP OAuth Client setup on CT 510 (`/etc/baoserver/google-oauth-client-secret` + `baoserver.toml`), deploy, live OAuth verification, and closure of `issues/BR_20261212_visual_feedback.md`.

## Required Reads

- `plans/baoserver_ai-vault-oauth-ux/design.md`
- `plans/baoserver_ai-vault-oauth-ux/tasks.md`
- `plans/baoserver_ai-vault-oauth-ux/errors.md`
- `issues/BR_20261212_visual_feedback.md`
- `baoserver/portal/crypto.py`, `baoserver/portal/vault_types.py`, `baoserver/portal/credentials_routes.py`
- `baoserver/portal/settings_page.py`, `baoserver/portal/static/credentials.js`

## Stop Gates In Force

1. **Multi-tenant zero-leak**: Never embed user OAuth tokens or secrets in host defaults; enforce `user_id` ownership on `oauth_states` and `user_credentials`.
2. **Fail-closed OAuth & refresh**: Unconfigured `[portal.google_oauth]` returns `OAUTH_NOT_CONFIGURED` (503); `invalid_grant` raises `OAUTH_TOKEN_REVOKED` (401) with zero silent fallback.
3. **UI Field Budget & CSP**: Each primary pipeline tab MUST expose `<= 3` visible inputs; zero inline `style=` or `innerHTML`; `overflowX === 0` at `390x844` and `1280x800`.
4. **No secret in git**: `client_secret_file` lives at `/etc/baoserver/google-oauth-client-secret` (`0640`) on CT 510 only.

## Execution-Ready Checklist

- [x] IDEF0 (`A0`) and GRAFCET (`G0` / `S1`) validated and rendered via drawmiat
- [x] `proposal.md`, `spec.md`, `design.md`, `tasks.md`, `data-schema.json`, `errors.md`, `observability.md`, `sequence.json`, `test-vectors.json`, `handoff.md` authored with zero placeholders
- [ ] M1 Backend OAuth + Vault + LLM/TTS + unit tests implemented & passing
- [ ] M2 Portal separated UI + in-place edit + Playwright/CDP QA passing
- [ ] M3 CT 510 GCP OAuth configured, deployed, live-verified, and BR closed

## M3 operator steps

### 1. GCP Console 操作清單（使用者執行，繁體中文）

1. **選擇／確認 GCP 專案與啟用 Vertex AI API**
   - 登入 [Google Cloud Console](https://console.cloud.google.com/)，選擇要作為 OAuth 用戶端所屬的 GCP 專案（並確認您欲於 Portal 綁定的目標 `GCP Project ID` 皆已啟用計費）。
   - 前往 **APIs & Services → Library**，搜尋並啟用 **Vertex AI API**（`aiplatform.googleapis.com`）。~~若使用者於 Portal 輸入不同的目標 `GCP Project ID`~~（已由 2026-12-12 修訂取代：Portal 不再要求事先輸入專案，授權後由使用者從清單選定，見 design DD-6）。使用者最終選定的專案亦須啟用 `aiplatform.googleapis.com`，並須於 `Project-Raw` 另外啟用 `cloudresourcemanager.googleapis.com`（任務 M3-3，尚未實測）。

2. **設定 OAuth 同意畫面（OAuth consent screen / Google Auth Platform）**
   - 前往 **Google Auth Platform → Branding / Audience**（或舊版 **APIs & Services → OAuth consent screen**）。
   - **User Type**：若使用一般 Gmail 或跨網域 Google 帳號，選 **External**（測試階段 `Testing` 需於 **Audience → Test users** 加入授權測試的 Google 帳號信箱；若為單一 Google Workspace 組織內部使用可選 **Internal**）。
   - **Scopes（權限範圍）**：必須與 `baoserver/core/config_schema.py:215-219` `DEFAULT_GOOGLE_OAUTH_SCOPES` 完全一致：
     - `https://www.googleapis.com/auth/cloud-platform`
     - `openid`
     - `email`

3. **建立 Web OAuth 2.0 用戶端（Client ID / Client Secret）**
   - 前往 **Google Auth Platform → Clients → Create client**（或 **Credentials → Create Credentials → OAuth client ID**）。
   - **Application type**：選擇 **Web application**。
   - **Authorized redirect URIs**：填入與 `baoserver/portal/oauth_routes.py:48` 完全相符的回呼網址：
     - `https://baoserver.example.com/api/portal/oauth/google/callback`
   - 建立後記錄 **Client ID**（`<YOUR_CLIENT_ID>.apps.googleusercontent.com`）並複製 **Client secret**（`GOCSPX-...`；或下載 JSON 後僅取出 `web.client_secret` 欄位字串）。

4. **將 Client Secret 交付至 CT 510（`192.168.50.12`）**
   - **重要格式提醒**：`load_google_client_secret()`（`baoserver/portal/oauth_google.py:112-113`）會直接以 `f.read().strip()` 讀取檔案全文作為 `client_secret` 字串，**並非**解析整份 Google 下載的 `.json` 檔。請**只將純字串密鑰**（`GOCSPX-...`，單行無多餘 JSON 包裝）寫入目標檔案。
   - 目標路徑與權限（依 `deploy/lxc/README.md:20-24`、`deploy/systemd/baoserver.service:8-9` 服務帳號為 `User=baoserver`、`Group=baoserver`，以及 `baoserver/core/config_secrets.py:56-73` 禁止 world-readable；註：本次預檢因本機無 CT 510 SSH 金鑰，尚未於線上主機實測 `systemctl show`）：
     - 路徑：`/etc/baoserver/google-oauth-client-secret`
     - 權限：`0640`
     - 擁有者／群組：`root:baoserver`

5. **於 `/etc/baoserver/baoserver.toml` 新增 `[portal.google_oauth]` 設定區塊**
   - 依 `baoserver/core/config_schema.py:222-228` 與 `baoserver/core/config_loader.py:260-278`，在既有的 `[portal]` 區段下方加入（切勿將實際 `client_id` 或密鑰提交至 git）：

```toml
[portal.google_oauth]
enabled = true
client_id = "<YOUR_CLIENT_ID>.apps.googleusercontent.com"
client_secret_file = "/etc/baoserver/google-oauth-client-secret"
redirect_uri = "https://baoserver.example.com/api/portal/oauth/google/callback"
scopes = [
  "https://www.googleapis.com/auth/cloud-platform",
  "openid",
  "email",
]
```

### 2. CT 510 部署與回滾計畫（僅規劃，尚未執行）

1. **Sanctioned Deploy 前置封裝（依 `deploy/lxc/README.md:9-12,31-36` 與 `work/baoserver/DEPLOY-ct510-ce30a3c/receipt.json`）**
   - 本機以 `0f136c5` 打包純淨程式碼（不含 `work/` 與任何密鑰）：
     - `mkdir -p "$XDG_CACHE_HOME/scratch/deploy-0f136c5" && chmod 700 "$XDG_CACHE_HOME/scratch/deploy-0f136c5"`
     - `git archive --format=tar.gz -o "$XDG_CACHE_HOME/scratch/deploy-0f136c5/baoserver-0f136c5.tar.gz" 0f136c5 baoserver/`
     - 執行 `scripts/replica/leak_guard.py` 確認零密鑰外洩。

2. **重啟前備份（CT 510 上執行；嚴禁直接 `cp` 正在使用的 WAL SQLite 檔）**
   - 以 `sqlite3` `.backup` 備份線上 Portal DB 並驗證一致性：
     - `sqlite3 /srv/baoserver/state/portal.db ".backup '/opt/baoserver/portal.db.pre-0f136c5'"`
     - `chmod 0600 /opt/baoserver/portal.db.pre-0f136c5 && chown root:root /opt/baoserver/portal.db.pre-0f136c5`
     - `sqlite3 /opt/baoserver/portal.db.pre-0f136c5 "PRAGMA integrity_check;"`（預期 `ok`）
     - `sqlite3 /opt/baoserver/portal.db.pre-0f136c5 "SELECT max(version) FROM schema_migrations;"` 與匯出 `(id, llm_slot_id, tts_slot_id)` 排序雜湊供升級後比對。
   - 備份現行程式碼目錄：
     - `cp -a /opt/baoserver/baoserver /opt/baoserver/baoserver.pre-0f136c5`

3. **套用新版程式碼並重啟服務**
   - 保留 `/etc/baoserver/baoserver.toml`、`/etc/systemd/system/baoserver.service`、`/srv/baoserver/state/portal.db`、`/srv/baoserver/shared-media`、`/opt/baoserver/vendor/ytlite`。
   - 將 `baoserver-0f136c5.tar.gz` 解壓覆蓋至 `/opt/baoserver/`（確認 `/opt/baoserver/baoserver` SHA-256 與 `0f136c5` 一致）。
   - 確認 `/etc/baoserver/google-oauth-client-secret`（`0640 root:baoserver`）與 `[portal.google_oauth]` 已就緒後執行：
     - `systemctl restart baoserver`
     - `systemctl status baoserver --no-pager`

4. **部署後驗證（Post-Deploy Checks）**
   - 本機健康檢查：`curl -sf http://127.0.0.1:8121/healthz` 與 `curl -sf http://127.0.0.1:8121/readyz` 回傳 HTTP `200`。
   - OAuth 設定檢查（以已登入 Portal session cookie 呼叫）：
     - `GET https://baoserver.example.com/api/portal/oauth/google/status` 預期回傳 `{"ok": true, "configured": true, "redirect_uri": "https://baoserver.example.com/api/portal/oauth/google/callback", "reason": ""}`。
   - SQLite v14 遷移與槽位綁定不變性檢查（對唯讀備份檔執行）：
     - `SELECT max(version) FROM schema_migrations;` == `14`
     - `PRAGMA foreign_key_check;` 無違規
     - `device_settings` 非空 `llm_slot_id` / `tts_slot_id` 筆數與排序雜湊與升級前完全一致。
   - 端對端人工／Playwright 驗證：於 `/portal/settings?section=ai` 完成 Google OAuth 連結、`編輯` 原地修改與雙視口視覺檢查，並關閉 `issues/BR_20261212_visual_feedback.md`。

5. **回滾計畫（Rollback）**
   - 停止服務：`systemctl stop baoserver`
   - 還原上版程式碼（`ce30a3c`）：`rm -rf /opt/baoserver/baoserver && mv /opt/baoserver/baoserver.pre-0f136c5 /opt/baoserver/baoserver`
   - 還原資料庫（若已升至 v14 需回退）：移除 `/srv/baoserver/state/portal.db-wal` 與 `-shm`（若有），以 `/opt/baoserver/portal.db.pre-0f136c5` 覆蓋 `/srv/baoserver/state/portal.db` 並恢復 `0640 baoserver:baoserver` 權限。
   - 視需要將 `[portal.google_oauth].enabled` 改為 `false` 或暫時移除後重啟：`systemctl start baoserver`，確認 `http://127.0.0.1:8121/readyz` 回傳 `200`。

### 3. M3 dry-run result (2026-12-12)

- **來源複本驗證**：`portal.db.copy`（`475136` bytes）`sha256` = `ab45944046ede0577bc7a92e1863e71b493a504dd4b8a87f0f276daa95cf554d`（遷移前後皆未變動）。
- **v14 遷移結果（`PortalDatabase` + `run_migrations` @ `0f136c5`）**：
  - `run_migrations()` 回傳 `14`，`PRAGMA foreign_keys` = `1`，`PRAGMA integrity_check` = `[('ok',)]`，`oauth_states` 資料表存在，`INSERT ... 'vertex_oauth'` 交易內驗證通過並已 `ROLLBACK`。
- **遷移前後比對（`device_settings` 排序 `(devid, llm_slot_id, tts_slot_id)`）**：
  - **Before (v13)**：`line_count=1`、`sha256=c5ea64fa301034ea6042f9f3c77e8e0ee808a7f5395219d673f73e9005547e54`、`schema_max_version=13`、`user_credentials_count=1`、`[('a0bf***', 'cmsgw_relay')]`、`foreign_key_check=[]`。
  - **After (v14)**：`line_count=1`、`sha256=c5ea64fa301034ea6042f9f3c77e8e0ee808a7f5395219d673f73e9005547e54`、`schema_max_version=14`、`user_credentials_count=1`、`[('a0bf***', 'cmsgw_relay')]`、`foreign_key_check=[]`。
- **未測項目**：`CredentialVault` 既有憑證解密驗證（`NOT MEASURED`，因本機未持有 CT 510 `master_key_file`）。
- **清理驗證**：已刪除暫存目錄 `/home/user/.cache/scratch/ai-vault-m3/`（`ls` 確認 `No such file or directory`）。

### 4. GCP OAuth client created (2026-12-12)

- **Project**: `Project-Raw` (`gen-lang-client-0547623915`), user ruling 2026-12-12. Vertex AI API (`aiplatform.googleapis.com`) already enabled. Consent screen: External, In production, authorized domain `example.com` already present, 8 / 100 user cap.
- **Client**: name `baoserver.example.com`, type Web application, redirect URI `https://baoserver.example.com/api/portal/oauth/google/callback`, created 2026-12-12 14:37:36 GMT+8.
- **Client ID** (public): `134400565981-ua2dsqojqtatp4ho272obqjaaiqgr63a.apps.googleusercontent.com`
- **Client secret**: captured from the creation dialog straight to `/home/user/.cache/scratch/baoserver-google-oauth-client-secret` (mode `0600`, 35 bytes, prefix `GOCSPX-`, no trailing newline, sha256 `48113212d2d70d8ec7e634b7c2de719a581e25c9db156ef2b549d349cdd1d5bc`). Never printed. Dialog closed afterwards, so this file is the only copy; delete it after it is installed on CT 510 and the sha256 matches there.
- **Not done**: `cloud-platform` scope not declared under Data Access; users will see the unverified-app warning at consent. Confirm at live verification.
