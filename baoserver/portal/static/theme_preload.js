/* Synchronous head preload for dual theme and 12-24px font scale (zero FOUC, zero inline style). */
(function () {
  const THEME_KEY = "bao_theme", FONT_KEY = "bao_font_px";
  const ALLOWED = { auto: true, light: true, dark: true };
  const read = (k) => { try { return typeof window !== "undefined" && window.localStorage ? window.localStorage.getItem(k) : null; } catch (_) { return null; } };
  const write = (k, v) => { try { if (typeof window !== "undefined" && window.localStorage) window.localStorage.setItem(k, String(v)); } catch (_) {} };
  const normTheme = (r) => { const c = String(r || "").trim().toLowerCase(); return ALLOWED[c] ? c : "auto"; };
  const clampPx = (r) => { const n = Number.parseInt(String(r ?? ""), 10); return Number.isFinite(n) ? Math.max(12, Math.min(24, n)) : 16; };
  function resolveTheme(pref) {
    if (pref === "light" || pref === "dark") return pref;
    const mq = typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    return mq && mq.matches ? "dark" : "light";
  }
  function applyThemePref(pref, persist) {
    const clean = normTheme(pref), root = typeof document !== "undefined" ? document.documentElement : null;
    if (root && root.dataset) { root.dataset.themePref = clean; root.dataset.theme = resolveTheme(clean); }
    if (persist) write(THEME_KEY, clean);
    return clean;
  }
  function applyFontPx(rawPx, persist) {
    const px = clampPx(rawPx), root = typeof document !== "undefined" ? document.documentElement : null;
    if (root && root.dataset) root.dataset.fontPx = String(px);
    if (persist) write(FONT_KEY, String(px));
    return px;
  }
  applyThemePref(read(THEME_KEY), false);
  applyFontPx(read(FONT_KEY), false);
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (mq && typeof mq.addEventListener === "function") {
      mq.addEventListener("change", () => { if (normTheme(read(THEME_KEY)) === "auto") applyThemePref("auto", false); });
    }
  }
  globalThis.BaoPortalTheme = {
    readThemePref: () => normTheme(read(THEME_KEY)),
    readFontPx: () => clampPx(read(FONT_KEY)),
    clampFontPx: clampPx, applyThemePref, applyFontPx,
  };
})();
