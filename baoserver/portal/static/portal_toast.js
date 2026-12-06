/* Non-blocking auto-expiring coalescing toast stack (strict DOM APIs, zero unsafe sinks). */
(function () {
  const DEFAULT_MS = 4000;
  const MAX_TOASTS = 4;
  const active = new Map();

  function ensureStack() {
    if (typeof document === "undefined" || typeof document.createElement !== "function") return null;
    let stack = typeof document.getElementById === "function" ? document.getElementById("portal-toast-stack") : null;
    if (stack) return stack;
    if (!document.body || typeof document.body.appendChild !== "function") return null;
    stack = document.createElement("div");
    stack.id = "portal-toast-stack";
    stack.className = "portal-toast-stack";
    stack.setAttribute("aria-live", "polite");
    stack.setAttribute("aria-atomic", "false");
    document.body.appendChild(stack);
    return stack;
  }

  function dismissToast(key) {
    const entry = active.get(key);
    if (!entry) return;
    if (entry.timer && typeof clearTimeout === "function") clearTimeout(entry.timer);
    if (entry.node && typeof entry.node.remove === "function") entry.node.remove();
    active.delete(key);
  }

  function clearToasts() {
    for (const k of Array.from(active.keys())) dismissToast(k);
  }

  function buildBody(entry, opts) {
    const node = entry.node;
    const kind = opts.kind === "err" || opts.kind === "warn" || opts.kind === "ok" ? opts.kind : "info";
    node.className = `portal-toast portal-toast-${kind}`;
    node.setAttribute("role", kind === "err" ? "alert" : "status");
    node.replaceChildren();
    const msg = Object.assign(document.createElement("span"), { className: "portal-toast-msg", textContent: String(opts.message || "") });
    node.appendChild(msg);
    const acts = Object.assign(document.createElement("div"), { className: "portal-toast-actions" });
    if (opts.actionHref && opts.actionLabel) {
      acts.appendChild(Object.assign(document.createElement("a"), {
        className: "btn btn-sm btn-primary",
        href: String(opts.actionHref),
        textContent: String(opts.actionLabel),
      }));
    } else if (typeof opts.onAction === "function" && opts.actionLabel) {
      const aBtn = Object.assign(document.createElement("button"), {
        type: "button",
        className: "btn btn-sm btn-primary",
        textContent: String(opts.actionLabel),
      });
      aBtn.addEventListener("click", () => {
        dismissToast(entry.key);
        Promise.resolve(opts.onAction()).catch(() => {});
      });
      acts.appendChild(aBtn);
    }
    const closeBtn = Object.assign(document.createElement("button"), {
      type: "button",
      className: "btn btn-sm portal-toast-close",
    });
    const ic = globalThis.BaoPortalIcons;
    if (ic && typeof ic.setIconButton === "function") ic.setIconButton(closeBtn, "close", "", 14);
    else closeBtn.textContent = "×";
    closeBtn.setAttribute("aria-label", "關閉通知");
    closeBtn.addEventListener("click", () => dismissToast(entry.key));
    acts.appendChild(closeBtn);
    node.appendChild(acts);
  }

  function showToast(opts = {}) {
    const text = String(opts.message || "").trim();
    if (!text) return null;
    const stack = ensureStack();
    if (!stack) return null;
    const kind = opts.kind || "info";
    const key = String(opts.key || `${kind}:${text}`);
    const ms = Number.isFinite(Number(opts.durationMs)) ? Math.max(800, Number(opts.durationMs)) : DEFAULT_MS;

    let entry = active.get(key);
    if (entry) {
      if (entry.timer && typeof clearTimeout === "function") clearTimeout(entry.timer);
      entry.count += 1;
      const suffix = entry.count > 1 ? ` (×${entry.count})` : "";
      buildBody(entry, { ...opts, message: `${text}${suffix}` });
    } else {
      while (active.size >= MAX_TOASTS) {
        const oldestKey = active.keys().next().value;
        dismissToast(oldestKey);
      }
      const node = document.createElement("div");
      node.setAttribute("data-toast-key", key);
      entry = { key, node, count: 1, timer: null };
      buildBody(entry, opts);
      stack.appendChild(node);
      active.set(key, entry);
    }
    if (typeof setTimeout === "function") {
      entry.timer = setTimeout(() => dismissToast(key), ms);
    }
    return key;
  }

  globalThis.BaoPortalToast = { showToast, dismissToast, clearToasts };
})();
