// Settings form dirty-state tracker & paired Save/Cancel bar controller (DOM-only, zero HTML sinks).
(function () {
  function serializeSnapshot(snap) {
    return JSON.stringify(snap);
  }

  globalThis.createSettingsDirtyController = function createSettingsDirtyController(deps) {
    const {
      form,
      actionsEl,
      hintEl,
      cancelBtn,
      saveBtn,
      statusEl,
      selectEl,
      setVisible,
      setBanner,
      getSelectedVoice,
      syncVoiceControls,
      syncAllCausalVisibility,
    } = deps;

    let baselineSnap = null;
    let baselineKey = "";

    function getControlValue(id, fallback) {
      const node = document.getElementById(id);
      if (!node) return fallback;
      return node.value !== undefined && node.value !== null ? String(node.value) : fallback;
    }

    function setControlValue(id, val) {
      const node = document.getElementById(id);
      if (node) node.value = val !== undefined && val !== null ? String(val) : "";
    }

    function getCheckboxValue(id, fallback) {
      const node = document.getElementById(id);
      return node ? Boolean(node.checked) : Boolean(fallback);
    }

    function setCheckboxValue(id, checked) {
      const node = document.getElementById(id);
      if (node) node.checked = Boolean(checked);
    }

    function collectZeroAiMap() {
      const out = {};
      if (typeof document.querySelectorAll !== "function") return out;
      const nodes = Array.from(document.querySelectorAll("[data-zai-key]") || []);
      nodes.sort((a, b) =>
        String(a.getAttribute("data-zai-key") || "").localeCompare(
          String(b.getAttribute("data-zai-key") || "")
        )
      );
      for (const cb of nodes) {
        const k = cb.getAttribute && cb.getAttribute("data-zai-key");
        if (k) out[k] = Boolean(cb.checked);
      }
      return out;
    }

    function hasNode(id) {
      return typeof document.getElementById === "function" && Boolean(document.getElementById(id));
    }

    function hasZeroAiControls() {
      return typeof document.querySelectorAll === "function" && document.querySelectorAll("[data-zai-key]").length > 0;
    }

    function collectSnapshot() {
      const voiceSel = document.getElementById("tts_voice_select");
      const voiceCustom = document.getElementById("tts_voice_custom");
      const snap = {};
      if (hasNode("nickname")) snap.nickname = getControlValue("nickname", "");
      if (hasNode("llm_slot_id")) {
        snap.llm_slot_id = getControlValue("llm_slot_id", "none") || "none";
        snap.llm_model = getControlValue("llm_model", "");
        snap.default_county = getControlValue("default_county", "臺北市") || "臺北市";
        snap.system_prompt = getControlValue("system_prompt", "");
        snap.max_history_turns = String(getControlValue("max_history_turns", "10") || "10");
      }
      if (hasNode("llm_provider")) {
        snap.llm_provider = getControlValue("llm_provider", "auto") || "auto";
      }
      if (hasNode("tts_provider")) {
        snap.tts_provider = getControlValue("tts_provider", "sherpa_local") || "sherpa_local";
        snap.tts_slot_id = getControlValue("tts_slot_id", "none") || "none";
        snap.tts_voice = typeof getSelectedVoice === "function" ? String(getSelectedVoice() || "") : "";
        snap.tts_voice_select = voiceSel ? String(voiceSel.value || "") : "";
        snap.tts_voice_custom = voiceCustom ? String(voiceCustom.value || "") : "";
        snap.tts_speed = String(getControlValue("tts_speed", "1") || "1");
        snap.locale = getControlValue("locale", "zh-TW") || "zh-TW";
      }
      if (hasZeroAiControls() || hasNode("clock_24h") || hasNode("save_history")) {
        snap.save_history = getCheckboxValue("save_history", false);
        snap.clock_24h = getCheckboxValue("clock_24h", true);
        snap.zero_ai_controls = collectZeroAiMap();
      }
      if (hasNode("dnd_enabled")) {
        snap.dnd_config = {
          enabled: getCheckboxValue("dnd_enabled", false),
          start_hhmm: getControlValue("dnd_start_hhmm", "23:00"),
          end_hhmm: getControlValue("dnd_end_hhmm", "07:00"),
        };
      }
      return snap;
    }

    function readFormPayload() {
      const s = collectSnapshot();
      const out = {};
      if (Object.prototype.hasOwnProperty.call(s, "nickname")) out.nickname = s.nickname;
      if (Object.prototype.hasOwnProperty.call(s, "llm_slot_id")) {
        out.llm_slot_id = s.llm_slot_id;
        out.llm_model = s.llm_model;
        out.default_county = s.default_county;
        out.system_prompt = s.system_prompt;
        out.max_history_turns = Number(s.max_history_turns);
      }
      if (Object.prototype.hasOwnProperty.call(s, "llm_provider")) out.llm_provider = s.llm_provider;
      if (Object.prototype.hasOwnProperty.call(s, "tts_provider")) {
        out.tts_provider = s.tts_provider;
        out.tts_slot_id = s.tts_slot_id;
        out.tts_voice = s.tts_voice || "Kore";
        out.tts_speed = Number(s.tts_speed);
        out.locale = s.locale;
      }
      if (Object.prototype.hasOwnProperty.call(s, "zero_ai_controls")) {
        out.save_history = s.save_history;
        out.clock_24h = s.clock_24h;
        out.zero_ai_controls = s.zero_ai_controls;
      }
      if (Object.prototype.hasOwnProperty.call(s, "dnd_config")) out.dnd_config = s.dnd_config;
      return out;
    }

    function applySettingsToDom(s) {
      const cfg = s || {};
      setControlValue("nickname", cfg.nickname || "");
      setControlValue("llm_slot_id", cfg.llm_slot_id || "none");
      setControlValue("tts_provider", cfg.tts_provider || "sherpa_local");
      setControlValue("tts_slot_id", cfg.tts_slot_id || "none");
      if (typeof syncVoiceControls === "function") {
        syncVoiceControls(cfg.tts_voice || "Kore");
      }
      setControlValue("tts_speed", cfg.tts_speed ?? 1.0);
      setControlValue("llm_provider", cfg.llm_provider || "auto");
      setControlValue("llm_model", cfg.llm_model || "");
      setControlValue("default_county", cfg.default_county || "臺北市");
      setControlValue("system_prompt", cfg.system_prompt || "");
      setCheckboxValue("save_history", Boolean(cfg.save_history));
      setControlValue("max_history_turns", cfg.max_history_turns ?? 10);
      setControlValue("locale", cfg.locale || "zh-TW");
      setCheckboxValue("clock_24h", cfg.clock_24h !== false);
      const zctl = cfg.zero_ai_controls || {};
      if (typeof document.querySelectorAll === "function") {
        document.querySelectorAll("[data-zai-key]").forEach((cb) => {
          const k = cb.getAttribute && cb.getAttribute("data-zai-key");
          if (k) cb.checked = zctl[k] !== false;
        });
      }
      const dnd = cfg.dnd_config || {};
      setCheckboxValue("dnd_enabled", Boolean(dnd.enabled));
      setControlValue("dnd_start_hhmm", dnd.start_hhmm || "23:00");
      setControlValue("dnd_end_hhmm", dnd.end_hhmm || "07:00");
    }

    function restoreFocusIfHidden() {
      if (!actionsEl || typeof document.activeElement !== "object" || !document.activeElement) return;
      const inside =
        (typeof actionsEl.contains === "function" && actionsEl.contains(document.activeElement)) ||
        document.activeElement === cancelBtn ||
        document.activeElement === saveBtn;
      if (!inside) return;
      const fallback =
        (typeof document.querySelector === "function" &&
          document.querySelector('.tab-btn[aria-selected="true"]')) ||
        selectEl ||
        null;
      if (fallback && typeof fallback.focus === "function") {
        fallback.focus();
      }
    }

    function applyDirtyUi(dirty) {
      if (!dirty) restoreFocusIfHidden();
      setVisible(actionsEl, dirty);
      setVisible(hintEl, dirty);
      if (form && form.classList) {
        if (dirty) form.classList.add("is-dirty");
        else form.classList.remove("is-dirty");
      }
    }

    function evaluate() {
      if (!baselineKey) {
        applyDirtyUi(false);
        return false;
      }
      const dirty = serializeSnapshot(collectSnapshot()) !== baselineKey;
      applyDirtyUi(dirty);
      return dirty;
    }

    function captureBaseline() {
      baselineSnap = collectSnapshot();
      baselineKey = serializeSnapshot(baselineSnap);
      applyDirtyUi(false);
    }

    function resetToBaseline() {
      if (baselineSnap) {
        applySettingsToDom(baselineSnap);
        const voiceSel = document.getElementById("tts_voice_select");
        const voiceCustom = document.getElementById("tts_voice_custom");
        if (voiceSel && baselineSnap.tts_voice_select) {
          voiceSel.value = baselineSnap.tts_voice_select;
        }
        if (voiceCustom) {
          voiceCustom.value = baselineSnap.tts_voice_custom || "";
        }
      }
      if (typeof syncAllCausalVisibility === "function") {
        syncAllCausalVisibility();
      }
      if (typeof setBanner === "function") {
        if (statusEl) setBanner(statusEl, "");
        const boxStatusEl = document.getElementById("box-settings-status");
        if (boxStatusEl) setBanner(boxStatusEl, "");
      }
      captureBaseline();
    }

    const trackedIds = [
      "nickname", "llm_slot_id", "tts_provider", "tts_slot_id",
      "tts_voice_select", "tts_voice_custom", "tts_speed",
      "llm_provider", "llm_model", "default_county", "system_prompt",
      "max_history_turns", "locale", "clock_24h", "save_history",
      "dnd_enabled", "dnd_start_hhmm", "dnd_end_hhmm",
    ];
    for (const id of trackedIds) {
      const node = document.getElementById(id);
      if (node && typeof node.addEventListener === "function") {
        node.addEventListener("input", evaluate);
        node.addEventListener("change", evaluate);
      }
    }
    if (typeof document.querySelectorAll === "function") {
      document.querySelectorAll("[data-zai-key]").forEach((cb) => {
        if (cb && typeof cb.addEventListener === "function") {
          cb.addEventListener("change", evaluate);
        }
      });
    }
    if (cancelBtn && typeof cancelBtn.addEventListener === "function") {
      cancelBtn.addEventListener("click", resetToBaseline);
    }

    applyDirtyUi(false);

    return {
      readFormPayload,
      applySettingsToDom,
      captureBaseline,
      evaluate,
      resetToBaseline,
      isDirty: () => Boolean(baselineKey) && serializeSnapshot(collectSnapshot()) !== baselineKey,
    };
  };
})();
