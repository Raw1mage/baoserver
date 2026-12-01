# Feature matrix: restoring the stock voice features on baoserver

> Design only (wo F1-native-feature-matrix, 2026-12-01). No code, no device writes. Paths in citations are relative to `work/apk/jadx/sources/`. Evidence marks: **static** (read in jadx), **emu** (emulator-verified), **live** (on the real speaker), **UNVERIFIED** (inferred, not read or run).
>
> Companion docs: `design.md` (carriers §5, §7; deadline §4), `tasks.md` (phases), `docs/reverse-engineering/nlu-intent-dispatch.md` (registry, fallback chain).

## 1. Device carriers (what the stock app can execute)

| Carrier | Shape | Evidence |
|---|---|---|
| C-CMD command registry | Any domain **except** `bluetooth`/`eq_skill`/`smart_home`; `intent` looked up alone in `ah.java` (`orion/kratos/blades/h.java:124-128`). Use `domain=general_command`. Volume, BT, transport, sleep, power | static (`orion/kratos/blades/command/ah.java:45-95`); live for `set_command` only (P0 volume run, `docs/reverse-engineering/h2asr.md:74`) |
| C-SCHED schedule providers | Exact `(domain,intent)`: `alarm.set_alarm/cancel_alarm/delete_alarm`, `reminder.set/cancel/delete/view/getup_reminder`, `timer.set_timer/get_timer_time/cancel_timer`, `alarm_play.*` (`orion/kratos/blades/h.java:33-53`). Sessions parse `slots` + `data` (`orion/kratos/blades/schedule/e/a.java:33,91-98`; `e/c.java:33,84-92`; `e/d.java:59-65`). Reminder reads `OriginalSlots.getFormatTime()` from `slots` and an id from `data` (`e/c.java:103,128-130`). Fires through `AlarmManager.setAlarmClock/setExact` (`orion/kratos/schedule/c.java:26,55-78`), persisted in a local SQLite helper (`orion/kratos/schedule/a/a.java`) | static for the dispatch and the store; **UNVERIFIED** slot JSON (`OriginalSlots`, `AlarmBean` field names, `DateBean`) and the `data` id round-trip with the server |
| C-TEXT text fallback | Unregistered domain/intent, `answer.type` contains `T`, `answer.text` → `ContentHelper.hasTextPlay` (`orion/kratos/blades/content/utils/ContentHelper.java:470-472`). ≤ 6144 GBK bytes, at least one CJK/alnum char | static; **UNVERIFIED live** (P1 acceptance) |
| C-WEATHER | `weather.get_weather` + `T` speaks `answer.text` (`orion/kratos/blades/schedule/c/c.java:129-141`; extra report hook `orion/kratos/blades/f.java:52-53`) | static |
| C-AUDIO content player | `answer.type` contains `A` and non-empty `answer.audio` → `content.start_content` → `MediaPlayer` in `:media` (`ContentHelper.java:113-123`). Host `dlbcdn.ocm.ainirobot.com` or URL containing `ainirobot` → `audio_type` 18, else 0 (`orion/kratos/business/bean/AnswerBean.java:183-210`). Media domains `music`, `fm`, `news`, `nature_sound`, `children_song` (`orion/kratos/blades/content/utils/a.java:108`; `content/d/a/a.java:513`) | static; emu for a `/ainirobot/` LAN URL (M1-b, `docs/reverse-engineering/endpoint-inventory.md:20`); **UNVERIFIED** on the real speaker and for `audio_type` 0 |
| C-SMARTHOME | `smart_home.{open,stop,close,smart_home_up/down/set/max/min_command}` registered by the smarthome module (`com/cmrobot/assistant/smarthome/c/f.java:88-91`), plus IR learning `smart_home.irstudy/irstudy_cancel` (`c/b.java:26-27`). Skill SDKs present: `broadlink`, `miot`, `haier`, `kookong` (`com/cmrobot/assistant/smarthome/skills/`). Device binding comes from the vendor cloud | static; **UNVERIFIED** whether the local SDKs work without the vendor cloud |
| C-MULTITURN | `single_round_end_flag` is parsed only (`com/cm/speech/http/Result.java:104,310`); no consumer re-opens the mic | static; **UNVERIFIED** live (P3 task 3.5) |

Not found in this build (grep over `work/apk/jadx/sources`, 0 hits): `kkbox`, `orvibo`, `lifesmart`, any find-phone intent (`find_phone`, `找手机`). These features were cloud-side or in a different firmware; nothing on the device carries them.

## 2. Feature matrix

Columns: **Carrier** (§1) and whether execution is device-local or pure speak/play; **Server work** (what baoserver returns, data source); **Deps** (D-T free-form `T` live, D-A type `A` LAN URL live, D-MT multi-turn, D-FT `final_time_out` 12 s, secret file under `/etc/baoserver/`); **Effort** S/M/L; **Wave**.

### 2.1 Media

| # | Feature | Carrier / local? | Server work + source | Deps | Effort | Wave | Evidence |
|---|---|---|---|---|---|---|---|
| M1 | Online music by artist/song/genre (TW stock: KKBOX) | C-AUDIO, play on device | **KKBOX not restorable**: licensed per-account vendor cloud, no client code in this build. Substitute: user's own LAN library (`/srv/baoserver/media/music/`, index by tags) → `domain=music`, `answer.type=A`, `audio=http://192.168.50.12/ainirobot/…` | D-A; index of tags | M | W3 | static (C-AUDIO); KKBOX absent (grep 0) |
| M2 | Radio / net radio | C-AUDIO (`domain=fm`) | Curated list of streams the user is licensed to relay (public broadcasters' official streams). **UNVERIFIED** whether `MediaPlayer` on Android 5.1 plays HLS/AAC/MP3 live streams; a server-side relay to MP3-over-HTTP under `/ainirobot/` may be needed | D-A, stream format probe | M | W3 | static carrier; stream playback UNVERIFIED |
| M3 | Audiobooks / crosstalk / white noise / children stories / songs / poems | C-AUDIO (`children_song`, `nature_sound`, `content`) | LAN library folders per category; white noise as local loops. Poems can also be C-TEXT (LLM recites) | D-A (D-T for poems) | M | W3 | static |
| M4 | Bluetooth speaker mode 「打開藍牙」 | C-CMD `general_command.open_command` / `close_command` / `connect_command` (`ah.java:56-59`), device-local A2DP sink, discoverable 60 s (`com/cmcm/xiaobao/speaker/hardware/bluetooth/d.java:397-408`) | Rules mapping only, no data source | none | S | W1 | static; slot shape for BT commands UNVERIFIED (none expected) |
| M5 | Transport: stop/pause/resume/next/previous | C-CMD `stop`/`pause`/`play`/`next`/`previous` (`ah.java:46-55,68-75`), device-local | Rules. `next` may call `/intent/invoke` for the next item (`nlu-intent-dispatch.md` §4.2) → baoserver must answer it from the W3 playlist | none (next needs W3) | S | W1 | static |

### 2.2 Productivity

| # | Feature | Carrier / local? | Server work + source | Deps | Effort | Wave | Evidence |
|---|---|---|---|---|---|---|---|
| P1 | One-shot / repeating alarm | C-SCHED `alarm.set_alarm`, device-local `AlarmManager` + SQLite | Parse time/repeat from the transcript (rules first, LLM fallback in W2) → `OriginalSlots`/`AlarmBean`-shaped `slots` + `data` id. Answer the follow-up `/intent/invoke` report calls with `code:"200"` | slot schema (static read of `OriginalSlots`, `AlarmBean`, `DateBean` before coding) | M | W1 | static; slot JSON UNVERIFIED |
| P2 | Countdown timer | C-SCHED `timer.set_timer/get_timer_time/cancel_timer` (`orion/kratos/blades/h.java:51-53`) | Duration parser → slots | as P1 | S–M | W1 | static |
| P3 | Calendar / memo reminder | C-SCHED `reminder.set_reminder` (`e/c.java:84-103`), reminder text in `AlarmBean.mReminderText` | Parse time + memo text | as P1 | M | W1 | static |
| P4 | 「找手機」 ring the bound phone | none on device (grep 0) | Needs a phone-side channel: e.g. a push to the user's phone (ntfy/Pushover/LINE Notify successor/Home Assistant companion app). Speaker only speaks a confirmation (C-TEXT) | D-T; phone app + secret | M | W4 | not in build |

### 2.3 Information

| # | Feature | Carrier / local? | Server work + source | Deps | Effort | Wave | Evidence |
|---|---|---|---|---|---|---|---|
| I1 | Time / date query | C-TEXT, speak only | Server clock (CT 510, NTP), rules template, no LLM | D-T | S | W1 (after P1 acceptance proves D-T) | static |
| I2 | Weather now + forecast, any city | C-WEATHER (`weather.get_weather`) or C-TEXT | `get_weather` tool (tasks 3.2); source options: CWA open data (Taiwan, free key), Open-Meteo (no key, global). Key in `/etc/baoserver/weather.key` | D-T | S–M | W2 | static |
| I3 | News summary by category | C-TEXT (spoken digest); `domain=news` audio is possible but needs TTS-to-file | RSS from public outlets + LLM summary (Vertex Gemini). Copyright: speak short summaries with source name, no full articles | D-T, D-FT (LLM latency) | M | W2 | static |
| I4 | Tools: zh-en translation, arithmetic, exchange rate, stocks, horoscope, parcel tracking | C-TEXT | Translation/arithmetic/horoscope: LLM only. Exchange rate: Bank of Taiwan public rate table or LLM tool on a public FX API. Stocks: TWSE open API (delayed quotes). Parcel: no stable free API across carriers → UNVERIFIED, likely LLM says "not supported" | D-T, D-FT | M (per tool S) | W2 | design-only |
| I5 | Encyclopedia Q&A | C-TEXT | Vertex Gemini (`llm_direct`, P3); optional grounding | D-T, D-FT | S | W2 | static carrier |

### 2.4 Smart home

| # | Feature | Carrier / local? | Server work + source | Deps | Effort | Wave | Evidence |
|---|---|---|---|---|---|---|---|
| H1 | Mi Home | C-SMARTHOME exists (`skills/miot`), but device list and tokens came from the vendor cloud | Preferred: server-side control through a LAN Home Assistant (REST, long-lived token in `/etc/baoserver/ha.token`); speaker only speaks the result via C-TEXT. Reviving on-device `miot` needs the vendor cloud binding → not restorable | D-T; HA on LAN | L | W4 | static (SDK present); cloud dependency UNVERIFIED |
| H2 | BroadLink (IR/RF) | C-SMARTHOME `skills/broadlink`, `irstudy` | Same: Home Assistant `broadlink` integration, or python-broadlink on CT 510 | D-T; device on LAN | L | W4 | static |
| H3 | ORVIBO | none in build (grep 0) | Only via Home Assistant if a supported integration exists for the user's devices; else not restorable | HA | L | W4 | not in build |
| H4 | LifeSmart | none in build (grep 0) | Same as H3 (HA LifeSmart integration, cloud-backed) | HA + vendor account | L | W4 | not in build |

### 2.5 Chat and games

| # | Feature | Carrier / local? | Server work + source | Deps | Effort | Wave | Evidence |
|---|---|---|---|---|---|---|---|
| C1 | Multi-turn small talk | C-TEXT | `llm_direct` with session context (design §9); follow-up needs a new wake word unless `single_round_end_flag=0` works | D-T, D-MT, D-FT | S (once P3) | W2 | static; D-MT UNVERIFIED |
| C2 | Jokes, tongue twisters | C-TEXT | LLM, or a small local list (no latency risk) | D-T | S | W2 | static |
| C3 | Voice games: 成語接龍, riddles, quizzes | C-TEXT, game state on the server | LLM + server-side game state keyed by device session; every move needs a wake word unless D-MT holds, which makes games clumsy | D-T, D-MT | M | W2 (state) | D-MT UNVERIFIED |

## 3. Waves

Every wave needs real STT (P1). Rules run before the agent; no LLM in W1.

| Wave | Features | Gate before coding | Adjustments to the dispatch proposal | First live probe (utterance → expected device effect) |
|---|---|---|---|---|
| W1a device commands | M4, M5, volume family (`up/down/max/min/mute/unmute/ask_volume`) | none beyond P1 | as proposed | 「把音量調大」→ STREAM_MUSIC +1 and local confirmation; then 「打開藍牙」→ speaker discoverable as `小豹AI音箱-2657` for 60 s |
| W1b schedule | P1, P2, P3 | static read of `OriginalSlots`, `AlarmBean`, `DateBean`, `ReminderSetData` field names; one emulator round-trip of `timer.set_timer` | **split from W1a**: slot JSON is UNVERIFIED, so it is M effort, not a fixed rule | 「一分鐘後提醒我」/「計時一分鐘」→ alarm sound fires after 60 s with the screen-less ring, and `dumpsys alarm` lists one entry for `com.cmcm.xiaobao.speaker` |
| W2 speak-text | I1 (time moved here: it needs D-T), I2, I3, I4, I5, C1, C2, C3 | P1 acceptance proves D-T live; P3 for LLM items | time query moved from W1 to W2 because it rides C-TEXT | 「現在幾點」→ the speaker speaks the CT 510 time (no LLM); then 「明天台北天氣」→ a real forecast |
| W3 audio | M1 (LAN library), M2, M3 | one live run of `answer.type=A` with a `/ainirobot/` LAN URL; one run with a non-`ainirobot` URL (`audio_type` 0) | stream radio needs a format probe first | 「播放兒歌」→ a known MP3 from `http://192.168.50.12/ainirobot/…` plays, and 「暫停」/「繼續」 work on it |
| W4 external | H1–H4, P4 | user answers Q-HA and Q-PHONE (§4) | smart home goes server-side through Home Assistant, not through the on-device SDKs | 「打開客廳燈」→ the HA entity changes state and the speaker speaks the confirmation |

Not restorable as stock: KKBOX streaming (M1), on-device Mi Home / ORVIBO / LifeSmart cloud bindings (H1, H3, H4). Each has the substitute stated in its row.

## 4. Open questions for the user

- Q-WX weather source: CWA open data (Taiwan, free key) or Open-Meteo (no key)?
- Q-MUSIC music source: is a LAN library (NAS path, size, formats) available to mount into `/srv/baoserver/media/`? Any radio stations you want, and are you allowed to relay them?
- Q-HA: is there a Home Assistant (or another hub) on the LAN, and which Mi Home / BroadLink / ORVIBO / LifeSmart devices are still in use?
- Q-PHONE 「找手機」: which phone OS, and which push channel is acceptable (ntfy, Pushover, HA companion app)?
- Q-NEWS: which outlets/RSS feeds, and is a spoken summary with the source name acceptable?
- Q-STOCK/FX/PARCEL: are TWSE delayed quotes and Bank of Taiwan rates enough; drop parcel tracking if no free API exists?
- Q-W1B: approve an emulator round-trip of the timer slots before W1b coding (no device write)?
