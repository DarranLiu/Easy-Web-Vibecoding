"use strict";

/* Custom Harness manager & launch-button renderer (v136). */
(() => {
  const modal = document.createElement("div");
  modal.id = "harness-modal";
  modal.className = "modal hidden";
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-labelledby", "harness-modal-title");
  modal.innerHTML =
    '<div class="modal-box harness-box">' +
      '<div class="modal-head">' +
        '<h3 id="harness-modal-title">自定义 Harness 管理</h3>' +
        '<button type="button" id="harness-close" class="icon-btn" title="关闭" aria-label="关闭自定义 Harness 管理">' + uiIcon("X") + '</button>' +
      '</div>' +
      '<div class="harness-body">' +
        '<p class="harness-intro">只需填写「名称 + 启动命令」即可像内置 CLI 一样在任意目录启动并保留交互 Shell；其余增强项均可按需选填，保存后在电脑与手机端同步生效。</p>' +
        '<div id="harness-list" class="harness-list" role="region" aria-label="已保存的自定义 Harness"></div>' +
        '<form id="harness-form" class="harness-form">' +
          '<div class="harness-form-head">' +
            '<h4 id="harness-form-title">新增自定义 Harness</h4>' +
            '<button type="button" id="harness-cancel-edit" class="btn-sm hidden">取消编辑</button>' +
          '</div>' +
          '<div class="harness-grid">' +
            '<label class="harness-field">' +
              '<span>名称（必填）</span>' +
              '<input type="text" id="harness-name" maxlength="40" placeholder="例如：Aider / Gemini CLI" autocomplete="off" required />' +
            '</label>' +
            '<label class="harness-field">' +
              '<span>快捷命令（选填）</span>' +
              '<input type="text" id="harness-quick" maxlength="320" placeholder="如：/help 帮助, /clear 清空" autocomplete="off" />' +
            '</label>' +
            '<label class="harness-field full">' +
              '<span>启动命令（必填）</span>' +
              '<input type="text" id="harness-command" class="mono" maxlength="1000" placeholder="例如：FOO=1 my-agent --model xxx" autocomplete="off" spellcheck="false" required />' +
              '<small>支持内联环境变量与参数；程序退出后自动保留当前目录交互 Shell，方便查看报错日志。</small>' +
            '</label>' +
            '<label class="harness-field">' +
              '<span>续上次参数或命令（选填）</span>' +
              '<input type="text" id="harness-continue" class="mono" maxlength="1000" placeholder="如：--continue" autocomplete="off" spellcheck="false" />' +
              '<small>以 <code>-</code> 开头会自动拼在启动命令后，生成「续上次」按钮。</small>' +
            '</label>' +
            '<label class="harness-field">' +
              '<span>按 ID 恢复模板（选填）</span>' +
              '<input type="text" id="harness-resume" class="mono" maxlength="1000" placeholder="如：--resume {id}" autocomplete="off" spellcheck="false" />' +
              '<small>含 <code>{id}</code> 时支持手动绑定会话编号并精确重启恢复。</small>' +
            '</label>' +
            '<label class="harness-field full">' +
              '<span>克隆初始指令模板（选填）</span>' +
              '<input type="text" id="harness-prompt" class="mono" maxlength="1000" placeholder="如：--prompt {prompt}（不填则自动在程序启动后注入同步指令）" autocomplete="off" spellcheck="false" />' +
              '<small>跨 Agent 克隆上下文到此 Harness 时，若支持命令行传入首条消息可填含 <code>{prompt}</code> 的参数。</small>' +
            '</label>' +
          '</div>' +
          '<label class="harness-check">' +
            '<input type="checkbox" id="harness-alt-scroll" />' +
            '<span>启用全屏 TUI 滚轮转发（Alternate Screen SGR，适合自绘全屏终端界面）</span>' +
          '</label>' +
          '<p id="harness-status" role="status" aria-live="polite"></p>' +
          '<div class="modal-foot" style="padding:4px 0 0;border:0;justify-content:flex-end;">' +
            '<button type="submit" id="harness-save" class="btn-sm primary">' + uiIcon("Plus") + '<span>保存 Harness</span></button>' +
          '</div>' +
        '</form>' +
      '</div>' +
    '</div>';
  document.body.appendChild(modal);

  const $ = id => document.getElementById(id);
  let editingId = null;
  let busy = false;

  function setStatus(msg, isError = false) {
    const el = $("harness-status");
    if (!el) return;
    el.textContent = msg || "";
    el.classList.toggle("error", !!isError);
  }

  function formatQuickCommands(list) {
    if (!Array.isArray(list) || !list.length) return "";
    return list.map(item => item.label && item.label !== item.command.replace(/^\//, "") ? item.command + " " + item.label : item.command).join(", ");
  }

  function resetForm() {
    editingId = null;
    $("harness-form-title").textContent = "新增自定义 Harness";
    $("harness-cancel-edit").classList.add("hidden");
    $("harness-name").value = "";
    $("harness-command").value = "";
    $("harness-continue").value = "";
    $("harness-resume").value = "";
    $("harness-prompt").value = "";
    $("harness-quick").value = "";
    $("harness-alt-scroll").checked = false;
    $("harness-save").querySelector("span").textContent = "保存 Harness";
    setStatus("");
    renderList();
  }

  function startEdit(item) {
    editingId = item.id;
    $("harness-form-title").textContent = "编辑「" + item.name + "」";
    $("harness-cancel-edit").classList.remove("hidden");
    $("harness-name").value = item.name || "";
    $("harness-command").value = item.command || "";
    $("harness-continue").value = item.continueCommand || "";
    $("harness-resume").value = item.resumeTemplate || "";
    $("harness-prompt").value = item.promptTemplate || "";
    $("harness-quick").value = formatQuickCommands(item.quickCommands);
    $("harness-alt-scroll").checked = !!item.altScroll;
    $("harness-save").querySelector("span").textContent = "保存修改";
    setStatus("");
    renderList();
    $("harness-name").focus();
  }

  function syncControls() {
    $("harness-save").disabled = busy;
    $("harness-close").disabled = busy;
    $("harness-cancel-edit").disabled = busy;
    for (const input of modal.querySelectorAll("input, button.harness-act")) {
      input.disabled = busy;
    }
  }

  function renderModeButtons() {
    const host = $("custom-mode-groups");
    if (!host) return;
    host.replaceChildren();
    const list = Array.isArray(state.harnesses) ? state.harnesses : [];
    for (const item of list) {
      const group = document.createElement("div");
      group.className = "mode-group";
      group.dataset.agent = "custom";
      group.dataset.harnessId = item.id;

      const mainBtn = document.createElement("button");
      mainBtn.type = "button";
      mainBtn.className = "mode-btn";
      mainBtn.dataset.type = item.id;
      mainBtn.dataset.mode = "new";
      mainBtn.textContent = item.continueCommand ? item.name + " · 新对话" : item.name;
      mainBtn.title = item.command;
      mainBtn.onclick = () => launchFromModeButton(mainBtn);
      group.appendChild(mainBtn);

      if (item.continueCommand) {
        const contBtn = document.createElement("button");
        contBtn.type = "button";
        contBtn.className = "mode-btn mode-sub";
        contBtn.dataset.type = item.id;
        contBtn.dataset.mode = "continue";
        contBtn.textContent = "续上次";
        contBtn.setAttribute("aria-label", item.name + " · 续上次");
        contBtn.title = item.continueCommand.startsWith("-") ? item.command + " " + item.continueCommand : item.continueCommand;
        contBtn.onclick = () => launchFromModeButton(contBtn);
        group.appendChild(contBtn);
      }
      host.appendChild(group);
    }
  }

  function renderList() {
    const container = $("harness-list");
    if (!container) return;
    container.replaceChildren();
    const list = Array.isArray(state.harnesses) ? state.harnesses : [];
    if (!list.length) {
      const empty = document.createElement("div");
      empty.className = "harness-empty";
      empty.textContent = "尚未添加自定义 Harness。填写下方「名称 + 启动命令」保存后，即可在新建终端弹窗中一键启动。";
      container.appendChild(empty);
      return;
    }
    for (const item of list) {
      const card = document.createElement("div");
      card.className = "harness-card" + (editingId === item.id ? " is-editing" : "");
      card.dataset.harnessId = item.id;

      const main = document.createElement("div");
      main.className = "harness-card-main";

      const titleRow = document.createElement("div");
      titleRow.className = "harness-card-title";
      const strong = document.createElement("strong");
      strong.textContent = item.name;
      titleRow.appendChild(strong);

      if (item.continueCommand) {
        const chip = document.createElement("span");
        chip.className = "harness-chip";
        chip.textContent = "续上次";
        titleRow.appendChild(chip);
      }
      if (item.resumeTemplate) {
        const chip = document.createElement("span");
        chip.className = "harness-chip";
        chip.textContent = "按 ID 恢复";
        titleRow.appendChild(chip);
      }
      if (item.altScroll) {
        const chip = document.createElement("span");
        chip.className = "harness-chip";
        chip.textContent = "全屏滚轮";
        titleRow.appendChild(chip);
      }
      if (Array.isArray(item.quickCommands) && item.quickCommands.length) {
        const chip = document.createElement("span");
        chip.className = "harness-chip";
        chip.textContent = "快捷命令 ×" + item.quickCommands.length;
        titleRow.appendChild(chip);
      }

      const cmd = document.createElement("div");
      cmd.className = "harness-card-cmd";
      cmd.textContent = item.command;
      cmd.title = item.command;

      main.append(titleRow, cmd);

      const actions = document.createElement("div");
      actions.className = "harness-card-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn-sm harness-act";
      editBtn.textContent = "编辑";
      editBtn.setAttribute("aria-label", "编辑「" + item.name + "」");
      editBtn.onclick = () => startEdit(item);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-sm harness-act";
      delBtn.textContent = "删除";
      delBtn.setAttribute("aria-label", "删除「" + item.name + "」");
      delBtn.onclick = async () => {
        if (busy) return;
        if (!(await uiConfirm("删除自定义 Harness「" + item.name + "」？", "删除后新建列表不再显示该入口；已经创建的终端窗口不受影响，不会停止正在运行的任务。", true))) return;
        busy = true; syncControls();
        try {
          await api("/api/harnesses/" + encodeURIComponent(item.id), { method: "DELETE" }, 0);
          state.harnesses = (state.harnesses || []).filter(h => h.id !== item.id);
          if (editingId === item.id) resetForm();
          else renderList();
          renderModeButtons();
          showToast("已删除「" + item.name + "」");
        } catch (err) {
          setStatus("删除失败 · " + err.message, true);
        } finally {
          busy = false; syncControls();
        }
      };

      actions.append(editBtn, delBtn);
      card.append(main, actions);
      container.appendChild(card);
    }
  }

  async function refreshHarnesses() {
    try {
      const data = await api("/api/harnesses", {}, 0);
      if (Array.isArray(data.harnesses)) {
        state.harnesses = data.harnesses;
        renderModeButtons();
        if (layerOpen(modal)) renderList();
      }
    } catch (_) {}
  }

  function openManager() {
    resetForm();
    openLayer(modal, true);
    $("harness-name").focus({ preventScroll: true });
    void refreshHarnesses();
  }

  function closeManager() {
    if (busy) return;
    closeLayer(modal);
  }

  $("harness-close").onclick = closeManager;
  $("harness-cancel-edit").onclick = resetForm;
  modal.addEventListener("click", event => {
    if (event.target === modal) closeManager();
  });

  $("harness-form").addEventListener("keydown", event => {
    if (event.key === "Enter" && event.isComposing) event.preventDefault();
  });

  $("harness-form").onsubmit = async event => {
    event.preventDefault();
    if (busy) return;
    const payload = {
      name: $("harness-name").value.trim(),
      command: $("harness-command").value.trim(),
      continueCommand: $("harness-continue").value.trim(),
      resumeTemplate: $("harness-resume").value.trim(),
      promptTemplate: $("harness-prompt").value.trim(),
      quickCommands: $("harness-quick").value.trim(),
      altScroll: $("harness-alt-scroll").checked,
    };
    if (!payload.name || !payload.command) {
      setStatus("请填写名称与启动命令", true);
      return;
    }
    busy = true; setStatus("正在保存…"); syncControls();
    try {
      const targetId = editingId;
      const saved = targetId
        ? await api("/api/harnesses/" + encodeURIComponent(targetId), { method: "PUT", body: JSON.stringify(payload) }, 0)
        : await api("/api/harnesses", { method: "POST", body: JSON.stringify(payload) }, 0);
      const list = Array.isArray(state.harnesses) ? [...state.harnesses] : [];
      const idx = list.findIndex(item => item.id === saved.id);
      if (idx !== -1) list[idx] = saved;
      else list.push(saved);
      state.harnesses = list;
      renderModeButtons();
      await loadTabs();
      resetForm();
      showToast((targetId ? "已更新「" : "已添加「") + saved.name + "」");
    } catch (err) {
      setStatus(err.message || "保存失败", true);
    } finally {
      busy = false; syncControls();
    }
  };

  document.addEventListener("keydown", event => {
    if (event.isComposing || document.querySelector(".ui-dialog-backdrop")) return;
    if (topModal() !== modal) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopImmediatePropagation();
      closeManager();
      return;
    }
    if (event.key === "Tab") {
      const focusable = Array.from(modal.querySelectorAll('button:not(:disabled):not(.hidden), input:not(:disabled)'))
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

  const trigger = $("btn-manage-harnesses");
  if (trigger) trigger.onclick = openManager;

  window.ccHarnesses = { open: openManager, close: closeManager, renderModeButtons, refresh: refreshHarnesses };
  renderModeButtons();
})();
