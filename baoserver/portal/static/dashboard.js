// Strict DOM-only task-first Dashboard & Onboarding controller for /portal/ (zero HTML sinks).
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  const MQTT_UNREADY_GUIDANCE =
    "這台音箱尚未連上遠端發聲服務，無法從網頁直接遙控說話；您可以先對著音箱說「小豹小豹，今天幾點」測試基本功能，或前往「鬧鐘與排程」確認連線。";

  function setWarnBanner(target, msg) {
    if (!target) return;
    target.textContent = msg;
    target.className = "status-banner warn";
  }

  function formatSpeakError(err, sharedFormat) {
    const shared = sharedFormat || (globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.formatMqttError);
    if (typeof shared === "function") return shared(err, { context: "onboarding" });
    const rawMsg = String((err && err.message) || "");
    if ((err && err.status === 409) || /mqtt|unreachable|downlink|broker|not active|offline/i.test(rawMsg)) {
      return MQTT_UNREADY_GUIDANCE;
    }
    if (rawMsg && /[\u4e00-\u9fff]/.test(rawMsg)) return rawMsg;
    return "音箱目前無法從遠端播放語音，請確認音箱已開機並連網，或前往「鬧鐘與排程」檢查連線狀態。";
  }

  function makePill(text, clsName) {
    return el("span", `badge ${clsName || "badge-off"}`, text);
  }

  function aiPillInfo(llmSource) {
    if (!llmSource || llmSource === "zero_ai") return ["🤖 AI 對話：免費本機模式", "badge-off"];
    if (llmSource === "blocked_byok_required") return ["🤖 AI 對話：需檢查金鑰", "badge-warn"];
    return ["🤖 AI 對話：已啟用", "badge-byok"];
  }

  function ttsPillInfo(ttsSource) {
    if (!ttsSource || ttsSource === "sherpa_local") return ["🔊 語音：免費本機語音", "badge-ok"];
    if (ttsSource === "blocked_byok_required") return ["🔊 語音：需設定金鑰", "badge-warn"];
    return ["🔊 語音：雲端音色", "badge-byok"];
  }

  globalThis.initDashboardPage = function initDashboardPage(deps) {
    const { apiJson, setBanner, withButtonBusy, formatMqttError } = deps;
    const runBusy = (btn, busyText, fn) =>
      typeof withButtonBusy === "function" ? withButtonBusy(btn, busyText, fn) : fn();

    const listEl = document.getElementById("device-grid");
    const statusEl = document.getElementById("dashboard-status");
    const onboardDetails = document.getElementById("onboarding-details");
    const onboardSummary = document.getElementById("onboarding-summary");
    const toggleOnboardPairBtn = document.getElementById("toggle-onboarding-pair-btn");
    const pairForm = document.getElementById("pair-form");
    const pairStatus = document.getElementById("pair-status");
    const pairInput = document.getElementById("pair_code");

    const onboardSelect = document.getElementById("onboarding-device-select");
    const onboardText = document.getElementById("onboarding-speak-text");
    const onboardSpeakBtn = document.getElementById("onboarding-test-speak-btn");
    const onboardSpeakStatus = document.getElementById("onboarding-speak-status");
    const onboardSettingsLink = document.getElementById("onboarding-settings-link");
    if (!listEl) return;

    let cachedDevices = [];
    let userToggledOnboarding = false;

    if (onboardSummary) {
      onboardSummary.addEventListener("click", () => {
        userToggledOnboarding = true;
      });
    }
    if (toggleOnboardPairBtn && onboardDetails) {
      toggleOnboardPairBtn.addEventListener("click", () => {
        userToggledOnboarding = true;
        onboardDetails.open = true;
        if (pairInput && typeof pairInput.focus === "function") pairInput.focus();
        if (typeof onboardDetails.scrollIntoView === "function") {
          onboardDetails.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      });
    }

    function syncOnboardingCollapsible(devices) {
      if (!onboardDetails) return;
      const count = Array.isArray(devices) ? devices.length : 0;
      if (toggleOnboardPairBtn) {
        toggleOnboardPairBtn.textContent = count > 0 ? "＋ 配對另一台音箱" : "展開／收合新手引導與配對";
      }
      if (!userToggledOnboarding) {
        onboardDetails.open = count === 0;
      }
    }

    function syncOnboardingTarget() {
      if (!onboardSelect) return;
      const devid = onboardSelect.value;
      if (onboardSettingsLink) {
        onboardSettingsLink.href = devid
          ? `/portal/alarms?devid=${encodeURIComponent(devid)}`
          : "/portal/alarms";
      }
      const devObj = cachedDevices.find((d) => d.devid === devid) || null;
      const mqttReady = Boolean(devObj && devObj.mqtt_online);
      if (!devObj) {
        if (onboardSpeakBtn) {
          onboardSpeakBtn.disabled = true;
          onboardSpeakBtn.textContent = "🔊 讓音箱說一句話";
        }
        setWarnBanner(onboardSpeakStatus, "配對並連上第一台音箱後，就能在這裡按按鈕測試發聲。");
        return;
      }
      if (!mqttReady) {
        if (onboardSpeakBtn) {
          onboardSpeakBtn.disabled = true;
          onboardSpeakBtn.textContent = "遠端發聲尚未就緒";
        }
        setWarnBanner(onboardSpeakStatus, MQTT_UNREADY_GUIDANCE);
        return;
      }
      if (onboardSpeakBtn) {
        onboardSpeakBtn.disabled = false;
        onboardSpeakBtn.textContent = "🔊 讓音箱說一句話";
      }
      if (onboardSpeakStatus && onboardSpeakStatus.className === "status-banner warn") {
        setBanner(onboardSpeakStatus, "");
      }
    }

    function syncOnboardingDevices(devices) {
      cachedDevices = Array.isArray(devices) ? devices : [];
      if (!onboardSelect) return;
      const prev = onboardSelect.value;
      onboardSelect.replaceChildren();
      if (!cachedDevices.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "尚未配對音箱（請先完成步驟 2）";
        onboardSelect.appendChild(opt);
        onboardSelect.value = "";
        syncOnboardingTarget();
        return;
      }
      for (const dev of cachedDevices) {
        const opt = document.createElement("option");
        opt.value = dev.devid;
        const label = dev.nickname ? `${dev.nickname} (${dev.devid})` : dev.devid;
        const readyTag = dev.mqtt_online
          ? "可遠端試說話"
          : dev.online
          ? "語音已連線（遠端推播未就緒）"
          : "離線";
        opt.textContent = `${label} · ${readyTag}`;
        onboardSelect.appendChild(opt);
      }
      if (prev && cachedDevices.some((d) => d.devid === prev)) {
        onboardSelect.value = prev;
      } else {
        onboardSelect.value = cachedDevices[0].devid;
      }
      syncOnboardingTarget();
    }

    if (onboardSelect) {
      onboardSelect.addEventListener("change", syncOnboardingTarget);
    }

    if (onboardSpeakBtn) {
      onboardSpeakBtn.addEventListener("click", async () => {
        const devid = onboardSelect ? onboardSelect.value : "";
        if (!devid) {
          setBanner(onboardSpeakStatus, "請先在步驟 2 配對一台音箱，再測試說話。", true);
          return;
        }
        const txt = onboardText
          ? String(onboardText.value || "").trim() || "哈囉，我是小豹音箱，已經準備好為您服務！"
          : "哈囉，我是小豹音箱，已經準備好為您服務！";
        setBanner(onboardSpeakStatus, "");
        await runBusy(onboardSpeakBtn, "正在請音箱說話…", async () => {
          try {
            await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/mqtt/speak`, {
              method: "POST",
              body: { text: txt },
            });
            setBanner(onboardSpeakStatus, "已送出語音測試指令！若音箱就在身邊，現在應該已經開口說話。");
          } catch (err) {
            setBanner(onboardSpeakStatus, formatSpeakError(err, formatMqttError), true);
          }
        });
      });
    }

    async function loadDevices() {
      try {
        const data = await apiJson("/api/portal/devices");
        const devices = data.devices || [];
        syncOnboardingCollapsible(devices);
        syncOnboardingDevices(devices);
        listEl.replaceChildren();
        if (devices.length === 0) {
          const empty = el("div", "card", "尚未綁定任何音箱。請對音箱說「配對」，並在上方輸入 6 位數配對碼。");
          listEl.appendChild(empty);
          return;
        }
        for (const dev of devices) {
          const card = el("div", "card");
          const head = el("div", "card-head");
          const title = el("strong", null, dev.nickname || `小豹音箱 (${dev.devid})`);
          const isOnline = Boolean(dev.online || dev.mqtt_online);
          const connLabel = dev.mqtt_online
            ? "🟢 已連線（可遠端發聲）"
            : dev.online
            ? "🟢 語音已連線（遠端推播未就緒）"
            : "⚪ 尚未上線";
          const connPill = makePill(connLabel, isOnline ? "badge-ok" : "badge-off");
          head.appendChild(title);
          head.appendChild(connPill);
          card.appendChild(head);

          const pills = el("div", "pill-row");
          const [aiTxt, aiCls] = aiPillInfo(dev.llm_source);
          const [ttsTxt, ttsCls] = ttsPillInfo(dev.tts_source);
          pills.appendChild(makePill(aiTxt, aiCls));
          pills.appendChild(makePill(ttsTxt, ttsCls));
          card.appendChild(pills);

          const actions = el("div", "actions section-gap-sm");
          const alarmsLink = el("a", "btn btn-primary btn-sm", "鬧鐘與排程");
          alarmsLink.href = `/portal/alarms?devid=${encodeURIComponent(dev.devid)}`;
          const histLink = el("a", "btn btn-sm", "對話紀錄");
          histLink.href = `/portal/history?devid=${encodeURIComponent(dev.devid)}`;
          const setLink = el("a", "btn btn-sm", "音箱設定");
          setLink.href = `/portal/settings?devid=${encodeURIComponent(dev.devid)}`;
          actions.appendChild(alarmsLink);
          actions.appendChild(histLink);
          actions.appendChild(setLink);
          card.appendChild(actions);
          listEl.appendChild(card);
        }
      } catch (err) {
        setBanner(statusEl, err.message || "載入音箱清單失敗", true);
      }
    }

    if (pairForm && pairInput) {
      const pairBtn = typeof pairForm.querySelector === "function" ? pairForm.querySelector('button[type="submit"]') : null;
      pairForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        userToggledOnboarding = true;
        setBanner(pairStatus, "");
        await runBusy(pairBtn, "綁定中…", async () => {
          try {
            const res = await apiJson("/api/portal/devices/pair", {
              method: "POST",
              body: { code: pairInput.value },
            });
            pairInput.value = "";
            const devid = (res.device && res.device.devid) || "";
            setBanner(pairStatus, `綁定成功！音箱 ${devid} 已加入您的帳號。`);
            await loadDevices();
          } catch (err) {
            setBanner(pairStatus, err.message || "配對綁定失敗", true);
          }
        });
      });
    }

    loadDevices();
  };
})();
