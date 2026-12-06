"""Tests for Excel-style inline CRUD of media topics (`PATCH /api/portal/media/topics/<id>`) and compact /portal/media layout."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _build_rt(td: str) -> tuple[PortalRuntime, PortalRouter]:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.allow_insecure_http_dev = True
    cfg.ytlite.enabled = True
    cfg.ytlite.engine_mode = "standalone"
    rt = PortalRuntime(cfg, master_key=os.urandom(32))
    router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))
    return rt, router


class PortalMediaTopicsExcelTest(unittest.TestCase):
    def test_topic_patch_partial_update_validation_conflicts_and_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            rt, router = _build_rt(td)
            try:
                u1 = rt.auth.create_user("alice_t", "AlicePass!123", role="member")
                u2 = rt.auth.create_user("bob_t", "BobPass!!123", role="member")
                tok1, ctx1 = rt.sessions.create_session(u1.user_id)
                tok2, ctx2 = rt.sessions.create_session(u2.user_id)
                h1 = {"Cookie": f"bao_sid={tok1}", "X-CSRF-Token": ctx1.csrf_token, "Content-Type": "application/json"}
                h2 = {"Cookie": f"bao_sid={tok2}", "X-CSRF-Token": ctx2.csrf_token, "Content-Type": "application/json"}

                t1 = rt.media_prefs.add_topic(
                    u1.user_id,
                    topic_name="財經",
                    query_text="台股 盤後",
                    skip_live=True,
                    min_duration_s=60,
                    max_duration_s=1800,
                    pinned=False,
                )
                t2 = rt.media_prefs.add_topic(
                    u1.user_id,
                    topic_name="歷史",
                    query_text="台灣歷史",
                    skip_live=False,
                    min_duration_s=0,
                    max_duration_s=0,
                    pinned=True,
                )

                # SSR page: compact forms, zero grid-2 bloat, 7-col topic table, shared CSS + v=18 assets
                r_page = router.handle("GET", "/portal/media", headers={"Cookie": f"bao_sid={tok1}"})
                self.assertEqual(r_page.status, 200)
                html = r_page.body.decode("utf-8")
                self.assertIn("media-page-head", html)
                self.assertIn("media-inline-bar", html)
                self.assertIn("topic-sheet", html)
                self.assertIn('id="media-topics-tbody"', html)
                self.assertIn('id="mt-add-btn"', html)
                self.assertIn("portal-asset-manifest", html)
                self.assertIn("style_base.css?v=", html)
                self.assertIn("style_studio.css?v=", html)
                self.assertNotIn("?v=33", html)
                self.assertNotIn("grid-2", html)

                r_css = router.handle("GET", "/portal/static/style_base.css")
                r_studio = router.handle("GET", "/portal/static/style_studio.css")
                self.assertEqual(r_css.status, 200)
                self.assertEqual(r_studio.status, 200)
                combined_css = r_css.body.decode("utf-8") + r_studio.body.decode("utf-8")
                for cls in (".excel-sheet", ".topic-sheet", ".media-inline-bar", ".card-compact"):
                    self.assertIn(cls, combined_css)

                # CSRF required on PATCH
                r_nocsrf = router.handle(
                    "PATCH",
                    f"/api/portal/media/topics/{t1['id']}",
                    headers={"Cookie": f"bao_sid={tok1}", "Content-Type": "application/json"},
                    body=json.dumps({"pinned": True}).encode(),
                )
                self.assertEqual(r_nocsrf.status, 403)

                # Empty body / missing fields / null value -> 400
                for bad_body in ({}, {"unrelated": 1}, {"topic_name": None}, {"pinned": "yes"}, {"min_duration_s": 2000}):
                    r_bad = router.handle(
                        "PATCH",
                        f"/api/portal/media/topics/{t1['id']}",
                        headers=h1,
                        body=json.dumps(bad_body).encode(),
                    )
                    self.assertEqual(r_bad.status, 400, f"expected 400 for {bad_body}")

                # Duplicate topic_name per user -> 409 PORTAL_CONFLICT
                r_dup = router.handle(
                    "PATCH",
                    f"/api/portal/media/topics/{t1['id']}",
                    headers=h1,
                    body=json.dumps({"topic_name": t2["topic_name"]}).encode(),
                )
                self.assertEqual(r_dup.status, 409)
                self.assertEqual(json.loads(r_dup.body)["error"]["code"], "PORTAL_CONFLICT")

                # Cross-tenant PATCH -> 404
                r_cross = router.handle(
                    "PATCH",
                    f"/api/portal/media/topics/{t1['id']}",
                    headers=h2,
                    body=json.dumps({"topic_name": "Hacked"}).encode(),
                )
                self.assertEqual(r_cross.status, 404)

                # Warm cache then partial PATCH updates row + invalidates cache
                self.assertEqual(len(rt.media_prefs.list_preferences(u1.user_id)["topics"]), 2)
                r_ok = router.handle(
                    "PATCH",
                    f"/api/portal/media/topics/{t1['id']}",
                    headers=h1,
                    body=json.dumps({"topic_name": "國際財經", "min_duration_s": 120, "max_duration_s": 2400, "pinned": True}).encode(),
                )
                self.assertEqual(r_ok.status, 200)
                updated = json.loads(r_ok.body)["topic"]
                self.assertEqual(updated["topic_name"], "國際財經")
                self.assertEqual(updated["query_text"], "台股 盤後")
                self.assertEqual(updated["min_duration_s"], 120)
                self.assertEqual(updated["max_duration_s"], 2400)
                self.assertTrue(updated["pinned"])
                self.assertTrue(updated["skip_live"])

                fresh = {item["id"]: item for item in rt.media_prefs.list_preferences(u1.user_id)["topics"]}
                self.assertEqual(fresh[t1["id"]]["topic_name"], "國際財經")
                self.assertEqual(fresh[t1["id"]]["max_duration_s"], 2400)
            finally:
                rt.close()

    def test_real_media_prefs_js_excel_topic_inline_crud_e2e(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")

        static_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "portal", "static"))
        with tempfile.TemporaryDirectory() as td:
            rt, router = _build_rt(td)
            srv = None
            th = None
            try:
                user = rt.auth.create_user("excel_u", "ExcelPass!123", role="member")
                rt.media_prefs.add_topic(
                    user.user_id,
                    topic_name="既有主題",
                    query_text="既有關鍵字",
                    skip_live=True,
                    min_duration_s=30,
                    max_duration_s=900,
                    pinned=False,
                )
                tok, ctx = rt.sessions.create_session(user.user_id)

                class _Bridge(BaseHTTPRequestHandler):
                    def log_message(self, fmt, *args):
                        return

                    def _dispatch(self):
                        clen = int(self.headers.get("Content-Length") or "0")
                        req_body = self.rfile.read(clen) if clen > 0 else b""
                        resp = router.handle(self.command, self.path, headers=dict(self.headers.items()), body=req_body)
                        self.send_response(resp.status)
                        self.send_header("Content-Type", resp.content_type)
                        self.send_header("Content-Length", str(len(resp.body)))
                        self.end_headers()
                        if self.command != "HEAD":
                            self.wfile.write(resp.body)

                    do_GET = _dispatch
                    do_POST = _dispatch
                    do_PATCH = _dispatch
                    do_DELETE = _dispatch

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _Bridge)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                base_url = f"http://127.0.0.1:{srv.server_address[1]}"

                driver = r"""
const fs = require("fs");
const path = require("path");
const baseUrl = process.argv[1];
const staticDir = process.argv[2];
const sess = JSON.parse(process.argv[3]);

function assert(c, m) { if (!c) throw new Error("ASSERT_FAIL: " + m); }

class MockClassList {
  constructor(n) { this.node = n; this.set = new Set(); }
  _syncFrom(s) { this.set = new Set(String(s || "").split(/\s+/).filter(Boolean)); }
  _syncTo() { this.node._className = Array.from(this.set).join(" "); }
  add(...xs) { xs.forEach((x) => x && this.set.add(x)); this._syncTo(); }
  remove(...xs) { xs.forEach((x) => this.set.delete(x)); this._syncTo(); }
  contains(x) { return this.set.has(x); }
}

class MockEl {
  constructor(tag, id = "") {
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id;
    this._attrs = {};
    this._listeners = {};
    this.children = [];
    this.parentNode = null;
    this.classList = new MockClassList(this);
    this._className = "";
    this._textContent = "";
    this.value = "";
    this.checked = undefined;
    this.disabled = false;
    this.type = "";
  }
  get className() { return this._className; }
  set className(v) { this.classList._syncFrom(v); this._className = String(v || ""); }
  get textContent() { return this.children.length ? this._textContent + this.children.map((c) => c.textContent).join(" ") : this._textContent; }
  set textContent(v) { this._textContent = String(v ?? ""); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  appendChild(ch) { if (ch && typeof ch === "object") { ch.parentNode = this; this.children.push(ch); } return ch; }
  replaceChildren(...ns) { this.children = []; this._textContent = ""; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._listeners[t] ||= []).push(fn); }
  focus() { globalThis.document.activeElement = this; }
  blur() { if (globalThis.document.activeElement === this) globalThis.document.activeElement = null; return this.trigger("blur"); }
  querySelector() { return null; }
  async trigger(t, ev = { preventDefault() {} }) {
    for (const fn of (this._listeners[t] || [])) await fn(ev);
  }
}

function findAll(root, pred) {
  const out = [];
  (function walk(n) {
    if (!n || typeof n !== "object") return;
    if (pred(n)) out.push(n);
    for (const c of n.children || []) walk(c);
  })(root);
  return out;
}

const nodes = {};
for (const [id, tag] of [
  ["media-status", "div"], ["mc-inline-status", "div"], ["media-channel-form", "form"],
  ["mc-input", "input"], ["mc-alias", "input"], ["mc-pinned", "input"],
  ["mc-preview-btn", "button"], ["mc-add-btn", "button"], ["mc-open-search-btn", "button"],
  ["media-channels-list", "div"], ["media-preview-box", "div"],
  ["media-topic-form", "form"], ["media-topics-list", "div"],
  ["media-block-form", "form"], ["mb-type", "select"], ["mb-pattern", "input"],
  ["mb-label", "input"], ["media-blocks-list", "div"],
]) nodes[id] = new MockEl(tag, id);

globalThis.document = {
  body: new MockEl("body"),
  activeElement: null,
  createElement: (t) => new MockEl(t),
  createTextNode: (t) => { const n = new MockEl("#text"); n.textContent = String(t ?? ""); return n; },
  getElementById: (id) => nodes[id] || findAll(nodes["media-topics-list"], (n) => n.id === id)[0] || null,
  querySelector: (sel) => sel === 'meta[name="csrf-token"]' ? { getAttribute: () => sess.csrf } : null,
  querySelectorAll: () => [],
  addEventListener: () => {},
};
globalThis.window = { location: { href: baseUrl + "/portal/media" } };
const realFetch = globalThis.fetch;
let patchCount = 0;
globalThis.fetch = (u, opts = {}) => {
  if (opts.method === "PATCH" && String(u).includes("/api/portal/media/topics/")) patchCount += 1;
  return realFetch(String(u).startsWith("http") ? u : baseUrl + u, {
    ...opts,
    headers: { ...(opts.headers || {}), Cookie: "bao_sid=" + sess.token },
  });
};

async function main() {
  new Function(fs.readFileSync(path.join(staticDir, "portal_common.js"), "utf8"))();
  new Function(fs.readFileSync(path.join(staticDir, "media_channels.js"), "utf8"))();
  new Function(fs.readFileSync(path.join(staticDir, "media_topics.js"), "utf8"))();
  new Function(fs.readFileSync(path.join(staticDir, "media_prefs.js"), "utf8"))();
  globalThis.initMediaPage({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });
  await new Promise((r) => setTimeout(r, 30));

  // Verify 7-col table & tfoot creation row
  const table = findAll(nodes["media-topics-list"], (n) => n.tagName === "TABLE" && n.classList.contains("topic-sheet"))[0];
  assert(Boolean(table), "7-col Excel topic-sheet rendered");
  let rows = findAll(table, (n) => n.tagName === "TR" && n.classList.contains("topic-row"));
  assert(rows.length === 1, "initial topic row rendered");

  // 1) + 新增 creates 2nd topic row via POST
  document.getElementById("mt-name").value = "古典樂";
  document.getElementById("mt-query").value = "Mozart piano";
  document.getElementById("mt-min-dur").value = "120";
  document.getElementById("mt-max-dur").value = "3600";
  document.getElementById("mt-skip-live").checked = true;
  document.getElementById("mt-pinned").checked = true;
  await nodes["media-topic-form"].trigger("submit");
  rows = findAll(table, (n) => n.tagName === "TR" && n.classList.contains("topic-row"));
  assert(rows.length === 2, "second topic added via tfoot form");

  // Target row "既有主題"
  const row0 = rows.find((r) => findAll(r, (n) => n.classList.contains("topic-cell-name"))[0].value === "既有主題");
  assert(Boolean(row0), "located existing topic row");
  const pinCb = findAll(row0, (n) => n.type === "checkbox")[0];
  const skipCb = findAll(row0, (n) => n.type === "checkbox")[1];
  const nameInp = findAll(row0, (n) => n.classList.contains("topic-cell-name"))[0];
  const queryInp = findAll(row0, (n) => n.classList.contains("topic-cell-query"))[0];
  const minInp = findAll(row0, (n) => n.classList.contains("topic-cell-min"))[0];
  const maxInp = findAll(row0, (n) => n.classList.contains("topic-cell-max"))[0];
  const stEl = findAll(row0, (n) => n.classList.contains("alarm-cell-status"))[0];

  // 2) Client-side min > max blocks PATCH & shows inline error cue
  const beforePatches = patchCount;
  minInp.value = "2000";
  await minInp.trigger("change");
  assert(patchCount === beforePatches, "invalid min > max did not send PATCH");
  assert(row0.classList.contains("is-err") && stEl.textContent.includes("失敗"), "inline error cue shown");

  // Esc reverts durations cleanly
  await minInp.trigger("keydown", { key: "Escape", preventDefault() {} });
  assert(minInp.value === "30" && !row0.classList.contains("is-err"), "Escape reverted invalid duration");

  // 3) Valid inline edits via Enter / change / checkbox PATCH directly
  nameInp.value = "國際新聞";
  await nameInp.trigger("keydown", { key: "Enter", preventDefault() {} });
  assert(stEl.textContent === "✓ 已存", "topic_name Enter saved");

  queryInp.value = "全球頭條";
  await queryInp.trigger("blur");
  assert(stEl.textContent === "✓ 已存", "query_text blur saved");

  maxInp.value = "1500";
  await maxInp.trigger("change");
  pinCb.checked = true;
  await pinCb.trigger("change");
  skipCb.checked = false;
  await skipCb.trigger("change");

  // 4) Server duplicate conflict (409) rolls back offending input
  nameInp.value = "古典樂";
  await nameInp.trigger("change");
  assert(nameInp.value === "國際新聞", "409 conflict rolled back topic_name");
  assert(row0.classList.contains("is-err"), "row marked error on 409 conflict");

  // 5) Delete "古典樂" row removes it
  const rowCl = rows.find((r) => findAll(r, (n) => n.classList.contains("topic-cell-name"))[0].value === "古典樂");
  const delBtn = findAll(rowCl, (n) => n.classList.contains("topic-del-btn"))[0];
  await delBtn.trigger("click");
  rows = findAll(table, (n) => n.tagName === "TR" && n.classList.contains("topic-row"));
  assert(rows.length === 1, "row deleted from sheet");

  console.log("EXCEL_TOPIC_E2E_OK");
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
                res = subprocess.run(
                    [node, "-e", driver, base_url, static_dir, json.dumps({"token": tok, "csrf": ctx.csrf_token})],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertIn("EXCEL_TOPIC_E2E_OK", res.stdout)

                topics_after = rt.media_prefs.list_preferences(user.user_id)["topics"]
                self.assertEqual(len(topics_after), 1)
                self.assertEqual(topics_after[0]["topic_name"], "國際新聞")
                self.assertEqual(topics_after[0]["query_text"], "全球頭條")
                self.assertEqual(topics_after[0]["min_duration_s"], 30)
                self.assertEqual(topics_after[0]["max_duration_s"], 1500)
                self.assertTrue(topics_after[0]["pinned"])
                self.assertFalse(topics_after[0]["skip_live"])
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2.0)
                rt.close()


if __name__ == "__main__":
    unittest.main()
