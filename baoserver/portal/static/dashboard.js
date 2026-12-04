// Strict DOM-only task-first Dashboard & Onboarding controller for /portal/ (zero HTML sinks).
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function formatTransferUntil(rawIso) {
    let expLabel = rawIso || "10 分鐘內";
    if (!rawIso) return expLabel;
    try {
      const dt = new Date(rawIso);
      if (!Number.isNaN(dt.getTime())) {
        expLabel = dt.toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        });
      }
    } catch (_) {
      /* keep ISO fallback */
    }
    return expLabel;
  }

  function buildCopyCodeButton(code, statusTarget, setBanner) {
    const copyBtn = el("button", "btn btn-sm", "複製配對碼");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", async () => {
      let copied = false;
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        try {
          await navigator.clipboard.writeText(code);
          copied = true;
        } catch (_) {
          copied = false;
        }
      }
      if (copied) {
        copyBtn.textContent = "已複製";
        setTimeout(() => {
          copyBtn.textContent = "複製配對碼";
        }, 2000);
      } else if (statusTarget) {
        setBanner(statusTarget, `請手動複製 6 位數配對碼：${code}`);
      }
    });
    return copyBtn;
  }

  function renderTransferBannerContent(container, prefixText, code, suffixText, statusTarget, setBanner) {
    const codeEl = el("code", "transfer-code-value", code);
    const copyBtn = buildCopyCodeButton(code, statusTarget, setBanner);
    container.replaceChildren(
      document.createTextNode(prefixText),
      codeEl,
      document.createTextNode(" "),
      copyBtn,
      document.createTextNode(suffixText)
    );
  }

  const MQTT_UNREADY_GUIDANCE =
    "這台音箱尚未連上遠端發聲服務，無法從網頁直接遙控說話；您可以先對著音箱說「小豹小豹，今天幾點」測試基本功能，或前往「聲音與 AI → 遠端遙控與勿擾」確認連線。";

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
    return "音箱目前無法從遠端播放語音，請確認音箱已開機並連網，或前往「聲音與 AI → 遠端遙控與勿擾」檢查連線狀態。";
  }

  function makePill(text, clsName) {
    return el("span", `badge ${clsName || "badge-off"}`, text);
  }

  function aiPillInfo(llmSource) {
    if (!llmSource || llmSource === "zero_ai") {
      return ["🤖 AI 對話：免費本機模式", "badge-off"];
    }
    if (llmSource === "blocked_byok_required") {
      return ["🤖 AI 對話：需檢查金鑰", "badge-warn"];
    }
    return ["🤖 AI 對話：已啟用", "badge-byok"];
  }

  function ttsPillInfo(ttsSource) {
    if (!ttsSource || ttsSource === "sherpa_local") {
      return ["🔊 語音：免費本機語音", "badge-ok"];
    }
    if (ttsSource === "blocked_byok_required") {
      return ["🔊 語音：需設定金鑰", "badge-warn"];
    }
    return ["🔊 語音：雲端音色", "badge-byok"];
  }

  globalThis.initDashboardPage = function initDashboardPage(deps) {
    const { apiJson, setBanner, confirmModal, withButtonBusy, formatMqttError } = deps;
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
    const inviteBtn = document.getElementById("create-invite-btn");
    const inviteStatus = document.getElementById("invite-status");
    const inviteCreated = document.getElementById("invite-created-box");
    const inviteList = document.getElementById("invite-list");

    const onboardSelect = document.getElementById("onboarding-device-select");
    const onboardText = document.getElementById("onboarding-speak-text");
    const onboardSpeakBtn = document.getElementById("onboarding-test-speak-btn");
    const onboardSpeakStatus = document.getElementById("onboarding-speak-status");
    const onboardSettingsLink = document.getElementById("onboarding-settings-link");
    if (!listEl) return;

    const activeTransferCodes = new Map();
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
          ? `/portal/settings?devid=${encodeURIComponent(devid)}`
          : "/portal/settings";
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

    function buildTechDetails(dev) {
      const details = el("details", "legacy-details section-gap-sm");
      const summary = el("summary", null, "進階技術資訊與重新配對");
      details.appendChild(summary);

      const dl = el("dl", "meta-list section-gap-sm");
      const pairs = [
        ["裝置 ID", dev.devid],
        ["最後互動", dev.last_turn_at || "尚無"],
        ["累計對話", String(dev.total_turns ?? 0)],
        ["錯誤次數", String(dev.error_count ?? 0)],
        ["延遲 P50 / P95", `${dev.p50_ms ?? 0} ms / ${dev.p95_ms ?? 0} ms`],
      ];
      for (const [k, v] of pairs) {
        dl.appendChild(el("dt", null, k));
        dl.appendChild(el("dd", null, v));
      }
      details.appendChild(dl);

      if (dev.transfer_active) {
        const banner = el("div", "transfer-banner");
        const expLabel = formatTransferUntil(dev.transfer_allowed_until);
        const msg = el("span");
        const cachedTransfer = activeTransferCodes.get(dev.devid);
        if (cachedTransfer && cachedTransfer.code) {
          renderTransferBannerContent(
            msg,
            "原地移轉配對碼：",
            cachedTransfer.code,
            `（有效至 ${expLabel}），可直接於目標帳號輸入「6 位數配對碼」；期間對小豹喊「進行配對」仍可使用，成功前原綁定不中斷。`,
            statusEl,
            setBanner
          );
        } else {
          msg.textContent = `原地移轉視窗開放中（有效至 ${expLabel}），可再次點擊下方按鈕取得 6 位數移轉碼，或對小豹喊「進行配對」，成功前原綁定不中斷。`;
        }
        const cancelBtn = el("button", "btn btn-warn btn-sm", "取消移轉");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", async () => {
          await runBusy(cancelBtn, "取消中…", async () => {
            try {
              await apiJson(`/api/portal/devices/${encodeURIComponent(dev.devid)}/transfer-window`, {
                method: "DELETE",
              });
              activeTransferCodes.delete(dev.devid);
              setBanner(pairStatus, "");
              setBanner(statusEl, `已取消裝置 ${dev.devid} 的原地移轉視窗。`);
              await loadDevices();
            } catch (err) {
              setBanner(statusEl, err.message || "取消移轉失敗", true);
            }
          });
        });
        banner.appendChild(msg);
        banner.appendChild(cancelBtn);
        details.appendChild(banner);
      }

      const techActions = el("div", "actions section-gap-sm");
      const transferBtn = el("button", "btn btn-sm", "開放原地重新配對（10 分鐘）");
      transferBtn.type = "button";
      transferBtn.addEventListener("click", async () => {
        await runBusy(transferBtn, "開放中…", async () => {
          try {
            const res = await apiJson(
              `/api/portal/devices/${encodeURIComponent(dev.devid)}/transfer-window`,
              { method: "POST", body: { ttl_s: 600 } }
            );
            const transferCode = String(res.transfer_code || "");
            const expLabel = formatTransferUntil(res.transfer_allowed_until);
            if (transferCode) {
              activeTransferCodes.set(dev.devid, {
                code: transferCode,
                until: res.transfer_allowed_until || "",
                ttlS: res.transfer_code_ttl_s || 600,
              });
              if (pairStatus) {
                pairStatus.className = "status-banner ok";
                renderTransferBannerContent(
                  pairStatus,
                  `裝置 ${dev.devid} 原地移轉配對碼：`,
                  transferCode,
                  `（有效至 ${expLabel}），請於目標帳號的「6 位數配對碼」輸入完成移轉；期間對音箱說「進行配對」仍可使用。`,
                  statusEl,
                  setBanner
                );
              }
              setBanner(
                statusEl,
                `已開放裝置 ${dev.devid} 原地移轉視窗（配對碼 ${transferCode}，有效至 ${expLabel}）。`
              );
            } else {
              setBanner(
                statusEl,
                `已開放裝置 ${dev.devid} 原地移轉視窗（有效至 ${expLabel}），請對小豹喊「進行配對」。`
              );
            }
            await loadDevices();
          } catch (err) {
            setBanner(statusEl, err.message || "開放原地移轉失敗", true);
          }
        });
      });

      const unbindBtn = el("button", "btn btn-danger btn-sm", "解除綁定");
      unbindBtn.type = "button";
      unbindBtn.addEventListener("click", async () => {
        const ok = await confirmModal(
          "解除綁定音箱",
          `確定要解除綁定這台音箱（${dev.nickname || dev.devid}）嗎？解除後可重新透過語音配對綁定至其他帳號。`
        );
        if (!ok) return;
        await runBusy(unbindBtn, "解除中…", async () => {
          try {
            await apiJson(`/api/portal/devices/${encodeURIComponent(dev.devid)}/unbind`, {
              method: "POST",
              body: {},
            });
            activeTransferCodes.delete(dev.devid);
            setBanner(statusEl, `已解除綁定 ${dev.nickname || dev.devid}。`);
            await loadDevices();
          } catch (err) {
            setBanner(statusEl, err.message || "解除綁定失敗", true);
          }
        });
      });

      techActions.appendChild(transferBtn);
      techActions.appendChild(unbindBtn);
      details.appendChild(techActions);
      return details;
    }

    async function loadDevices() {
      try {
        const data = await apiJson("/api/portal/devices");
        const devices = data.devices || [];
        syncOnboardingCollapsible(devices);
        syncOnboardingDevices(devices);
        listEl.replaceChildren();
        if (devices.length === 0) {
          activeTransferCodes.clear();
          const empty = el("div", "card", "尚未綁定任何音箱。請對音箱說「配對」，並在上方輸入 6 位數配對碼。");
          listEl.appendChild(empty);
          return;
        }
        for (const dev of devices) {
          if (!dev.transfer_active) {
            activeTransferCodes.delete(dev.devid);
          }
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
          const setLink = el("a", "btn btn-primary btn-sm", "設定這台音箱");
          setLink.href = `/portal/settings?devid=${encodeURIComponent(dev.devid)}`;
          const histLink = el("a", "btn btn-sm", "對話紀錄");
          histLink.href = `/portal/history?devid=${encodeURIComponent(dev.devid)}`;
          actions.appendChild(setLink);
          actions.appendChild(histLink);
          card.appendChild(actions);

          card.appendChild(buildTechDetails(dev));
          listEl.appendChild(card);
        }
      } catch (err) {
        setBanner(statusEl, err.message || "載入音箱清單失敗", true);
      }
    }

    async function loadInvites() {
      if (!inviteList) return;
      try {
        const data = await apiJson("/api/portal/admin/invites");
        const items = data.invites || [];
        inviteList.replaceChildren();
        if (items.length === 0) {
          inviteList.appendChild(el("p", "muted", "尚未產生任何邀請碼。"));
          return;
        }
        for (const inv of items) {
          const row = el("div", "cred-item");
          row.appendChild(el("div", null, `${inv.invite_id.slice(0, 8)} · 狀態: ${inv.status} · 到期: ${inv.expires_at}`));
          const subText = inv.used_by_username
            ? `已由 ${inv.used_by_username} 於 ${inv.used_at} 使用`
            : `建立於 ${inv.created_at}`;
          row.appendChild(el("div", "muted", subText));
          inviteList.appendChild(row);
        }
      } catch (err) {
        setBanner(inviteStatus, err.message || "載入邀請碼清單失敗", true);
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
            if (devid) activeTransferCodes.delete(devid);
            setBanner(pairStatus, `綁定成功！音箱 ${devid} 已加入您的帳號。`);
            await loadDevices();
          } catch (err) {
            setBanner(pairStatus, err.message || "配對綁定失敗", true);
          }
        });
      });
    }

    if (inviteBtn) {
      inviteBtn.addEventListener("click", async () => {
        setBanner(inviteStatus, "");
        await runBusy(inviteBtn, "產生中…", async () => {
          try {
            const res = await apiJson("/api/portal/admin/invites", { method: "POST", body: {} });
            const inv = res.invite || {};
            if (inviteCreated) {
              inviteCreated.className = "invite-code-box";
              inviteCreated.textContent = `單次邀請碼：${inv.code || ""}（有效至 ${inv.expires_at || ""}，請複製交給家人）`;
            }
            await loadInvites();
          } catch (err) {
            setBanner(inviteStatus, err.message || "產生邀請碼失敗", true);
          }
        });
      });
      loadInvites();
    }

    loadDevices();
  };
})();
