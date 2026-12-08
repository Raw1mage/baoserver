/* Inline SVG icon factory, edge-anchored hover/focus/long-press tooltips & overflow menus (M3.1/M3.2). */
(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    menu: ["M3 6h18", "M3 12h18", "M3 18h18"],
    pin: ["M12 17v5", "M9 3h6l-1 6 3 3v2H7v-2l3-3-1-6z"],
    play: ["M6 4l14 8-14 8V4z"],
    pause: ["M6 4h4v16H6z", "M14 4h4v16h-4z"],
    prev: ["M19 20L9 12l10-8v16z", "M5 19V5"],
    next: ["M5 4l10 8-10 8V4z", "M19 5v14"],
    headphones: ["M3 18v-6a9 9 0 0 1 18 0v6", "M21 19a2 2 0 0 1-2 2h-1v-6h3z", "M3 19a2 2 0 0 0 2 2h1v-6H3z"],
    up: ["M12 19V5", "M5 12l7-7 7 7"],
    down: ["M12 5v14", "M19 12l-7 7-7-7"],
    trash: ["M3 6h18", "M8 6V4h8v2", "M19 6l-1 14H6L5 6", "M10 11v6", "M14 11v6"],
    alarm: ["M12 22a8 8 0 1 0 0-16 8 8 0 0 0 0 16z", "M12 10v4l2.5 1.5", "M5 3L2 6", "M19 3l3 3"],
    save: ["M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z", "M17 21v-8H7v8", "M7 3v5h8"],
    broadcast: ["M4.9 19.1C1 15.2 1 8.8 4.9 4.9", "M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5", "M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5", "M19.1 4.9C23 8.8 23 15.2 19.1 19.1", "M12 12a1 1 0 1 0 0-.01z"],
    stop: ["M6 6h12v12H6z"],
    more: ["M5 12h.01", "M12 12h.01", "M19 12h.01"],
    close: ["M18 6L6 18", "M6 6l12 12"],
    search: ["M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16z", "M21 21l-4.35-4.35"],
    plus: ["M12 5v14", "M5 12h14"],
    check: ["M20 6L9 17l-5-5"],
    copy: ["M9 9h11v11H9z", "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"],
    refresh: ["M21 12a9 9 0 1 1-3-6.7L21 8", "M21 3v5h-5"],
    mute: ["M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 5.84 1", "M19 10v2a7 7 0 0 1-11.9 4.95", "M12 19v3", "M2 2l20 20"],
    unmute: ["M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z", "M19 10v2a7 7 0 0 1-14 0v-2", "M12 19v3"],
    sun: ["M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", "M12 2v2", "M12 20v2", "M4.9 4.9l1.4 1.4", "M17.7 17.7l1.4 1.4", "M2 12h2", "M20 12h2"],
    moon: ["M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"],
    chevronDown: ["M6 9l6 6 6-6"],
    chevronUp: ["M18 15l-6-6-6 6"],
  };
  let bound = false, activeLongPress = null, pressTimer = null, pressOrigin = null;

  function createIcon(name, size = 16) {
    const paths = ICONS[name] || ICONS.more;
    if (typeof document === "undefined" || typeof document.createElementNS !== "function") {
      const fb = document.createElement("span"); fb.setAttribute("aria-hidden", "true"); return fb;
    }
    const svg = document.createElementNS(SVG_NS, "svg");
    const s = String(size || 16);
    for (const [k, v] of [["viewBox", "0 0 24 24"], ["width", s], ["height", s], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "2"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"], ["data-icon", String(name || "more")]]) svg.setAttribute(k, v);
    for (const d of paths) {
      const p = document.createElementNS(SVG_NS, "path"); p.setAttribute("d", d); svg.appendChild(p);
    }
    return svg;
  }

  function syncTooltipAlign(el) {
    if (!el || typeof el.getBoundingClientRect !== "function" || typeof window === "undefined") return;
    const r = el.getBoundingClientRect(), vw = Number(window.innerWidth || 1280), vh = Number(window.innerHeight || 800);
    const txt = typeof el.getAttribute === "function" ? String(el.getAttribute("data-tooltip") || "") : "";
    const estWidth = Math.max(150, Math.min(270, txt.length * 13 + 24));
    const half = Math.ceil(estWidth / 2);
    const rowGroup = typeof el.closest === "function" ? el.closest(".history-row-actions, .preview-track-row .actions, td.col-act") : null;
    const align = (r.right + half > vw - 12 || (rowGroup && r.right - estWidth >= 12)) ? "end" : r.left - half < 12 ? "start" : "center";
    el.setAttribute("data-tooltip-align", align);
    if (r.bottom !== undefined && r.top !== undefined) {
      if (r.bottom + 44 > vh && r.top > 48) el.setAttribute("data-tooltip-pos", "top");
      else if (typeof el.removeAttribute === "function") el.removeAttribute("data-tooltip-pos");
    }
  }

  function clearLongPress() {
    if (pressTimer && typeof clearTimeout === "function") clearTimeout(pressTimer);
    pressTimer = null; pressOrigin = null;
    if (activeLongPress && typeof activeLongPress.removeAttribute === "function") activeLongPress.removeAttribute("data-tooltip-open");
    activeLongPress = null;
  }

  function closeOverflows(target, focusSummary) {
    if (typeof document.querySelectorAll !== "function") return;
    document.querySelectorAll("details.action-overflow[open]").forEach((d) => {
      if (target && typeof d.contains === "function" && d.contains(target)) return;
      d.open = false;
      if (focusSummary) {
        const sm = typeof d.querySelector === "function" ? d.querySelector("summary") : null;
        if (sm && typeof sm.focus === "function") sm.focus();
      }
    });
  }

  function initGlobalBindings() {
    if (bound || typeof document === "undefined" || typeof document.addEventListener !== "function") return;
    bound = true;
    const alignEv = (ev) => {
      const t = ev && ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-tooltip]") : null;
      if (t) syncTooltipAlign(t);
    };
    document.addEventListener("pointerenter", alignEv, true);
    document.addEventListener("focusin", alignEv);
    const startHold = (ev) => {
      const t = ev && ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-tooltip]") : null;
      if (!t || (ev.pointerType && ev.pointerType !== "touch")) return;
      clearLongPress();
      const pt = ev.touches ? ev.touches[0] : ev;
      pressOrigin = pt ? { x: Number(pt.clientX || 0), y: Number(pt.clientY || 0) } : null;
      if (typeof setTimeout === "function") pressTimer = setTimeout(() => { syncTooltipAlign(t); t.setAttribute("data-tooltip-open", "1"); activeLongPress = t; pressTimer = setTimeout(clearLongPress, 2400); }, 460);
    };
    document.addEventListener("touchstart", startHold, { passive: true });
    document.addEventListener("pointerdown", (ev) => { if (ev.pointerType === "touch") startHold(ev); closeOverflows(ev.target, false); }, { passive: true });
    document.addEventListener("touchmove", (ev) => {
      if (!pressTimer || !pressOrigin || !ev.touches || !ev.touches[0]) return;
      if (Math.hypot(ev.touches[0].clientX - pressOrigin.x, ev.touches[0].clientY - pressOrigin.y) > 10) clearLongPress();
    }, { passive: true });
    for (const evt of ["touchend", "touchcancel", "scroll"]) document.addEventListener(evt, clearLongPress, { passive: true });
    document.addEventListener("click", (ev) => closeOverflows(ev.target, false));
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeOverflows(null, true); });
  }

  function attachTooltip(el, label) {
    if (!el || !label) return el;
    initGlobalBindings();
    const txt = String(label);
    const prevTip = typeof el.getAttribute === "function" ? el.getAttribute("data-tooltip") : null;
    const curAria = typeof el.getAttribute === "function" ? el.getAttribute("aria-label") : null;
    if (typeof el.removeAttribute === "function") el.removeAttribute("title");
    el.setAttribute("data-tooltip", txt);
    if (!curAria || (prevTip && curAria === prevTip)) el.setAttribute("aria-label", txt);
    return el;
  }

  function setIconButton(btn, iconName, label, size = 16) {
    if (!btn) return btn;
    btn.replaceChildren(createIcon(iconName, size));
    if (label !== undefined && label !== null && label !== "") {
      const span = document.createElement("span");
      span.textContent = String(label);
      btn.appendChild(span);
    }
    return btn;
  }

  function makeOverflowMenu(items, label = "更多操作") {
    initGlobalBindings();
    const det = document.createElement("details");
    det.className = "action-overflow";
    const sum = document.createElement("summary");
    sum.className = "action-overflow-trigger";
    sum.setAttribute("aria-label", label);
    sum.setAttribute("data-tooltip-align", "end");
    attachTooltip(sum, label);
    sum.appendChild(createIcon("more", 16));
    const menu = document.createElement("div");
    menu.className = "action-overflow-menu";
    menu.setAttribute("role", "menu");
    for (const it of items || []) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = `btn btn-sm ${it.className || ""}`.trim();
      b.setAttribute("role", "menuitem");
      if (it.disabled) b.disabled = true;
      b.textContent = String(it.label || "");
      b.addEventListener("click", () => { det.open = false; return typeof it.onClick === "function" ? it.onClick(b) : undefined; });
      menu.appendChild(b);
    }
    det.addEventListener("toggle", () => {
      if (!det.open) return;
      if (typeof document.querySelectorAll === "function") document.querySelectorAll("details.action-overflow[open]").forEach((other) => { if (other !== det) other.open = false; });
      const first = typeof menu.querySelector === "function" ? menu.querySelector("button:not(:disabled)") : null;
      if (first && typeof first.focus === "function") first.focus();
    });
    det.appendChild(sum); det.appendChild(menu);
    return det;
  }

  initGlobalBindings();
  globalThis.BaoPortalIcons = { createIcon, setIconButton, attachTooltip, makeOverflowMenu };
})();
