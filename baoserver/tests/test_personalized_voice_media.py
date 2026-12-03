"""Offline tests for personalized voice turn resolution, unified_membership policy (A4), and A5 hot-reload diagnostics."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from baoserver.agent.llm_direct import LlmDirectAgent  # noqa: E402
from baoserver.agent.ytlite_tool import (  # noqa: E402
    YTLITE_ALL_BLOCKED_SPOKEN,
    execute_play_audio_program,
)
from baoserver.core.config import BaoConfig, ConfigError, DEFAULT_RULES_PATH, load_config  # noqa: E402
from baoserver.core.mapper import DEFAULT_MAPPER  # noqa: E402
from baoserver.core.turns import TurnRequest  # noqa: E402
from baoserver.edge import nlu  # noqa: E402
from baoserver.portal.runtime import PortalRuntime  # noqa: E402
from baoserver.portal.web_app import PortalRouter  # noqa: E402
from baoserver.providers.media.range_proxy import ResolvedStreamUrl, UpstreamSegmentResponse  # noqa: E402
from baoserver.providers.media.rss_channels import RssChannelClient  # noqa: E402
from baoserver.providers.media.standalone import MediaRouterClient, StandaloneMediaClient  # noqa: E402

_SAMPLE_ATOM_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <title>Taiwan Bar</title>
  <entry>
    <yt:videoId>vid1</yt:videoId>
    <yt:channelId>UC_TB_123456789012345678</yt:channelId>
    <title>\xe5\x8f\xb0\xe7\x81\xa3\xe5\x90\xa7 EP101</title>
    <author><name>Taiwan Bar</name></author>
    <media:group><media:thumbnail url="https://i.ytimg.com/vi/vid1/hqdefault.jpg"/></media:group>
  </entry>
  <entry>
    <yt:videoId>vid2</yt:videoId>
    <yt:channelId>UC_TB_123456789012345678</yt:channelId>
    <title>\xe5\x8f\xb0\xe7\x81\xa3\xe5\x90\xa7 \xe7\x89\xb9\xe5\x88\xa5\xe6\xa5\xad\xe9\x85\x8d</title>
    <author><name>Taiwan Bar</name></author>
    <media:group><media:thumbnail url="https://i.ytimg.com/vi/vid2/hqdefault.jpg"/></media:group>
  </entry>
</feed>
"""


class _ScratchDir:
    def __init__(self) -> None:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
        root = os.path.join(base, "scratch", "baoserver-test-voice-media")
        os.makedirs(root, mode=0o700, exist_ok=True)
        self.path = os.path.join(root, f"run-{os.getpid()}-{secrets.token_hex(6)}")
        os.makedirs(self.path, mode=0o700, exist_ok=True)

    def __enter__(self) -> str:
        return self.path

    def __exit__(self, exc_type, exc, tb) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def _write_master_key(tmp: str) -> str:
    path = os.path.join(tmp, "portal-master.key")
    with open(path, "wb") as f:
        f.write(secrets.token_bytes(32))
    os.chmod(path, 0o600)
    return path


def _make_cfg(tmp: str, *, deno_bin: str = "/usr/local/bin/deno") -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.db_path = os.path.join(tmp, "portal.db")
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.legacy_single_device = False
    cfg.portal.master_key_file = _write_master_key(tmp)
    cfg.ytlite.enabled = True
    cfg.ytlite.engine_mode = "standalone"
    cfg.ytlite.token_file = ""
    cfg.ytlite.public_base_url = "http://192.168.50.12"
    cfg.ytlite.deno_bin = deno_bin
    cfg.ytlite.member_access = "unified_membership"
    return cfg


def _login(router: PortalRouter, username: str, password: str) -> tuple[str, str]:
    r_login = router.handle("GET", "/portal/login")
    pre_csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', r_login.body.decode()).group(1)
    pre_ck = r_login.cookies[0].split(";", 1)[0]
    resp = router.handle(
        "POST",
        "/api/portal/auth/login",
        headers={"Content-Type": "application/json", "Cookie": pre_ck, "X-CSRF-Token": pre_csrf},
        body=json.dumps({"username": username, "password": password}).encode("utf-8"),
    )
    assert resp.status == 200, resp.body
    return resp.cookies[0].split(";", 1)[0], json.loads(resp.body)["csrf_token"]


def _make_turn_req(text: str, *, device_id: str, sid: str) -> TurnRequest:
    return TurnRequest.from_dict(
        {
            "turn_id": f"t-{sid}",
            "session": {"id": sid, "turn": 1},
            "device": {"id": device_id},
            "transcript": {"text": text},
            "context": {},
        }
    )


class PersonalizedVoiceMediaTests(unittest.TestCase):
    def test_tv9_personalized_rss_fast_path_topic_expand_and_blocks(self):
        with _ScratchDir() as tmp:
            search_calls: list[dict[str, object]] = []
            rss_calls: list[str] = []
            events: list[dict[str, object]] = []

            def fake_search(q: str, limit: int, timeout_s: float):
                search_calls.append({"query": q, "limit": limit})
                return [
                    {"videoId": "tLive01AAAA", "title": "財經直播台", "author": "財經", "lengthSeconds": 0, "liveNow": True},
                    {"videoId": "tShort001AA", "title": "理財短影音", "author": "財經", "lengthSeconds": 120, "liveNow": False},
                    {"videoId": "tBlockedCh1", "title": "理財達人秀 2026", "author": "BadChannel", "channel_id": "UC_BAD_12345678901234567", "lengthSeconds": 1500, "liveNow": False},
                    {"videoId": "tValidPod01", "title": "理財達人秀 第100集", "author": "理財節目", "channel_id": "UC_OK_123456789012345678", "lengthSeconds": 1800, "liveNow": False},
                ]

            def fake_resolve(vid: str) -> ResolvedStreamUrl:
                return ResolvedStreamUrl(video_id=vid, url=f"https://cdn.example/{vid}.m4a", content_length=4096)

            def fake_rss_http(url: str, timeout_s: float) -> bytes:
                rss_calls.append(url)
                return _SAMPLE_ATOM_XML

            rss_client = RssChannelClient(http_get_fn=fake_rss_http, log_fn=events.append)
            standalone = StandaloneMediaClient(
                enabled=True,
                search_backend_fn=fake_search,
                resolve_backend_fn=fake_resolve,
                rss_client=rss_client,
                log_fn=events.append,
            )
            router_client = MediaRouterClient(engine_mode="standalone", standalone=standalone, enabled=True)

            cfg = _make_cfg(tmp)
            rt = PortalRuntime(cfg, ytlite_client=router_client, log_fn=events.append)
            try:
                owner = rt.auth.create_user("owner_p", "OwnerPass!123", role="owner")
                dev_owner = "bao-p1"
                rt.registry.bind_device(dev_owner, user_id=owner.user_id)
                rt.media_prefs.add_channel(
                    owner.user_id,
                    channel_id="UC_TB_123456789012345678",
                    title="Taiwan Bar",
                    alias="台灣吧",
                    pinned=True,
                )
                rt.media_prefs.add_topic(
                    owner.user_id,
                    topic_name="財經Podcast",
                    query_text="理財達人秀 podcast",
                    skip_live=True,
                    min_duration_s=600,
                    max_duration_s=3600,
                    pinned=True,
                )
                rt.media_prefs.add_block(owner.user_id, block_type="keyword", pattern="業配", label="業配過濾")
                rt.media_prefs.add_block(owner.user_id, block_type="channel", pattern="UC_BAD_12345678901234567", label="封鎖頻道")

                agent = LlmDirectAgent(
                    api="vertex",
                    rules_engine=None,
                    rules_path=DEFAULT_RULES_PATH,
                    ytlite_client=router_client,
                    media_queue=rt.media_queue,
                    ytlite_policy_fn=rt.resolve_llm_ytlite_policy,
                    ytlite_search_telemetry_fn=rt.ytlite_coordinator.record_search,
                    ytlite_denial_telemetry_fn=rt.ytlite_coordinator.record_denial,
                    ytlite_log_fn=events.append,
                )

                req = _make_turn_req("播放台灣吧", device_id=dev_owner, sid="s-p1")
                sys_prompt = agent._build_system_prompt(req)
                self.assertIn("台灣吧(Taiwan Bar)", sys_prompt)
                self.assertIn("財經Podcast", sys_prompt)
                self.assertIn("play_audio_program", [d["name"] for d in agent._vertex_function_declarations(req)])

                # TV-9: Pinned channel alias hits Atom RSS fast-path without calling yt-dlp search; removes keyword block
                rep_rss = agent._execute_play_audio_program({"query": "台灣吧"}, device_id=dev_owner, request=req)
                self.assertEqual(rep_rss.intent, "play_audio")
                self.assertEqual(len(rss_calls), 1)
                self.assertEqual(len(search_calls), 0)
                q_snap = rt.media_queue.list_queues()[0]
                self.assertEqual([t["video_id"] for t in q_snap["tracks"]], ["vid1"])

                # Topic expansion expands query_text, enforces min/max duration & skip_live, and strips blocked channel
                rep_topic = agent._execute_play_audio_program({"query": "財經Podcast"}, device_id=dev_owner, request=req)
                self.assertEqual(rep_topic.intent, "play_audio")
                self.assertEqual(len(search_calls), 1)
                self.assertEqual(search_calls[0]["query"], "理財達人秀 podcast")
                q_snap2 = rt.media_queue.list_queues()[0]
                self.assertEqual([t["video_id"] for t in q_snap2["tracks"]], ["tValidPod01"])

                # Check observability personalized event
                p_events = [e for e in events if e.get("kind") == "ytlite.voice.personalized"]
                self.assertGreaterEqual(len(p_events), 2)
                self.assertEqual(p_events[0]["route_kind"], "rss_fast_path")
                self.assertEqual(p_events[0]["blocked_filtered_count"], 1)
                self.assertEqual(p_events[1]["route_kind"], "topic_expand")

                # When every candidate matches blocklist -> fail with media_all_blocked spoken message & empty queue
                blk_id = rt.media_prefs.add_block(owner.user_id, block_type="keyword", pattern="第100集")["id"]
                rt.media_queue.clear_all()
                rep_all_blk = execute_play_audio_program(
                    {"query": "財經Podcast"},
                    device_id=dev_owner,
                    policy=rt.resolve_ytlite_turn_policy(dev_owner),
                    ytlite_client=router_client,
                    media_queue=rt.media_queue,
                )
                self.assertEqual(rep_all_blk.speak_text, YTLITE_ALL_BLOCKED_SPOKEN)
                self.assertEqual(rt.media_queue.list_queues(), [])
                rt.media_prefs.delete_block(owner.user_id, blk_id)
            finally:
                rt.close()

    def test_unified_membership_fail_closed_for_disabled_unentitled_and_unbound_across_nlu(self):
        with _ScratchDir() as tmp:
            search_calls: list[str] = []

            def fake_search(q: str, limit: int, timeout_s: float):
                search_calls.append(q)
                return [
                    {"videoId": "v1AAAAAAA", "title": "First Song", "author": "Art", "lengthSeconds": 200, "liveNow": False},
                    {"videoId": "v2AAAAAAA", "title": "Second Song", "author": "Art", "lengthSeconds": 210, "liveNow": False},
                ]

            standalone = StandaloneMediaClient(enabled=True, search_backend_fn=fake_search)
            router_client = MediaRouterClient(engine_mode="standalone", standalone=standalone, enabled=True)
            cfg = _make_cfg(tmp)
            rt = PortalRuntime(cfg, ytlite_client=router_client)
            old_portal, old_coord, old_mq = nlu.PORTAL, nlu.YTLITE_COORDINATOR, nlu.MEDIA_QUEUE
            old_agent, old_mapper = nlu.AGENT, nlu.MAPPER
            try:
                owner = rt.auth.create_user("owner_u", "OwnerPass!123", role="owner")
                inv = rt.auth.create_invite(created_by_user_id=owner.user_id)
                member = rt.auth.register_with_invite(invite_code=inv["code"], username="member_u", password="MemberPass!123")
                dev_mem = "bao-u1"
                rt.registry.bind_device(dev_mem, user_id=member.user_id)
                rt.media_prefs.add_channel(member.user_id, channel_id="UC_MEM_12345678901234567", title="MemChan")

                agent = LlmDirectAgent(
                    api="vertex",
                    rules_engine=None,
                    rules_path=DEFAULT_RULES_PATH,
                    ytlite_client=router_client,
                    media_queue=rt.media_queue,
                    ytlite_policy_fn=rt.resolve_llm_ytlite_policy,
                    ytlite_search_telemetry_fn=rt.ytlite_coordinator.record_search,
                    ytlite_denial_telemetry_fn=rt.ytlite_coordinator.record_denial,
                )
                nlu.PORTAL = rt
                nlu.YTLITE_COORDINATOR = rt.ytlite_coordinator
                nlu.MEDIA_QUEUE = rt.media_queue
                nlu.AGENT = agent
                nlu.MAPPER = DEFAULT_MAPPER

                # Active entitled member -> works & queues 2 songs
                req_mem = _make_turn_req("播放音樂", device_id=dev_mem, sid="s-u1")
                rep_ok = agent._execute_play_audio_program({"query": "音樂"}, device_id=dev_mem, request=req_mem)
                self.assertEqual(rep_ok.intent, "play_audio")
                self.assertEqual(len(search_calls), 1)

                # Grant host_quota_entitled=True, then revoke ytlite_entitled -> D-13 isolated + fail closed everywhere!
                rt.auth.update_user_entitlements(actor_user_id=owner.user_id, target_user_id=member.user_id, host_quota_entitled=True)
                rt.auth.update_user_entitlements(actor_user_id=owner.user_id, target_user_id=member.user_id, ytlite_entitled=False)
                self.assertEqual(rt.auth.get_user_by_id(member.user_id).host_quota_entitled, True)
                self.assertNotIn("play_audio_program", [d["name"] for d in agent._vertex_function_declarations(req_mem)])
                self.assertNotIn("MemChan", agent._build_system_prompt(req_mem))

                rep_revoked = agent._execute_play_audio_program({"query": "稻香"}, device_id=dev_mem, request=req_mem)
                self.assertEqual(len(search_calls), 1)
                self.assertIn("未開放", rep_revoked.speak_text)

                nav_denied, _ = nlu.dispatch_turn(sid="s-nav-u", source="asr", text="下一首", device_id=dev_mem)
                self.assertIn("未開放", nav_denied["answer"]["text"])

                auto_denied, _ = nlu.dispatch_turn(
                    sid="s-auto-u",
                    source="intent",
                    text="",
                    intent_raw=json.dumps([{"intent": "auto_next"}]),
                    device_id=dev_mem,
                )
                self.assertEqual((auto_denied.get("answer") or {}).get("audio_url", ""), "")
                self.assertEqual(auto_denied.get("directives", []), [])

                # Re-enable ytlite_entitled, then disable account -> fail closed too
                rt.auth.update_user_entitlements(actor_user_id=owner.user_id, target_user_id=member.user_id, ytlite_entitled=True)
                rt.auth.update_user_entitlements(actor_user_id=owner.user_id, target_user_id=member.user_id, disabled=True)
                pol_dis = rt.resolve_ytlite_turn_policy(dev_mem)
                self.assertFalse(pol_dis.is_permitted)
                self.assertEqual(pol_dis.denial_reason, "member_user_disabled")
                self.assertEqual(len(search_calls), 1)

                # Unbound device under unified_membership -> fail closed
                pol_unbound = rt.resolve_ytlite_turn_policy("bao-unbound")
                self.assertFalse(pol_unbound.is_permitted)
                self.assertEqual(pol_unbound.denial_reason, "member_unbound")
            finally:
                nlu.PORTAL, nlu.YTLITE_COORDINATOR, nlu.MEDIA_QUEUE = old_portal, old_coord, old_mq
                nlu.AGENT, nlu.MAPPER = old_agent, old_mapper
                rt.close()

    def test_tv10_hot_reload_engine_mode_ssrf_and_standalone_probe_diagnostics(self):
        with _ScratchDir() as tmp:
            fake_deno = os.path.join(tmp, "deno")
            with open(fake_deno, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 'deno 2.1.4 (fake)'\n")
            os.chmod(fake_deno, 0o755)

            def fake_search(q: str, limit: int, timeout_s: float):
                return [{"videoId": "vidProbe01", "title": "Test Show", "author": "Host", "lengthSeconds": 900, "liveNow": False}]

            def fake_resolve(vid: str) -> ResolvedStreamUrl:
                return ResolvedStreamUrl(video_id=vid, url=f"https://cdn.example/{vid}.m4a", content_length=8192)

            def fake_seg_open(url: str, start: int, end: int | None, method: str, headers: dict[str, str], timeout_s: float):
                status = 200 if method == "HEAD" else 206
                return UpstreamSegmentResponse(
                    status=status,
                    headers={"content-type": "audio/mp4", "content-length": "8192", "accept-ranges": "bytes"},
                    read_fn=lambda n=65536: b"",
                    close_fn=lambda: None,
                )

            def fake_rss_http(url: str, timeout_s: float) -> bytes:
                return _SAMPLE_ATOM_XML

            rss_client = RssChannelClient(http_get_fn=fake_rss_http)
            standalone = StandaloneMediaClient(
                enabled=True,
                deno_bin=fake_deno,
                search_backend_fn=fake_search,
                resolve_backend_fn=fake_resolve,
                open_segment_fn=fake_seg_open,
                rss_client=rss_client,
            )
            router_client = MediaRouterClient(engine_mode="standalone", standalone=standalone, enabled=True)

            cfg = _make_cfg(tmp, deno_bin=fake_deno)
            rt = PortalRuntime(cfg, ytlite_client=router_client)
            try:
                rt.auth.create_user("owner_a5", "OwnerPass!123", role="owner")
                router = PortalRouter(rt)
                ck_owner, csrf_owner = _login(router, "owner_a5", "OwnerPass!123")

                # TV-10: SSRF metadata URL rejected with 400 PORTAL_INVALID_INPUT
                r_ssrf = router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": ck_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"engine_mode": "hybrid", "invidious_api_url": "http://169.254.169.254"}).encode("utf-8"),
                )
                self.assertEqual(r_ssrf.status, 400)
                self.assertEqual(json.loads(r_ssrf.body)["error"]["code"], "PORTAL_INVALID_INPUT")

                # Standalone probe runs WITHOUT token_file and reports deno, RSS latency, and cache telemetry
                r_probe = router.handle(
                    "POST",
                    "/api/portal/admin/ytlite/probe",
                    headers={"Cookie": ck_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"query": "理財", "check_stream": True, "rss_channel_id": "UC_TB_123456789012345678"}).encode("utf-8"),
                )
                self.assertEqual(r_probe.status, 200)
                p_data = json.loads(r_probe.body)
                self.assertTrue(p_data["ok"])
                self.assertEqual(p_data["engine_mode"], "standalone")
                self.assertTrue(p_data["runtime_health"]["deno_ok"])
                self.assertIsNotNone(p_data["rss_probe"])
                self.assertTrue(p_data["rss_probe"]["ok"])
                self.assertEqual(p_data["rss_probe"]["entry_count"], 2)

                # Hot-reload engine_mode to hybrid with safe LAN invidious URL
                r_patch = router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": ck_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({
                        "engine_mode": "hybrid",
                        "invidious_api_url": "http://192.168.50.41:3000",
                        "ytdlp_cache_ttl_s": 900,
                        "rss_cache_ttl_s": 420,
                    }).encode("utf-8"),
                )
                self.assertEqual(r_patch.status, 200)
                self.assertEqual(router_client.engine_mode, "hybrid")
                self.assertEqual(router_client.invidious_api_url, "http://192.168.50.41:3000")

                # Status endpoint exposes runtime_health + cache_telemetry
                r_status = router.handle("GET", "/api/portal/admin/ytlite/status", headers={"Cookie": ck_owner})
                self.assertEqual(r_status.status, 200)
                st = json.loads(r_status.body)
                self.assertEqual(st["engine_mode"], "hybrid")
                self.assertIn("cache_hits", st["cache_telemetry"])
                self.assertGreaterEqual(st["cache_telemetry"]["rss_fetches"], 1)

                # Static portal_common.js serves cleanly and /portal/ytlite contains new engine_mode control
                r_common = router.handle("GET", "/portal/static/portal_common.js")
                self.assertEqual(r_common.status, 200)
                common_txt = r_common.body.decode("utf-8")
                for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "sessionStorage"):
                    self.assertNotIn(banned, common_txt)

                r_page = router.handle("GET", "/portal/ytlite", headers={"Cookie": ck_owner})
                self.assertEqual(r_page.status, 200)
                page_txt = r_page.body.decode("utf-8")
                self.assertIn("yt-engine-mode", page_txt)
                self.assertIn("unified_membership", page_txt)
            finally:
                rt.close()

    def test_toml_unified_membership_standalone_and_portal_public_origin(self):
        with tempfile.TemporaryDirectory() as td:
            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    '[portal]\n'
                    'trusted_proxy_ips = ["192.168.50.89"]\n'
                    'public_origin = "https://baoserver.example.com"\n\n'
                    '[ytlite]\n'
                    'enabled = true\n'
                    'engine_mode = "standalone"\n'
                    'deno_bin = "/usr/local/bin/deno"\n'
                    'member_access = "unified_membership"\n'
                )

            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.portal.trusted_proxy_ips, ["192.168.50.89"])
            self.assertEqual(cfg.portal.public_origin, "https://baoserver.example.com")
            self.assertTrue(cfg.ytlite.enabled)
            self.assertEqual(cfg.ytlite.engine_mode, "standalone")
            self.assertEqual(cfg.ytlite.deno_bin, "/usr/local/bin/deno")
            self.assertEqual(cfg.ytlite.member_access, "unified_membership")

            bad_toml_path = os.path.join(td, "bad.toml")
            with open(bad_toml_path, "w", encoding="utf-8") as f:
                f.write('[ytlite]\nmember_access = "invalid_mode"\n')
            with self.assertRaises(ConfigError):
                load_config(bad_toml_path, require_config=True)


if __name__ == "__main__":
    unittest.main()
