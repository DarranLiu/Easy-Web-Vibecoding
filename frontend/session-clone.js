"use strict";

/* Cross-agent / cross-harness session context clone dialog (v137). */
(() => {
  const modal = document.createElement("div");
  modal.id = "clone-modal";
  modal.className = "modal hidden";
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-labelledby", "clone-modal-title");
  modal.innerHTML =
    '<div class="modal-box clone-box">' +
      '<div class="modal-head">' +
        '<h3 id="clone-modal-title">克隆窗口上下文</h3>' +
        '<button type="button" id="clone-close" class="icon-btn" title="关闭" aria-label="关闭克隆窗口上下文">' + uiIcon("X") + '</button>' +
      '</div>' +
      '<form id="clone-form" class="clone-body">' +
        '<div id="clone-source-card" class="clone-source-card">' +
          '<div class="clone-source-head"><span class="ws-agent-tag" id="clone-source-badge"></span><strong id="clone-source-name">—</strong></div>' +
          '<div class="clone-meta-row"><span>锁定目录：</span><code id="clone-source-cwd">—</code></div>' +
          '<div class="clone-meta-row"><span>上下文源：</span><span id="clone-source-detail">正在读取源窗口记录…</span></div>' +
        '</div>' +
        '<div>' +
          '<span class="clone-section-label" id="clone-targets-label">目标 Agent / Harness（支持跨类型克隆）</span>' +
          '<div id="clone-targets" class="clone-targets" role="radiogroup" aria-labelledby="clone-targets-label"></div>' +
        '</div>' +
        '<div class="clone-row-grid">' +
          '<label class="clone-field">' +
            '<span class="clone-section-label">打开位置</span>' +
            '<select id="clone-destination">' +
              '<option value="current">当前屏幕分屏</option>' +
              '<option value="new">新建屏幕打开</option>' +
            '</select>' +
          '</label>' +
          '<label class="clone-field">' +
            '<span class="clone-section-label">补充说明（选填）</span>' +
            '<input type="text" id="clone-note" maxlength="400" placeholder="例如：接手排查某模块或继续下一步任务" autocomplete="off" />' +
          '</label>' +
        '</div>' +
        '<label class="clone-check">' +
          '<input type="checkbox" id="clone-autosync" checked />' +
          '<span>自动发送上下文同步指令。历史快照可能截断；目标 Agent 读取后等待下一步，内容可能发送给其模型服务。</span>' +
        '</label>' +
        '<p id="clone-status" role="status" aria-live="polite"></p>' +
        '<div class="modal-foot" style="padding:4px 0 0;border:0;justify-content:flex-end;">' +
          '<button type="button" id="clone-cancel" class="btn-sm">取消</button>' +
          '<button type="submit" id="clone-submit" class="btn-sm primary" disabled>' + uiIcon("CopyPlus") + '<span>克隆并同步</span></button>' +
        '</div>' +
      '</form>' +
    '</div>';
  document.body.appendChild(modal);

  const $ = id => document.getElementById(id);
  let sourceSid = null;
  let preview = null;
  let selectedTarget = null;
  let openCtx = null;
  let ticket = 0;
  let loading = false;
  let submitting = false;

  function setStatus(msg, isError = false) {
    const el = $("clone-status");
    if (!el) return;
    el.textContent = msg || "";
    el.classList.toggle("error", !!isError);
  }

  function updateDestinationOptions() {
    const select = $("clone-destination");
    const optCurrent = select.options[0];
    const optNew = select.options[1];
    if (!window.ccWorkspace) {
      optCurrent.disabled = false;
      optCurrent.textContent = "在当前视图打开";
      optNew.disabled = true;
      select.value = "current";
      return;
    }
    openCtx = window.ccWorkspace.idOpenContext();
    const currentFull = openCtx.panes.filter(Boolean).length >= openCtx.limit;
    const screensFull = openCtx.screens >= 16;
    optCurrent.disabled = currentFull;
    optCurrent.textContent = currentFull ? "当前屏幕已满" : (openCtx.limit === 1 ? "当前屏幕替换展示" : "加入当前屏幕分屏");
    optNew.disabled = screensFull;
    optNew.textContent = screensFull ? "屏幕已达上限" : "打开到新屏幕";
    if (select.selectedOptions[0]?.disabled) {
      select.value = !currentFull ? "current" : "new";
    }
  }

  function syncControls() {
    const busy = loading || submitting;
    $("clone-close").disabled = submitting;
    $("clone-cancel").disabled = submitting;
    $("clone-note").disabled = busy;
    $("clone-autosync").disabled = busy;
    $("clone-destination").disabled = busy;
    const destDisabled = $("clone-destination").selectedOptions[0]?.disabled;
    $("clone-submit").disabled = busy || !preview || !selectedTarget || !!destDisabled;
    const label = $("clone-autosync").checked && selectedTarget !== "shell" ? "克隆并同步" : "仅同目录克隆窗口";
    $("clone-submit").querySelector("span").textContent = submitting ? "正在克隆…" : label;
    for (const btn of $("clone-targets").querySelectorAll("button")) {
      btn.disabled = busy || btn.dataset.available !== "true";
    }
  }

  function renderTargets() {
    const container = $("clone-targets");
    container.replaceChildren();
    if (!preview) return;
    const targets = preview.targets || [];
    for (const item of targets) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "clone-target-btn";
      btn.setAttribute("role", "radio");
      btn.dataset.targetType = item.type;
      btn.dataset.agent = isCustomHarness(item.type) ? "custom" : item.type;
      btn.dataset.available = String(!!item.available);
      const checked = selectedTarget === item.type;
      btn.setAttribute("aria-checked", String(checked));
      btn.disabled = !item.available || loading || submitting;
      btn.textContent = item.label;
      btn.onclick = () => {
        if (btn.disabled) return;
        selectedTarget = item.type;
        renderTargets();
        syncControls();
      };
      container.appendChild(btn);
    }
  }

  async function openClone(sid) {
    const targetId = sid || active?.tab?.id;
    const tab = (state.tabs || []).find(t => t.id === targetId) || (active?.tab?.id === targetId ? active.tab : null);
    if (!targetId || !tab || submitting) return;

    sourceSid = targetId;
    preview = null;
    selectedTarget = null;
    loading = true;
    const seq = ++ticket;

    $("clone-note").value = "";
    $("clone-autosync").checked = true;
    const srcAgent = tab.resumeAgent || tab.type || "shell";
    const card = $("clone-source-card");
    card.dataset.agent = isCustomHarness(srcAgent) ? "custom" : srcAgent;
    $("clone-source-badge").textContent = typeLabel(srcAgent, tab);
    $("clone-source-name").textContent = tabName(tab);
    $("clone-source-cwd").textContent = tab.cwd || "—";
    $("clone-source-detail").textContent = "正在核验源会话记录与终端历史…";
    $("clone-targets").replaceChildren();
    setStatus("");
    updateDestinationOptions();
    if ($("clone-destination").options[0] && !$("clone-destination").options[0].disabled) {
      $("clone-destination").value = "current";
    } else {
      $("clone-destination").value = "new";
    }
    openLayer(modal, true);
    syncControls();
    $("clone-close").focus({ preventScroll: true });

    try {
      const data = await api("/api/sessions/" + encodeURIComponent(targetId) + "/clone", { cache: "no-store" }, 0);
      if (seq !== ticket || !layerOpen(modal)) return;
      preview = data;
      $("clone-source-cwd").textContent = data.cwd || tab.cwd || "—";
      $("clone-source-badge").textContent = data.sourceLabel || typeLabel(data.sourceAgent, tab);
      const details = [];
      if (data.nativeSessionId) details.push("已绑定会话 ID " + data.nativeSessionId + (data.hasTranscript ? "（含本地对话记录）" : ""));
      if (data.scrollbackLines > 0) details.push("终端屏幕历史 " + data.scrollbackLines + " 行");
      if (!details.length) details.push("当前目录新会话（将同步项目目录上下文）");
      $("clone-source-detail").textContent = details.join(" · ");

      const avail = (data.targets || []).filter(t => t.available);
      const preferred = avail.find(t => t.type === data.sourceAgent && t.type !== "shell")
        || avail.find(t => t.type !== "shell")
        || avail[0];
      selectedTarget = preferred ? preferred.type : null;
      renderTargets();
      const checkedBtn = $("clone-targets").querySelector('[aria-checked="true"]');
      checkedBtn?.focus({ preventScroll: true });
    } catch (err) {
      if (seq !== ticket) return;
      $("clone-source-detail").textContent = "读取源窗口失败";
      setStatus(err.message || "无法读取源窗口信息", true);
    } finally {
      if (seq === ticket) {
        loading = false;
        syncControls();
      }
    }
  }

  function closeClone() {
    if (submitting) return;
    ticket++;
    closeLayer(modal);
  }

  $("clone-close").onclick = closeClone;
  $("clone-cancel").onclick = closeClone;
  $("clone-autosync").onchange = syncControls;
  $("clone-destination").onchange = syncControls;
  modal.addEventListener("click", event => {
    if (event.target === modal) closeClone();
  });

  $("clone-form").addEventListener("keydown", event => {
    if (event.key === "Enter" && event.isComposing) event.preventDefault();
  });

  $("clone-form").onsubmit = async event => {
    event.preventDefault();
    if (loading || submitting || !preview || !selectedTarget || !sourceSid) return;
    updateDestinationOptions();
    const destination = $("clone-destination").value;
    if ($("clone-destination").selectedOptions[0]?.disabled) {
      setStatus("所选屏幕位置已满，请改选新屏幕", true);
      syncControls();
      return;
    }

    submitting = true;
    setStatus("正在导出历史快照并在同目录创建新窗口…");
    syncControls();
    const capturedSid = sourceSid;
    const capturedCtx = openCtx;
    try {
      const created = await api("/api/sessions/" + encodeURIComponent(capturedSid) + "/clone", {
        method: "POST",
        body: JSON.stringify({
          targetType: selectedTarget,
          autoSync: $("clone-autosync").checked,
          note: $("clone-note").value.trim(),
        }),
      }, 0);

      submitting = false;
      closeLayer(modal);

      if (window.ccWorkspace?.placeClonedSession) {
        await window.ccWorkspace.placeClonedSession(capturedSid, created, destination, capturedCtx);
      } else {
        state.activeId = created.id;
        saveActiveId(created.id);
        attachTerminal(created);
        await loadTabs();
      }
      closeDrawer();
      showToast("已克隆上下文至「" + tabName(created) + "」（目录一致）");
    } catch (err) {
      setStatus("克隆未完成 · " + (err.message || "请稍后重试"), true);
    } finally {
      submitting = false;
      if (layerOpen(modal)) syncControls();
    }
  };

  document.addEventListener("keydown", event => {
    if (event.isComposing || document.querySelector(".ui-dialog-backdrop")) return;
    if (topModal() !== modal) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopImmediatePropagation();
      closeClone();
      return;
    }
    if (event.key === "Tab") {
      const focusable = Array.from(modal.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled)'))
        .filter(el => el.offsetParent !== null);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    }
  });

  const toolbarBtn = $("btn-clone");
  if (toolbarBtn) toolbarBtn.onclick = () => openClone(active?.tab?.id);

  function syncToolbar() {
    if (!toolbarBtn) return;
    const tab = active?.tab;
    toolbarBtn.disabled = !tab?.id || restartRequests.has(tab.id);
  }

  window.ccClone = { open: openClone, close: closeClone, sync: syncToolbar };
  syncToolbar();
})();
