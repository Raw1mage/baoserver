// Strict DOM-only owner governance controller for /portal/users (DOM APIs only, no raw HTML string sinks).
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function makeToggleBtn(label, active, onClick) {
    const btn = el(
      "button",
      active ? "btn btn-sm btn-primary" : "btn btn-sm",
      `${label}：${active ? "開啟" : "關閉"}`
    );
    btn.type = "button";
    btn.addEventListener("click", () => onClick(btn));
    return btn;
  }

  globalThis.initUsersPage = function initUsersPage(deps) {
    const { apiJson, setBanner, confirmModal } = deps;
    const withButtonBusy = (btn, busyText, fn) => {
      const helper =
        (deps && deps.withButtonBusy) ||
        (globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.withButtonBusy);
      return typeof helper === "function" ? helper(btn, busyText, fn) : fn();
    };
    const statusEl = document.getElementById("users-status");
    const listEl = document.getElementById("users-list");
    const invitesEl = document.getElementById("users-invites-list");
    const inviteBoxEl = document.getElementById("users-new-invite-box");
    const refreshBtn = document.getElementById("users-refresh-btn");
    const createInviteBtn = document.getElementById("users-create-invite-btn");

    async function patchUser(user, body, btn, busyText) {
      await withButtonBusy(btn, busyText || "儲存中…", async () => {
        try {
          await apiJson(`/api/portal/admin/users/${encodeURIComponent(user.user_id)}`, {
            method: "PATCH",
            body,
          });
          setBanner(statusEl, `已更新使用者 ${user.username} 權限設定。`);
          await loadAll();
        } catch (err) {
          setBanner(statusEl, err.message || "更新使用者權限失敗", true);
        }
      });
    }

    function renderUsers(users) {
      listEl.replaceChildren();
      if (!users.length) {
        listEl.appendChild(el("p", "muted", "目前尚無任何使用者資料。"));
        return;
      }
      for (const u of users) {
        const card = el("div", "queue-row");
        const head = el("div", "queue-row-head");

        const titleWrap = el("div");
        const nameStrong = el("strong", null, u.username);
        const roleTag = el("span", "muted", ` · ${u.role === "owner" ? "管理員" : "家庭成員"}`);
        const devTag = el("span", "muted", ` · 音箱數 ${u.device_count || 0}`);
        titleWrap.appendChild(nameStrong);
        titleWrap.appendChild(roleTag);
        titleWrap.appendChild(devTag);
        if (u.disabled) {
          titleWrap.appendChild(el("span", "badge badge-err", " · 已停用"));
        }

        const actions = el("div", "actions");
        const ytBtn = makeToggleBtn("可使用 YouTube 播放", !!u.ytlite_entitled, (btn) =>
          patchUser(u, { ytlite_entitled: !u.ytlite_entitled }, btn, "更新中…")
        );
        const onDisable = async (btn) => {
          if (!u.disabled) {
            const ok = await confirmModal(
              "停用使用者帳號",
              `確定要停用 ${u.username} 嗎？停用後將立即撤銷所有登入 Session 並阻斷該帳號下裝置之語音播放。`
            );
            if (!ok) return;
          }
          await patchUser(u, { disabled: !u.disabled }, btn, "處理中…");
        };
        const dLabel = u.disabled ? "重新啟用" : "停用帳號";
        const dCls = u.disabled ? "" : "btn-danger";
        const api = globalThis.BaoPortalIcons;
        let moreEl;
        if (api && typeof api.makeOverflowMenu === "function") {
          moreEl = api.makeOverflowMenu([{ label: dLabel, className: dCls, onClick: onDisable }], `管理成員「${u.username}」`);
        } else {
          moreEl = el("details", "action-overflow");
          moreEl.appendChild(el("summary", "action-overflow-trigger", "…"));
          const menu = el("div", "action-overflow-menu");
          const db = el("button", `btn btn-sm ${dCls}`.trim(), dLabel);
          db.type = "button"; db.addEventListener("click", () => { moreEl.open = false; return onDisable(db); });
          menu.appendChild(db); moreEl.appendChild(menu);
        }
        actions.appendChild(ytBtn);
        actions.appendChild(moreEl);
        head.appendChild(titleWrap);
        head.appendChild(actions);
        card.appendChild(head);
        listEl.appendChild(card);
      }
    }

    function renderInvites(invites) {
      invitesEl.replaceChildren();
      if (!invites.length) {
        invitesEl.appendChild(el("p", "muted", "尚未建立任何家庭成員邀請碼。"));
        return;
      }
      for (const inv of invites) {
        const row = el("div", "queue-row");
        const text = `邀請 ID：${inv.invite_id} · 狀態：${inv.status} · 到期：${inv.expires_at}${
          inv.used_by_username ? ` · 使用者：${inv.used_by_username}` : ""
        }`;
        row.appendChild(el("div", "muted", text));
        invitesEl.appendChild(row);
      }
    }

    async function loadAll() {
      try {
        const [uData, iData] = await Promise.all([
          apiJson("/api/portal/admin/users"),
          apiJson("/api/portal/admin/invites"),
        ]);
        renderUsers(uData.users || []);
        renderInvites(iData.invites || []);
      } catch (err) {
        setBanner(statusEl, err.message || "載入使用者清單失敗", true);
      }
    }

    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => withButtonBusy(refreshBtn, "載入中…", loadAll));
    }

    if (createInviteBtn) {
      createInviteBtn.addEventListener("click", async () => {
        setBanner(statusEl, "");
        await withButtonBusy(createInviteBtn, "產生中…", async () => {
          try {
            const data = await apiJson("/api/portal/admin/invites", {
              method: "POST",
              body: { ttl_s: 7 * 86400 },
            });
            const inv = data.invite || {};
            if (inviteBoxEl) {
              inviteBoxEl.classList.remove("hidden");
              inviteBoxEl.replaceChildren();
              inviteBoxEl.appendChild(el("strong", null, "新成員邀請碼（僅顯示一次，請複製傳送給成員）："));
              inviteBoxEl.appendChild(el("code", null, inv.code || ""));
            }
            setBanner(statusEl, "已產生新成員邀請碼。");
            await loadAll();
          } catch (err) {
            setBanner(statusEl, err.message || "產生邀請碼失敗", true);
          }
        });
      });
    }

    loadAll();
  };
})();
