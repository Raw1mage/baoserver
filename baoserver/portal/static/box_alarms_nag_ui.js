/* Dual-mode alarm UI helpers: mode/cadence cell + active nag acknowledgement banner (A4). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function setVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible) node.classList.remove("hidden");
    else node.classList.add("hidden");
  }

  function clampInt(v, lo, hi, fallback) {
    const n = parseInt(String(v ?? ""), 10);
    return Number.isFinite(n) ? Math.max(lo, Math.min(hi, n)) : fallback;
  }

  function normalizeNagFields(src) {
    const s = src || {};
    return {
      alarm_mode: s.alarm_mode === "nag" ? "nag" : "announce",
      nag_interval_s: clampInt(s.nag_interval_s, 15, 300, 60),
      nag_max_attempts: clampInt(s.nag_max_attempts, 1, 30, 10),
      override_dnd: Boolean(s.override_dnd),
    };
  }

  function buildModeCell({ initial, formId = "", modeId = "", intId = "", maxId = "", dndId = "", onCommit = null }) {
    const cur = normalizeNagFields(initial);
    const td = el("td", "col-mode");
    const modeSel = Object.assign(el("select", "alarm-cell-select alarm-cell-mode"), { id: modeId || "" });
    modeSel.setAttribute("aria-label", "鬧鐘行為模式");
    if (formId) modeSel.setAttribute("form", formId);
    modeSel.appendChild(new Option("報時型", "announce"));
    modeSel.appendChild(new Option("催促型", "nag"));
    modeSel.value = cur.alarm_mode;

    const optsWrap = el("div", "alarm-nag-opts");
    const intInp = Object.assign(el("input", "alarm-cell-input alarm-nag-num"), {
      id: intId || "", type: "number", min: "15", max: "300", step: "5", value: String(cur.nag_interval_s), title: "催促間隔秒數（15–300）",
    });
    intInp.setAttribute("aria-label", "催促間隔秒數");
    if (formId) intInp.setAttribute("form", formId);

    const maxInp = Object.assign(el("input", "alarm-cell-input alarm-nag-num"), {
      id: maxId || "", type: "number", min: "1", max: "30", step: "1", value: String(cur.nag_max_attempts), title: "最大催促次數（1–30）",
    });
    maxInp.setAttribute("aria-label", "最大催促次數");
    if (formId) maxInp.setAttribute("form", formId);

    const dndLbl = el("label", "alarm-nag-dnd");
    const dndCb = Object.assign(el("input", "alarm-cell-check"), {
      id: dndId || "", type: "checkbox", checked: cur.override_dnd,
    });
    dndCb.setAttribute("aria-label", "略過勿擾時段");
    if (formId) dndCb.setAttribute("form", formId);
    dndLbl.appendChild(dndCb);
    dndLbl.appendChild(document.createTextNode("略過勿擾"));

    const rowInterval = el("div", "alarm-nag-row");
    rowInterval.appendChild(el("span", "alarm-nag-lbl", "間隔"));
    rowInterval.appendChild(intInp);
    rowInterval.appendChild(el("span", "alarm-nag-unit", "秒"));
    const rowMax = el("div", "alarm-nag-row");
    rowMax.appendChild(el("span", "alarm-nag-lbl", "上限"));
    rowMax.appendChild(maxInp);
    rowMax.appendChild(el("span", "alarm-nag-unit", "次"));
    optsWrap.appendChild(rowInterval);
    optsWrap.appendChild(rowMax);
    optsWrap.appendChild(dndLbl);

    const syncVisibility = () => setVisible(optsWrap, modeSel.value === "nag");
    syncVisibility();

    const readValues = () => ({
      alarm_mode: modeSel.value === "nag" ? "nag" : "announce",
      nag_interval_s: clampInt(intInp.value, 15, 300, 60),
      nag_max_attempts: clampInt(maxInp.value, 1, 30, 10),
      override_dnd: Boolean(dndCb.checked),
    });

    const applyValues = (vals) => {
      const n = normalizeNagFields(vals);
      modeSel.value = n.alarm_mode;
      intInp.value = String(n.nag_interval_s);
      maxInp.value = String(n.nag_max_attempts);
      dndCb.checked = n.override_dnd;
      syncVisibility();
    };

    if (typeof onCommit === "function") {
      modeSel.addEventListener("change", () => { syncVisibility(); onCommit(readValues()); });
      intInp.addEventListener("change", () => { intInp.value = String(clampInt(intInp.value, 15, 300, 60)); onCommit(readValues()); });
      maxInp.addEventListener("change", () => { maxInp.value = String(clampInt(maxInp.value, 1, 30, 10)); onCommit(readValues()); });
      dndCb.addEventListener("change", () => onCommit(readValues()));
    } else {
      modeSel.addEventListener("change", syncVisibility);
    }

    td.appendChild(modeSel);
    td.appendChild(optsWrap);
    return { td, modeSel, intInp, maxInp, dndCb, readValues, applyValues };
  }

  function renderActiveNagBanner(ctx) {
    const { container, devid, activeNags, statusEl, apiJson, setBanner, runBusy, onAcked } = ctx || {};
    if (!container) return;
    container.replaceChildren();
    const list = Array.isArray(activeNags) ? activeNags : [];
    if (!devid || !list.length) {
      setVisible(container, false);
      return;
    }
    setVisible(container, true);
    for (const nag of list) {
      const item = el("div", "alarm-nag-item");
      const desc = nag.label || nag.ringtone_title || "";
      const title = desc ? `${desc}（${nag.time_hhmm || ""}）` : (nag.time_hhmm || nag.alarm_id);
      item.appendChild(el("span", "alarm-nag-text", `催促提醒中：${title}（第 ${nag.attempt_count || 1}/${nag.nag_max_attempts || 10} 次）`));
      const stopBtn = Object.assign(el("button", "btn btn-sm btn-danger alarm-nag-ack-btn"), { type: "button" });
      const ic = globalThis.BaoPortalIcons;
      if (ic && typeof ic.setIconButton === "function") ic.setIconButton(stopBtn, "stop", "停止催促", 15);
      else stopBtn.textContent = "停止催促";
      stopBtn.setAttribute("data-ack-alarm-id", String(nag.alarm_id || ""));
      stopBtn.addEventListener("click", () => runBusy(stopBtn, "停止中…", async () => {
        try {
          await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/alarms/${encodeURIComponent(nag.alarm_id)}/ack`, {
            method: "POST", body: JSON.stringify({}),
          });
          setBanner(statusEl, `已停止「${title}」催促提醒。`);
          if (typeof onAcked === "function") await onAcked(devid);
        } catch (err) {
          setBanner(statusEl, (err && err.message) || "停止催促失敗", true);
        }
      }));
      item.appendChild(stopBtn);
      container.appendChild(item);
    }
  }

  globalThis.BaoAlarmNagUi = { normalizeNagFields, buildModeCell, renderActiveNagBanner };
})();