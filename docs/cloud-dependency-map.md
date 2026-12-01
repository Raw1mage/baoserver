# 小豹音箱雲端依賴地圖（recon 5.1）

資料來源：`work/recon/dependency-map.json`（由 `scripts/recon/build-map.sh` 產生，schema `DependencyEntry`）。本文只列主機名、路徑與欄位名稱，不含任何金鑰、token 或裝置識別值。

## 1. 結論

- 原廠 app 的整條語音鏈都依賴 `jp-*.ainirobot.com`（AWS 東京 203.0.113.112 / 203.0.113.111），這組主機已全部失效。路由器紀錄的 2434 次 TCP 443 連線全部沒有回應。
- 不帶 jp 的大陸正式站雖然在線，但原廠 app 導過去後 10 秒內拿不到任何回應，判定不可用（recon DD-10）。
- 環境在 APK 建置時就寫死為 jp-*，`kratosConfig.ini` 每次啟動都會被 APK 內建版本覆蓋，改設定無效（recon DD-9）。
- 原廠簽章不是 AOSP 公開測試金鑰，無法用公開金鑰簽出可直接覆蓋安裝的更新，Path A 不可行（firmware DD-4 的輸入，task 2.2，`work/apk/signer.json`）。
- 使用者回報音箱每次喚醒都說網路不可用，所以原本要你在場操作的觀察（task 2.3）已取消，改用靜態分析加模擬器（recon DD-8）。
- 因此要讓音箱恢復，必須在區網自建替代伺服器（cloud/server-replica），並用 DNS 把 jp-* 導到它；HTTPS 的端點還要讓音箱信任我們的 CA。

## 2. 統計

- 共 131 筆端點；另有 115 筆字串判定為雜訊（CA/OCSP/CRL 網址、ASN.1 token、範例網址如 `test.com`、`net.net`、`asn.com` 等）已排除，列在 map 的 `noise_filtered`。
- 信心度（DD-1，兩種以上獨立方法才算 confirmed）：confirmed 14、suspected 117。
- 建議：replicate 6、bypass 5、stub 1、drop 119。
- 證據方法共四種：static（反編譯與原生庫字串）、passive（實機 netwatch 與 logcat）、router（warroom conntrack）、dynamic（模擬器 mitmproxy）。
- 路由器資料截止：2026-11-30T11:53:05+08:00（共 3656 筆 flow）。poller 會跑到 2026-12-01 04:28:23 +08，之後重跑 `build-map.sh` 即可併入新資料。

## 3. 功能鏈：boot → online → wake → ASR → NLU → TTS → playback

| 環節 | 依賴端點 | 狀態 | 信心度 | 說明 |
|---|---|---|---|---|
| boot | 無（local） | — | — | 所有雲端主機都失效時，模擬器裡的 app 仍能開到 MainActivity（`work/emu/avd-20261130T030532Z/receipt.json`）。 |
| online | `jp-passport.ainirobot.com` `/oauth2/token`、`/ucenter/foundation/user` | dead | suspected（缺 passive/router/dynamic） | 登入與取得帳號資訊。冷開機時 app 沒有呼叫它，推測要先有成功的後端回應才會走到。 |
| online | `jp-passport.ainirobot.com:8888`（sauth） | dead | confirmed（static + router） | 路由器看到 27 次 8888 連線全部沒回應。 |
| online | `jp-xiaobaoapispeaker.ainirobot.com` `/SmartHome/checkBindMijia` | dead | confirmed（static + passive + dynamic） | 綁定狀態查詢。 |
| wake | 無遠端依賴（local） | — | — | 喚醒詞在裝置上偵測（`:asr`）。遠端只有喚醒模型更新與喚醒音檔上傳，兩者都可捨棄。實際喚醒流量從未觀察到。 |
| ASR | `jp-h2asr.ainirobot.com` `/streaming-asr` | dead | suspected（只有 static） | 主要的串流語音辨識。 |
| ASR | `ts.asr.ainirobot.com:8003`、Qnet 寫死 IP（203.0.113.131、203.0.113.132、203.0.113.133、203.0.113.134） | not-run | suspected | 原生庫 `libqnet-arm.so` 的私有協定，建議繞過。 |
| NLU | `jp-ovs.ainirobot.com` `/intent/invoke` | dead | confirmed（static + passive + dynamic） | 核心意圖理解。實機 10 分鐘內 60 次快照全停在 SYN_SENT，模擬器 14 次全部逾時。 |
| TTS | `jp-h2tts.ainirobot.com:8003` `/text2audio` | not-run（只解析得到 DNS，與 h2asr 同 IP） | suspected | 明文 HTTP。 |
| playback | 內容 CDN（qqmusic、xmcdn、`dlbcdn.ocm.ainirobot.com` 等） | 多數 not-run | suspected | 網址由 NLU 回應帶下來，沒有 NLU 就不會被呼叫。 |

## 4. 每項依賴的建議與導向方式

導向方式：`dns` 只需在區網 DNS 把名稱指到替代伺服器；`dns+ca` 還要讓音箱信任我們的 CA（Android 5.1 預設信任使用者 CA，模擬器 capture A 已驗證 HTTPS 攔截可行，沒有任何端點綁定憑證）；`apk-patch` 是寫死 IP 或原生協定，只能改 APK；`bypass` 是把整個客戶端模組換掉或關掉。

| 依賴 | 功能 | 建議 | 導向方式 | 難度（DD-7） | 理由 |
|---|---|---|---|---|---|
| `jp-ovs.ainirobot.com` `/intent/invoke` | NLU | replicate | dns+ca | easy | 核心意圖服務，沒有它整條語音鏈不通。 |
| `jp-passport.ainirobot.com`（含 `:8888`） | online | replicate | dns+ca | easy | OAuth2 登入；後續請求要帶它發的 token。 |
| `jp-xiaobaoapispeaker.ainirobot.com` | binding | replicate | dns+ca | easy | 綁定狀態查詢，回「已綁定」即可。 |
| `jp-h2asr.ainirobot.com` `/streaming-asr` | ASR | replicate | dns+ca | medium | 串流格式從未實際觀察到，需從 jadx 還原。 |
| `jp-h2tts.ainirobot.com:8003` `/text2audio` | TTS | replicate | dns | easy | 明文 HTTP，回音訊即可。 |
| `jp-api.update.ainirobot.com` `/check/*` | OTA | stub | dns | easy | 主機仍在線；改回「無更新」，避免原廠推送蓋掉修改版。 |
| Qnet 寫死 IP、`ts.asr.ainirobot.com:8003` | ASR（備援通道） | bypass | bypass | hard | 原生私有協定，不必複製；主通道走 h2asr。 |
| 大陸正式站 `ovs`、`passport`、`xiaobaoapispeaker`（不帶 jp） | — | drop | — | — | 原廠 app 用不了（recon DD-10）；release 版也不會選到（recon DD-9）。 |
| test/pre 環境主機 | — | drop | — | — | release 版不會選到（recon DD-9）。 |
| 小米推播（`xmpush`、`app.chat*`、47.241.x:5222） | push | drop | dns / apk-patch | infeasible | 推播只用於通知，不影響語音鏈；目前仍在線，可以不處理。 |
| 小米 IoT `ot.io.mi.com` UDP 8053 | iot | drop | dns | infeasible | 智慧家居控制，與語音鏈無關。 |
| 騰訊 TXDevice / 小微（34 筆寫死 IP） | binding | drop | apk-patch | infeasible | 需騰訊端的祕密；與主語音鏈無關。 |
| 百度定位、`pv.sohu.com`、`ip.chinaz.com` | location | drop | dns | easy | 定位與 IP 查詢，失敗不影響開機。 |
| Bugly、BI（`recv.bi`、`jp-recv.bi`）、log 上傳 S3 | telemetry | drop | dns | easy | 只是遙測，可導到黑洞。 |
| 海爾、美的、BroadLink 等家電 SDK | iot | drop | dns | — | 第三方家電控制，與語音鏈無關。 |
| 內容 CDN（qqmusic、xmcdn 等） | playback | drop（目前） | dns | — | 由 NLU 回應決定網址；替代 NLU 可以改回我們自己的音源。 |
| 喚醒音檔上傳 203.0.113.121:18003、寫死 IP 的 TTS 203.0.113.122 | wake / tts | drop | apk-patch | medium | 已失效且不是主要路徑。 |

逐筆的完整清單（含證據檔與行號）在 `work/recon/dependency-map.json` 的 `entries`。

## 5. 目前不知道的事

- 從來沒有觀察到真正的 ASR、NLU、TTS 回應。實機的後端已失效，模擬器也沒有接麥克風，所以喚醒之後的請求與回應內容全部只有靜態證據。
- `/intent/invoke` 只看到請求的大小與格式（`application/x-www-form-urlencoded`，約 0.9 到 1.2 KB），沒有看到伺服器回應。
- 登入（passport）在冷開機時沒有被呼叫，可能要先有成功的後端回應才會觸發，所以觸發順序仍未知。
- `jp-h2asr` 的串流分幀、音訊編碼與結束訊號都還沒確認。
- `jp-h2tts` 解析得到 DNS，但 8003 埠沒有測過。
- 47.241.x:5222 歸給小米推播，是依網段與埠號推斷，沒有名稱對應。
- 路由器資料只到 2026-11-30 11:53（+08），poller 結束後需要重跑一次。
- 失去 `www.baidu.com` 連線（app 用來判斷是否有網路）會不會讓 app 顯示離線，還沒驗證。

## 6. server-replica 接下來要弄清楚的事

1. `/intent/invoke`：請求欄位為 `text`、`intent`、`params`、`sid`、`sign`（`orion/kratos/business/net/c.java:12`）。回應對應 `IntentProtocol`（`orion/kratos/business/bean/IntentProtocol.java`），欄位包含 `code`、`intent`、`nluText`、`preSpeech`、`skillId`、`slots`、`data`、`display`、`card` 等。要從 jadx 還原各欄位的型別與 app 會讀哪些欄位，`sign` 的計算方式也要確認，判斷伺服器是否需要驗證它。
2. passport：`/oauth2/token`（`grant_type`、`code`、`client_id`、`client_secret`、`timestamp`、`redirect_uri`、`sign`）與 `/ucenter/foundation/user`（`access_token`、`client_id`、`timestamp`、`sign`），見 `orion/kratos/blades/sauth/a/a.java:14-18`。要還原 `AccessTokenResultBean`、`OpenIdResultBean` 的欄位，以及 `:8888` 的 sauth 呼叫（`orion/kratos/blades/sauth/a/b.java:13`）。
3. h2asr：`com/cm/speech/http/StreamingQnet.java`、`com/cm/speech/ASREngine.java`、`orion/kratos/blades/asr/orion/c.java`，要確認分幀、編碼與結果格式。
4. h2tts：`EnvironmentConfig.TtsConfig`（`EnvironmentConfig.java:147-148`）的參數與回傳音訊格式。
5. `/SmartHome/checkBindMijia` 與 OTA `/check/*`：query 欄位已知，需確認 app 接受的最小回應。
6. 替代伺服器做好之後，在模擬器用 `scripts/recon/emu-mitm.sh` 的同一套流程驗證，再考慮實機。
