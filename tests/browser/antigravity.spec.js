const { test, expect } = require('@playwright/test');
const { workspace } = require('./workspace.fixture.cjs');

const AGY_UUID = 'f7b028ac-282a-4f6d-8dde-0d375ece1eb2';
const AGY_TAB = {
  id: 'agy01',
  name: 'Antigravity',
  cwd: '/workspace/demo',
  type: 'antigravity',
  alive: true,
  activity: { phase: 'working', source: 'antigravity-transcript' },
};

for (const theme of ['dark', 'light']) for (const width of [320, 390, 1440]) {
  test(`antigravity launch modal and semantic badges fit cleanly (${theme} ${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const fixture = await workspace(page, theme, {
      extraTabs: [AGY_TAB],
      extraSpaces: [{ id: 'ws_agy', name: 'Antigravity Lab', cwd: '/workspace/demo', members: ['agy01'], pinned: true, revision: 1 }],
      initial: { panes: width > 820 ? ['demo02', 'agy01'] : ['agy01'], active: 'agy01' },
    });

    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await expect(page.locator('.pane[data-agent="antigravity"]')).toHaveCount(1);
    if (width > 820) {
      const header = page.locator('.pane[data-agent="antigravity"] .pane-bar');
      await expect(header.locator('.pane-name')).toBeVisible();
      await expect(header.locator('.pane-name')).toHaveText('Antigravity');
      await expect(header.locator('.pane-agent.same-title')).toBeHidden();
      await expect(page.locator('.pane[data-agent="antigravity"] .pane-agent')).toHaveText('Antigravity');
      await expect(page.locator('.ws-session[data-session="agy01"][data-agent="antigravity"] .ws-agent-tag')).toBeVisible();
    } else {
      await page.locator('#hamburger').click();
      await expect(page.locator('.ws-session[data-session="agy01"][data-agent="antigravity"] .ws-agent-tag')).toBeVisible();
    }

    // Open New Terminal modal and verify grouped Antigravity launch controls
    const newBtn = width <= 820 ? page.locator('#sidebar').getByRole('button', { name: '新终端', exact: true }) : page.locator('#header-new');
    await newBtn.scrollIntoViewIfNeeded();
    await newBtn.click();
    await expect(page.locator('#dir-modal')).toBeVisible();

    const group = page.locator('#mode-row .mode-group[data-agent="antigravity"]');
    await expect(group).toBeVisible();
    await expect(group.locator('button[data-type="antigravity"][data-mode="new"]')).toBeEnabled();
    await expect(group.locator('button[data-type="antigravity"][data-mode="continue"]')).toBeEnabled();

    const modalFits = await page.locator('#dir-modal .modal-box').evaluate(el => {
      const r = el.getBoundingClientRect();
      return r.left >= 0 && r.right <= innerWidth;
    });
    expect(modalFits).toBe(true);

    // Launch Antigravity · 续上次 (clicking mode-btn directly launches in selected cwd)
    await group.locator('button[data-type="antigravity"][data-mode="continue"]').click();
    await expect.poll(() => fixture.requests.filter(r => r.path === '/api/sessions' && r.method === 'POST')).toEqual([
      expect.objectContaining({
        body: expect.objectContaining({ type: 'antigravity', mode: 'continue', cwd: '/workspace/demo' }),
      }),
    ]);
    expect(fixture.errors).toEqual([]);
  });
}

test('unavailable antigravity binary hides launch group cleanly without breaking shell or codex', async ({ page }) => {
  const fixture = await workspace(page, 'dark');
  await page.evaluate(() => {
    state.types = { shell: true, codex: true, claude: true, antigravity: false, opencode: true };
    applyTypeAvail();
  });
  await page.locator('#header-new').click();
  await expect(page.locator('#dir-modal')).toBeVisible();
  await expect(page.locator('#mode-row .mode-group[data-agent="antigravity"]')).toBeHidden();
  await expect(page.locator('#mode-row button[data-type="codex"][data-mode="new"]')).toBeVisible();
  await expect(page.locator('#mode-row button[data-type="shell"][data-mode="new"]')).toBeVisible();
  expect(fixture.errors).toEqual([]);
});

test('antigravity copies verified UUID on demand without sending terminal input', async ({ page }) => {
  const fixture = await workspace(page, 'dark', {
    extraTabs: [AGY_TAB],
    initial: { panes: ['agy01'], active: 'agy01' },
  });
  await page.evaluate(() => {
    window.copiedIds = [];
    document.execCommand = command => {
      if (command === 'copy') copiedIds.push(document.activeElement.value);
      return true;
    };
  });
  await page.locator('#btn-copy-session-id').click();
  await expect.poll(() => page.evaluate(() => copiedIds)).toEqual([AGY_UUID]);
  expect(await page.evaluate(() => sent.filter(m => m.type === 'input'))).toEqual([]);
  expect(fixture.errors).toEqual([]);
});

test('antigravity runtime permissions inspect mode + sandbox and double-confirm bypassPermissions', async ({ page }) => {
  const fixture = await workspace(page, 'dark', {
    extraTabs: [AGY_TAB],
    initial: { panes: ['agy01'], active: 'agy01' },
  });
  await page.locator('#btn-permissions').click();
  await expect(page.locator('#permissions-modal')).toBeVisible();
  await expect(page.locator('#permission-mode')).toHaveValue('plan');
  await expect(page.locator('#permission-sandbox')).toHaveValue('sandbox');
  await expect(page.locator('#permissions-note')).toContainText('--mode / --sandbox');

  await page.locator('#permission-mode').selectOption('bypassPermissions');
  await expect(page.locator('#permissions-note')).toHaveClass(/warning/);
  await page.locator('#permissions-apply').click();

  // First dialog: session restart confirmation
  await expect(page.locator('.ui-dialog')).toContainText(AGY_UUID);
  await page.getByRole('button', { name: '确认并恢复', exact: true }).click();

  // Second dialog: high-risk confirmation
  await expect(page.locator('.ui-dialog')).toContainText('高风险权限');
  await page.getByRole('button', { name: '确认启用', exact: true }).click();

  await expect(page.locator('#permissions-modal')).toBeHidden();
  const restarts = fixture.requests.filter(r => r.path === '/api/sessions/agy01/restart' && r.method === 'POST');
  expect(restarts).toHaveLength(1);
  expect(restarts[0].body).toMatchObject({
    confirmed: true,
    confirmDangerous: true,
    permissions: { mode: 'bypassPermissions', sandbox: 'sandbox' },
  });
  expect(await page.evaluate(() => sent.filter(m => m.type === 'input'))).toEqual([]);
  expect(fixture.errors).toEqual([]);
});

test('antigravity local history wakes by exact UUID in session lookup', async ({ page }) => {
  const fixture = await workspace(page, 'dark');
  const opens = [];
  await page.route('**/api/session-lookup?*', route => route.fulfill({
    json: {
      query: AGY_UUID,
      matches: [{
        key: 'dialog_' + AGY_UUID,
        expected: 'agy-snap-1',
        id: null,
        nativeId: AGY_UUID,
        agent: 'antigravity',
        name: 'Antigravity UI Audit',
        cwd: '/workspace/demo',
        action: 'import',
        reason: '原启动参数未知，将使用当前配置和常规权限',
      }],
    },
  }));
  await page.route('**/api/session-lookup/open', route => {
    const body = route.request().postDataJSON();
    opens.push(body);
    const created = { id: 'agy_imported', cwd: '/workspace/demo', name: 'Antigravity UI Audit', type: 'antigravity', alive: true };
    fixture.tabs.push(created);
    return route.fulfill({ json: created });
  });

  await page.locator('#workbench-lookup').click();
  await expect(page.locator('#session-lookup-modal')).toBeVisible();
  await page.locator('#session-lookup-input').fill(AGY_UUID);
  await page.locator('#session-lookup-form button').click();
  await expect(page.locator('#session-lookup-results')).toContainText('Antigravity');
  await expect(page.locator('#session-lookup-apply')).toContainText('唤醒并分屏');
  await page.locator('#session-lookup-apply').click();
  await expect(page.locator('#session-lookup-modal')).toBeHidden();
  expect(opens).toHaveLength(1);
  expect(opens[0]).toMatchObject({ query: AGY_UUID, expected: 'agy-snap-1', confirmed: true });
  expect(fixture.errors).toEqual([]);
});

test('antigravity mobile slash commands and versions modal show self-managed note + 1-decimal sub-10MB progress', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const fixture = await workspace(page, 'dark', {
    extraTabs: [AGY_TAB],
    initial: { panes: ['agy01'], active: 'agy01' },
  });
  await page.route('**/api/agents/versions*', route => route.fulfill({
    json: {
      current: { agent: 'antigravity', state: 'running' },
      resume: { agent: 'antigravity', ready: true, sessionId: AGY_UUID, expected: 'ver-snap' },
      agents: [
        {
          agent: 'codex',
          updatable: true,
          status: 'outdated',
          installed: '0.101.0',
          latest: '0.102.0',
          running: null,
          canUpdate: true,
          job: { phase: 'downloading', message: '正在下载更新包', received: 3670016, total: 8598323 },
        },
        {
          agent: 'antigravity',
          updatable: false,
          status: 'unknown',
          installed: '1.5.10',
          latest: null,
          running: '1.5.10',
          canUpdate: false,
          note: '通过原生命令 agy update 检查与更新',
        },
      ],
    },
  }));

  // Mobile quick slash commands for Antigravity
  await page.locator('#cap-commands').click();
  await expect(page.locator('#quick-commands')).toBeVisible();
  await expect(page.locator('#quick-commands-title')).toContainText('Antigravity');
  for (const cmd of ['/model', '/plan', '/boost', '/compact', '/status', '/help']) {
    await expect(page.locator('#quick-command-list')).toContainText(cmd);
  }
  await page.keyboard.press('Escape');

  // Versions modal: Antigravity shows 1.5.10 + agy update note, hides GitHub update buttons, keeps 重启并恢复
  await page.locator('#btn-versions-m').scrollIntoViewIfNeeded();
  await page.locator('#btn-versions-m').click();
  await expect(page.locator('#versions-modal')).toBeVisible();

  const agyRow = page.locator('.version-row[data-agent="antigravity"]');
  await expect(agyRow).toContainText('Antigravity');
  await expect(agyRow).toContainText('1.5.10');
  await expect(agyRow).toContainText('agy update');
  await expect(agyRow.locator('button[data-command="仅更新"]')).toHaveCount(0);
  await expect(agyRow.locator('button[data-command="更新并恢复"]')).toHaveCount(0);
  await expect(agyRow.locator('button[data-command="重启并恢复"]')).toBeEnabled();

  // Codex row verifies 1-decimal sub-10 MB download formatting (3.5 / 8.2 MB instead of 4 / 8 MB)
  const codexRow = page.locator('.version-row[data-agent="codex"]');
  await expect(codexRow).toContainText('3.5 / 8.2 MB');
  expect(fixture.errors).toEqual([]);
});
