"""Receipt writer for scripts/replica/run-m1.sh (cloud/server-replica 3.2 / 3.3 / 1.3). Scrubbed outputs only.

Outcome codomain (errors.md): ok | failed | empty | not-run | indeterminate.
  M1-b  ok when the LAN audio was fetched through the proxy (200/206) AND :media logged playback.
  M1-a  ok when STREAM_MUSIC index after == requested value (3) and != before.
  qnet-probe  records what reached the replica h2 listener; ok when any decrypted client bytes arrived.
"""
import argparse, hashlib, json, os, re

ap = argparse.ArgumentParser()
for k in ("scenario", "out", "raw", "apk", "started", "trigger-at", "finished", "pkg"):
    ap.add_argument("--" + k, required=True)
a = ap.parse_args()
OUT, RAW, PKG = a.out, a.raw, a.pkg


def jl(p):
    return [json.loads(l) for l in open(p, encoding="utf-8")] if os.path.exists(p) else []


def txt(p):
    return open(p, encoding="utf-8", errors="replace").read() if os.path.exists(p) else ""


flows = jl(os.path.join(OUT, "flows.jsonl"))
rlog = jl(os.path.join(OUT, "replica.jsonl"))
lc = txt(os.path.join(RAW, "logcat.txt")).splitlines()
ps = txt(os.path.join(OUT, "ps-after.txt")) + txt(os.path.join(OUT, "ps-before.txt"))
pids = {}
for l in ps.splitlines():
    f = l.split()
    if len(f) > 8 and f[-1].startswith(PKG):
        pids[f[1]] = f[-1]
media_pids = {p for p, n in pids.items() if n.endswith(":media")}


def music_index(t):
    """dumpsys audio: '- STREAM_MUSIC:' block, 'Current: 2 (speaker): N' (or first number)."""
    m = re.search(r"- STREAM_MUSIC:(.*?)(?:\n- STREAM_|\Z)", t, re.S)
    if not m:
        return None
    # 'Current: 40000000 (default): 11, 2 (speaker): 3' -> the active output device (speaker) wins over default
    c = re.search(r"Current:([^\n]*)", m.group(1))
    if not c:
        return None
    per = dict(re.findall(r"\(([a-z_ ]+)\):\s*(\d+)", c.group(1)))
    if "speaker" in per:
        return int(per["speaker"])
    if "default" in per:
        return int(per["default"])
    n = re.search(r"(\d+)\s*$", c.group(1))
    return int(n.group(1)) if n else None


def lc_pid(l):
    f = l.split()
    return f[2] if len(f) > 3 else None


fatal = [l for l in lc if "FATAL EXCEPTION" in l]
died = [l for l in lc if re.search(r"Process " + re.escape(PKG) + r"\S* \(pid \d+\) has died", l)]
inv = [f for f in flows if f.get("kind") == "http" and f.get("path") == "/intent/invoke"]
rep_inv = [r for r in rlog if r.get("path") == "/intent/invoke"]
ev = []
rec = {"milestone": a.scenario if a.scenario != "qnet-probe" else "1.3-qnet-probe", "plan": "cloud/server-replica",
       "apk_sha256": hashlib.sha256(open(a.apk, "rb").read()).hexdigest(),
       "apk_manifest": json.load(open(os.path.join(os.path.dirname(a.apk), "build-manifest.json"))).get("patches"),
       "started_at": a.started, "trigger_at": a.trigger_at, "finished_at": a.finished,
       "boot": {k: v for k, v in (json.load(open(os.path.join(OUT, "boot-receipt.json")))
                                  if os.path.exists(os.path.join(OUT, "boot-receipt.json")) else {}).items()
                if k in ("verdict", "time_to_boot_s", "fatal_exceptions", "process_deaths", "anr")},
       "fatal_after_trigger_window": len(fatal), "process_deaths": len(died),
       "flows": len(flows), "flow_hosts": sorted({"%s%s" % (f.get("host"), f.get("path")) for f in flows
                                                  if f.get("kind") == "http"})[:40],
       "replica_requests": [{k: r.get(k) for k in ("role", "host", "path", "status", "business_intent", "reply_kind",
                                                   "range", "json_keys", "event", "alpn", "bytes", "preface",
                                                   "packets", "header_keys", "idx", "error", "detail")
                             if r.get(k) not in (None, [], "")} for r in rlog if r.get("kind") != "replica-start"][:60]}
out = "indeterminate"
if a.scenario == "M1-b":
    lp = [r for r in rep_inv if r.get("business_intent") == "BizSpeaker.longTermPress"]
    media = [f for f in flows if f.get("kind") == "http" and "/ainirobot/" in (f.get("path") or "")]
    # the media host is also observed on the replica side (role media); either side proves the fetch
    media += [{"path": r["path"], "status": r["status"], "seen_by": "replica", "bytes": r.get("resp_bytes")}
              for r in rlog if r.get("role") == "media"]
    media_ok = [f for f in media if f.get("status") in (200, 206)]
    # OrionMediaPlayer state: a(2) = started (h.java:337-339), a(3) = paused/prepared-not-started (h.java:113,318).
    # Started counts only between the LAN-entity onPrepared and the next onPrepared of another entity.
    prepared, started, cur = [], [], None
    for l in lc:
        if lc_pid(l) not in media_pids:
            continue
        if "onPrepared" in l:
            cur = "lan" if "ainirobot" in l else "other"
            if cur == "lan":
                prepared.append(l)
        elif cur == "lan" and re.search(r"OrionMediaPlayer: .*设置状态=2", l):
            started.append(l)
    # patch 0002 drops OrionMediaClient.a(int, callback) while field d is null: if the content player
    # registers (content/c/a.java:25) before media_client init (b/a/c.java:44-51), its callbacks are lost
    i_init = next((i for i, l in enumerate(lc) if "media_client: init" in l), None)
    i_cs = next((i for i, l in enumerate(lc) if "content_session:" in l), None)
    rec["media_client_init_before_content_session"] = (None if i_init is None or i_cs is None else i_init < i_cs)
    rec.update(prepare_timeout=len([l for l in lc if "prepare超时" in l]),
               media_callback_null=len([l for l in lc if "handle message fail,callback=null" in l]))
    rec.update(media_prepared_lan_url=len(prepared), media_state_started=len(started),
               fever_callback_onError=len([l for l in lc if "play fever music content, onError" in l]))
    play_lines = [l for l in lc if lc_pid(l) in media_pids and re.search(
        r"MediaPlayer|AwesomePlayer|NuPlayer|onPrepared|start\(\)|prepareAsync|setDataSource", l)]
    mp_dump = [n for n in sorted(os.listdir(OUT)) if n.startswith("media-player-")
               and re.search(r"pid\(\s*(%s)\s*\)|pid=(%s)\b" % ("|".join(media_pids) or "x", "|".join(media_pids) or "x"),
                             txt(os.path.join(OUT, n)))]
    key_lines = [l for l in lc if "MuteKeyProcessor" in l or "KeyProcessor" in l]
    rec.update(longTermPress_requests=len(lp), media_fetches=[{k: f.get(k) for k in ("path", "status", "seen_by", "bytes")
                                                               if f.get(k) is not None} for f in media],
               media_pids=sorted(media_pids), media_playback_logcat_lines=len(play_lines),
               media_player_dumps_with_media_pid=mp_dump, key_processor_lines=len(key_lines),
               playback_evidence=[re.sub(r"https?://\S+", "<url>", l[18:200]) for l in play_lines[:8]])
    if not lp and not media:
        out = "empty"
    elif media_ok and prepared and started:
        out = "ok"
    elif lp and not media:
        out = "failed"
elif a.scenario == "M1-a":
    b = music_index(txt(os.path.join(OUT, "audio-before.txt")))
    af = music_index(txt(os.path.join(OUT, "audio-after.txt")))
    tq = [r for r in rlog if r.get("path") == "/text-asr/v1"]
    vol_lines = [l for l in lc if "VolumeManager" in l or "GeneralCommand" in l]
    rec.update(requested_index=3, stream_music_before=b, stream_music_after=af, text_asr_requests=len(tq),
               volume_logcat=[l[18:200] for l in vol_lines[:8]],
               push_lines=len([l for l in lc if "PushMsgHandler" in l or "InverseHandler" in l]))
    if af is None or b is None:
        out = "indeterminate"
    elif af == 3 and b != 3:
        out = "ok"
    elif not tq:
        out = "empty"
    else:
        out = "failed"
else:
    h2 = [r for r in rlog if r.get("role") == "h2asr"]
    pt = [f for f in flows if f.get("kind") == "h2asr-passthrough"]
    rawf = [n for n in os.listdir(RAW) if n.startswith("h2asr-conn-")]
    nbytes = sum(os.path.getsize(os.path.join(RAW, n)) for n in rawf)
    qnet = [l for l in lc if re.search(r"Qnet|StreamingQnet|qnet", l)]
    rec.update(h2asr_events=h2[:30], mitm_passthrough=len(pt), decrypted_bytes=nbytes, raw_dumps=len(rawf),
               qnet_logcat=[re.sub(r"\b[0-9a-f]{16,}\b", "<hex>", l[18:220]) for l in qnet[:15]],
               guest_dnat=txt(os.path.join(OUT, "guest-dnat.txt")).strip().splitlines()[-3:])
    if nbytes > 0:
        out = "ok"
    elif h2 or pt:
        out = "indeterminate"
    else:
        out = "empty"
rec["outcome"] = out
json.dump(rec, open(os.path.join(OUT, "receipt.json"), "w"), indent=1, ensure_ascii=False)
print(json.dumps({k: rec.get(k) for k in ("milestone", "outcome", "boot", "fatal_after_trigger_window", "process_deaths",
                                          "longTermPress_requests", "media_fetches", "media_playback_logcat_lines",
                                          "stream_music_before", "stream_music_after", "decrypted_bytes")
                  if k in rec}, ensure_ascii=False))
raise SystemExit({"ok": 0, "failed": 1, "indeterminate": 2, "empty": 3}[out])
