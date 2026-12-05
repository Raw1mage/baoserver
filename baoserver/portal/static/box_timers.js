/* Countdown timers UI controller extracted from box_controls.js (A63). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  globalThis.initBoxTimers = function initBoxTimers(ctx) {
    const { timersPanel, statusEl, apiJson, setBanner, onReload } = ctx;
    let currentDevid = "";

    timersPanel.replaceChildren();
    timersPanel.appendChild(el("h3", null, "倒數計時器"));
    const form = el("form", "actions section-gap-sm");
    const secInp = Object.assign(document.createElement("input"), { type: "number", min: "1", max: "86400", value: "300", required: true });
    const lblInp = Object.assign(document.createElement("input"), { type: "text", placeholder: "計時用途（例如：泡麵 5 分鐘）", maxLength: 64 });
    const addBtn = Object.assign(el("button", "btn btn-sm btn-primary", "啟動計時（秒）"), { type: "submit" });
    for (const ch of [secInp, lblInp, addBtn]) form.appendChild(ch);

    const listDiv = el("div", "section-gap-sm");
    listDiv.id = "box-timers-list";
    timersPanel.appendChild(form);
    timersPanel.appendChild(listDiv);

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!currentDevid) return;
      try {
        await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/timers`, {
          method: "POST",
          body: JSON.stringify({ duration_sec: Number(secInp.value), label: lblInp.value }),
        });
        lblInp.value = "";
        setBanner(statusEl, "已新增倒數計時。");
        if (typeof onReload === "function") await onReload(currentDevid);
      } catch (err) {
        setBanner(statusEl, err.message || "新增計時器失敗", true);
      }
    });

    return {
      setDevid(devid) { currentDevid = devid || ""; },
      renderTimers(timers) {
        const box = document.getElementById("box-timers-list");
        if (!box) return;
        box.replaceChildren();
        const items = Array.isArray(timers) ? timers : [];
        if (!items.length) box.appendChild(el("p", "muted", "目前無進行中或歷史計時器。"));
        for (const tm of items) {
          const row = el("div", "cred-item");
          row.appendChild(el("span", null, `${tm.duration_sec}s · ${tm.status} · ${tm.label || "計時"} (${tm.fire_at})`));
          if (tm.status === "armed") {
            const canBtn = Object.assign(el("button", "btn btn-danger btn-sm", "取消"), { type: "button" });
            canBtn.addEventListener("click", async () => {
              try {
                await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/timers/${encodeURIComponent(tm.timer_id)}`, { method: "DELETE" });
                if (typeof onReload === "function") await onReload(currentDevid);
              } catch (err) {
                setBanner(statusEl, err.message || "取消計時器失敗", true);
              }
            });
            row.appendChild(canBtn);
          }
          box.appendChild(row);
        }
      },
    };
  };
})();
