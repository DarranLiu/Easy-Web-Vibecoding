const { test, expect } = require('@playwright/test');
const { workspace } = require('./workspace.fixture.cjs');

function layout(...groups) {
  const screens = groups.map((panes, index) => ({
    id: 'screen' + index, name: 'Screen ' + index, panes, active: panes[0], direction: 'auto', ratios: {},
  }));
  return { revision: 2, screenSchema: 1, activeScreen: 'screen0', panes: screens[0].panes,
    active: screens[0].active, direction: 'auto', ratios: {}, screens };
}
const options = () => ({ deck: false, profile: 'review', completions: [], layouts: {
  '/api/layouts/desktop_user_review': layout(['demo02', 'demo01'], ['demo03'], ['demo04']),
  '/api/layouts/mobile_user_review': layout(['demo02'], ['demo03']),
} });
const inputs = page => page.evaluate(() => sent.filter(m => m.type === 'input').map(m => m.data).join(''));
const file = name => ({ name, mimeType: 'text/plain', buffer: Buffer.from('sample') });
function gate() {
  let release;
  const wait = new Promise(resolve => { release = resolve; });
  return { release, wait };
}

test('a command search and the split dialog own the first keystrokes even over a focused terminal', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  await page.locator('.pane-host').first().click();
  await page.keyboard.press('Control+Shift+p');
  await expect(page.locator('#ws-palette-input')).toBeFocused();
  await page.keyboard.type('abc');
  await page.keyboard.press('Enter');
  await expect(page.locator('#ws-palette-input')).toHaveValue('abc');
  await page.keyboard.press('Escape');
  await page.locator('#header-split').click();
  await page.evaluate(() => active.term.focus());
  await page.keyboard.insertText('目录');
  await expect(page.locator('#ws-split-search')).toHaveValue('目录');
  await page.keyboard.press('Escape');
  expect(await inputs(page)).toBe('');
  expect(f.errors).toEqual([]);
});

test('a slow save cannot hold screen focus or lose the latest selection', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  const hold = gate(), started = gate();
  await page.route('**/api/layouts/**', async route => {
    if (route.request().method() === 'PUT') { started.release(); await hold.wait; }
    await route.fallback();
  });
  try {
    await page.locator('[data-screen="screen1"]').click();
    await started.wait;
    await expect(page.locator('.pane.focused .xterm-helper-textarea')).toBeFocused();
    await page.keyboard.insertText('切屏后');
    await page.locator('[data-screen="screen2"]').click();
    await page.waitForFunction(() => active?.tab?.id === 'demo04' && active.ws.readyState === 1);
    await page.keyboard.insertText('继续');
    expect(await page.evaluate(() => sent.filter(m => m.type === 'input').map(m =>
      [new URL(m.socket).pathname, m.data]))).toEqual([['/ws/term/demo03', '切屏后'], ['/ws/term/demo04', '继续']]);
  } finally { hold.release(); }
  await page.evaluate(() => ccWorkspace.persist());
  await expect.poll(() => f.layouts['/api/layouts/desktop_user_review'].activeScreen).toBe('screen2');
  expect(f.errors).toEqual([]);
});

test('armed Ctrl is scoped to one terminal and cleared on a focus change', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  await page.locator('#cap-ctrl').click();
  await expect(page.locator('#cap-ctrl')).toHaveAttribute('aria-pressed', 'true');
  await page.locator('.pane-host').nth(1).click();
  await expect(page.locator('#cap-ctrl')).toHaveAttribute('aria-pressed', 'false');
  await page.keyboard.press('a');
  expect(await inputs(page)).toBe('a');
  expect(f.errors).toEqual([]);
});

test('multiple uploads keep their original directory while the user navigates', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  const paths = [], hold = gate(), started = gate();
  await page.route('**/api/fs/upload', async route => {
    const data = route.request().postDataBuffer().toString('utf8');
    paths.push([data.match(/name="parent"\r\n\r\n([^\r]+)/)[1], data.match(/filename="([^"]+)"/)[1]]);
    if (paths.length === 1) { started.release(); await hold.wait; }
    await route.fulfill({ json: { ok: true } });
  });
  await page.locator('#header-new').click();
  const src = page.locator('#dir-list .dir-row .nm').filter({ hasText: 'src' });
  await src.waitFor();
  try {
    await page.locator('#dir-upload-input').setInputFiles(['A', 'B', 'C'].map(file));
    await started.wait;
    await expect(page.locator('#dir-upload')).toBeDisabled();
    await src.click();
    await page.waitForFunction(() => dirCurrentPath.endsWith('/src'));
  } finally { hold.release(); }
  await expect(page.locator('#dir-transfers summary')).toContainText('已上传 3 个文件');
  expect(paths).toEqual(['A', 'B', 'C'].map(name => ['/workspace/demo', name]));
  expect(await page.evaluate(() => dirCurrentPath)).toBe('/workspace/demo/src');
  expect(f.errors).toEqual([]);
});

test('duplicate uploads require skip or save as and continue the remaining files', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  const files = [];
  await page.route('**/api/fs/upload', async route => {
    const name = route.request().postDataBuffer().toString('utf8').match(/filename="([^"]+)"/)[1];
    files.push(name);
    await route.fulfill({ status: ['A', 'B'].includes(name) ? 409 : 200, json: {} });
  });
  await page.locator('#header-new').click();
  await page.locator('#dir-list .dir-row .nm').first().waitFor();
  await page.locator('#dir-upload-input').setInputFiles(['A', 'B', 'C'].map(file));
  await expect(page.locator('.ui-dialog-input')).toHaveValue('A');
  await page.getByRole('button', { name: '跳过', exact: true }).click();
  await expect(page.locator('.ui-dialog-input')).toHaveValue('B');
  await page.locator('.ui-dialog-input').fill('B2');
  await page.getByRole('button', { name: '另存为', exact: true }).click();
  await expect(page.locator('#dir-transfers summary')).toContainText('未完成 1 个');
  await expect(page.locator('#dir-transfers li').first()).toContainText('原文件未覆盖');
  expect(files).toEqual(['A', 'B', 'B2', 'C']);
  expect(await inputs(page)).toBe('');
  expect(f.errors).toEqual([]);
});

test('aborting a picture cannot close a later dialog or type a stale path', async ({ page }) => {
  const f = await workspace(page, 'light', options());
  const started = gate(), finished = gate(), hold = gate();
  await page.route('**/api/term/image', async route => {
    started.release(); await hold.wait;
    try { await route.fulfill({ json: { path: '/workspace/demo/old.png' } }); }
    finally { finished.release(); }
  });
  const pic = name => ({ name, mimeType: 'image/png',
    buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKWQAAAAASUVORK5CYII=', 'base64') });
  const open = async name => {
    await page.locator('#btn-img').click();
    await page.locator('#img-file-input').setInputFiles(pic(name));
    await page.locator('#img-previews .img-thumb').waitFor();
  };
  try {
    await open('first.png');
    await page.locator('#img-send').click();
    await started.wait;
    await page.locator('#img-close').click();
    await expect(page.locator('#img-modal')).toBeHidden();
    await open('second.png');
  } finally { hold.release(); }
  await finished.wait;
  await expect(page.locator('#img-modal')).toBeVisible();
  await expect(page.locator('#img-send')).toBeEnabled();
  await expect(page.locator('#img-previews .img-thumb')).toHaveCount(1);
  expect(await inputs(page)).toBe('');
  expect(f.errors).toEqual([]);
});

test('command palette hands off to a search dialog without waiting for animations', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  await page.locator('.pane-host').first().click();
  await page.keyboard.press('Control+Shift+p');
  await page.keyboard.insertText('分屏');
  await page.keyboard.press('Enter');
  await page.keyboard.insertText('Claude');
  await expect(page.locator('#ws-split-search')).toHaveValue('Claude');
  await page.keyboard.press('Escape');
  await expect(page.locator('#ws-split-modal')).toBeHidden();
  expect(await inputs(page)).toBe('');
  expect(f.errors).toEqual([]);
});

test('startup outage retries automatically, never treating it as an empty layout', async ({ page }) => {
  const f = await workspace(page, 'light', options());
  const snapshot = JSON.stringify(f.layouts);
  let requests = 0;
  await page.route('**/api/sessions', route => !requests++ ?
    route.fulfill({ status: 503, json: { detail: 'Temporary' } }) : route.fallback());
  await page.reload();
  await expect(page.locator('#empty-retry')).toBeVisible();
  await expect(page.locator('#empty-new')).toBeHidden();
  await expect(page.locator('#ws-screen-add')).toBeDisabled();
  await page.waitForFunction(() => ccWorkspace.ready && active?.ws?.readyState === 1);
  expect(requests).toBeGreaterThanOrEqual(2);
  expect(await page.evaluate(() => panes.map(p => p.tab.id))).toEqual(['demo02', 'demo01']);
  expect(JSON.stringify(f.layouts)).toBe(snapshot);
  expect(f.errors).toEqual([]);
});

test('stale inventory cannot recover a live socket; disconnected sessions retain their slot', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  const tab = f.tabs.find(t => t.id === 'demo02');
  tab.name = 'Updated on desktop';
  await page.evaluate(() => loadTabs());
  await expect(page.locator('.pane.focused .pane-name')).toHaveText(tab.name);
  await expect(page.locator('#workspace-project')).toHaveText(tab.name);
  tab.alive = false; tab.continuity = { eligible: true, expected: 'old-run' };
  await page.evaluate(() => { window.originalSocket = active.ws; return loadTabs(); });
  expect(await page.evaluate(() => active.ws === originalSocket && active.tab.alive)).toBe(true);
  expect(f.requests.filter(r => r.path.endsWith('/restore'))).toHaveLength(0);
  delete tab.continuity;
  await page.evaluate(() => { active.ws.close(); return loadTabs(); });
  await expect(page.locator('.pane.focused .ws-offline-pane')).toBeVisible();
  expect(await page.evaluate(() => panes.map(p => p.tab?.id || p.savedId))).toEqual(['demo02', 'demo01']);
  expect(f.errors).toEqual([]);
});

test('input notices distinguish shared history and maintenance, without replay', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  const notify = state => page.evaluate(state => {
    active.ws.onmessage({ data: JSON.stringify({ type: 'input_state', state }) });
  }, state);
  const alert = page.locator('.pane.focused .pane-state');
  await notify('locked');
  await expect(alert).toContainText('只读');
  await page.locator('.pane-host').first().click();
  await page.keyboard.insertText('not sent');
  await expect.poll(() => page.evaluate(() => sent.some(m => m.type === 'input_status'))).toBe(true);
  await notify('shared_history');
  await expect(alert).toContainText('共享历史');
  await page.keyboard.insertText('also blocked');
  await alert.locator('button').click();
  expect(await page.evaluate(() => sent.filter(m => m.type === 'return_live'))).toHaveLength(1);
  await notify('ready');
  await expect(alert).toBeHidden();
  await page.keyboard.insertText('可用');
  expect(await inputs(page)).toBe('可用');
  expect(f.errors).toEqual([]);
});

test('status loss during restart stays read-only and a manual recheck only performs GET', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  const job = { agent: 'codex', requestId: 'job1', sid: 'demo02', phase: 'restarting', message: '正在恢复' };
  const methods = [];
  let recovered = false;
  await page.route('**/api/agents/versions?*', route => route.fulfill({ json: {
    agents: [{ agent: 'codex', installed: '1', running: '1', latest: '1', status: 'latest', job }],
    current: { agent: 'codex' }, resume: { agent: 'codex', ready: true },
  } }));
  await page.route('**/api/agents/codex/update', route => {
    methods.push(route.request().method());
    return route.fulfill(recovered ? { json: { ...job, phase: 'complete', message: '已恢复' } } :
      { status: 503, json: { detail: 'temporary' } });
  });
  await page.locator('#btn-versions').click();
  await expect(page.locator('#versions-status')).toContainText('重新核对');
  await page.locator('#versions-close').click();
  await page.locator('.pane-host').first().click();
  await page.keyboard.insertText('blocked');
  const status = page.locator('.pane.focused .pane-state');
  await expect(status).toContainText('待核实');
  recovered = true;
  await status.locator('button').click();
  await expect(status).toBeHidden();
  await page.locator('.pane-host').first().click();
  await page.keyboard.insertText('new');
  expect(await inputs(page)).toBe('new');
  expect(methods.length).toBeGreaterThanOrEqual(2);
  expect(new Set(methods)).toEqual(new Set(['GET']));
  expect(f.errors).toEqual([]);
});

test('a narrow inspector uses temporary tabs and restores all four terminals and ratios intact', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const ids = ['demo02', 'demo01', 'demo03', 'demo04'];
  const f = await workspace(page, 'light', { deck: true, initial: { panes: ids, active: 'demo02',
    ratios: { cols: [1, 1.2], rows: [1.1, 1, 1, 1] } } });
  await page.waitForFunction(() => panes.length === 4 && panes.every(p => p.ws.readyState === 1));
  await page.evaluate(() => { window.original = panes.map(p => [p.term, p.ws]); window.fr = JSON.stringify(gridFr); });
  for (const [width, height] of [[821, 768], [900, 600]]) {
    await page.setViewportSize({ width, height });
    await expect(page.locator('#compact-panes button')).toHaveCount(4);
    await expect(page.locator('.pane:visible')).toHaveCount(1);
    await page.locator('#compact-panes button').nth(2).click();
    await expect(page.locator('.pane.focused .xterm-helper-textarea')).toBeFocused();
    await expect.poll(() => page.evaluate(() => active.term.rows)).toBeGreaterThan(10);
    expect(await page.evaluate(() => [active.tab.id, maximizedPane])).toEqual(['demo03', null]);
    await page.locator('.pane.focused .pane-more:visible').count().then(async count => {
      if (!count) return;
      await page.locator('.pane.focused .pane-more').click();
      await expect(page.locator('.pane-commands')).toContainText('重启并恢复原会话');
      await page.keyboard.press('Escape');
    });
  }
  await page.setViewportSize({ width: 1024, height: 768 });
  await expect(page.locator('#compact-panes')).toBeHidden();
  await expect(page.locator('.pane:visible')).toHaveCount(4);
  await expect.poll(() => page.evaluate(() => Math.min(...panes.map(p => p.term.rows)))).toBeGreaterThan(8);
  expect(await page.evaluate(() => panes.every((p, i) => p.term === original[i][0] && p.ws === original[i][1]) &&
    JSON.stringify(gridFr) === fr && paneDirMode() === 'auto')).toBe(true);
  expect(await inputs(page)).toBe('');
  expect(f.errors).toEqual([]);
});

test.describe('phone layout', () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });

  test('rotation retains the mobile profile, draft, connection, and keyboard-safe screen controls', async ({ page }) => {
    const opts = options();
    const saved = JSON.stringify(opts.layouts);
    const f = await workspace(page, 'dark', opts);
    await page.evaluate(() => { window.kept = active.term; window.originalSocket = active.ws; });
    const heights = [];
    for (const [width, height] of [[844, 390], [932, 430], [390, 559], [390, 560]]) {
      await page.setViewportSize({ width, height });
      await expect.poll(() => page.evaluate(() => active.host.clientHeight > 100 &&
        active.host.querySelector('.xterm-screen').clientHeight <= active.host.clientHeight)).toBe(true);
      expect(await page.evaluate(() => mqMobile.matches && panes.length === 1 &&
        active.term === kept && active.ws === originalSocket && active.tab.id === 'demo02')).toBe(true);
      if (width === 390) heights.push((await page.locator('.pane-host').boundingBox()).height);
    }
    expect(Math.abs(heights[1] - heights[0])).toBeLessThanOrEqual(2);
    expect(await page.locator('#sidebar').evaluate(el => el.inert)).toBe(true);
    await page.locator('#ws-mobile-deck').click();
    await page.locator('[data-panel="files"]').click();
    await page.locator('[data-file="/workspace/demo/index.js"]').click();
    await page.locator('#ws-editor-text').fill('unsaved');
    await page.locator('#ws-deck-actions button').click();
    await page.locator('#ws-mobile-deck').click();
    await expect(page.locator('#ws-editor-text')).toBeVisible();
    await expect(page.locator('#ws-editor-text')).toHaveValue('unsaved');
    await expect(page.locator('.ui-dialog')).toHaveCount(0);
    expect(JSON.stringify(opts.layouts)).toBe(saved);
    expect(f.errors).toEqual([]);
  });

  test('switching to a session on another screen does not take it from its owner', async ({ page }) => {
    const opts = options(), key = '/api/layouts/mobile_user_review';
    const f = await workspace(page, 'dark', opts);
    await page.locator('#btn-split').click();
    await page.locator('#ws-split-list input[data-session="demo03"]').check();
    await expect(page.locator('#ws-split-apply')).toHaveText('前往该屏幕');
    await page.locator('#ws-split-apply').click();
    await page.waitForFunction(() => active?.tab.id === 'demo03' && active.ws.readyState === 1);
    await page.evaluate(() => ccWorkspace.persist());
    expect(opts.layouts[key].screens.map(s => s.panes)).toEqual([['demo02'], ['demo03']]);
    expect(f.errors).toEqual([]);
  });
});

test('UI density changes survive reload without remounting terminals or overriding terminal size', async ({ page }) => {
  const f = await workspace(page, 'dark', { ...options(), deck: true });
  await page.locator('[data-panel="settings"]').click();
  await page.evaluate(() => {
    setFont(15);
    window.original = panes.map(p => [p.term, p.ws]);
  });
  const comfortable = page.locator('#cc-density [value="comfortable"]');
  await comfortable.click();
  await expect(comfortable).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('.pane-bar').first()).toHaveCSS('height', '34px');
  expect(await page.evaluate(() => panes.every((p, i) => p.term === original[i][0] && p.ws === original[i][1] &&
    p.term.options.fontSize === 15))).toBe(true);
  await page.reload();
  await page.waitForFunction(() => ccWorkspace.ready && active?.ws?.readyState === 1);
  await expect(page.locator('html')).toHaveAttribute('data-density', 'comfortable');
  expect(await page.evaluate(() => active.term.options.fontSize)).toBe(15);
  await page.locator('[data-panel="settings"]').click();
  await page.locator('#cc-density [value="compact"]').click();
  await expect(page.locator('.pane-bar').first()).toHaveCSS('height', '28px');
  expect(f.errors).toEqual([]);
});

test('scrolling down to the latest output makes subsequent receipts readable again', async ({ page }) => {
  const opts = options(), f = await workspace(page, 'dark', opts);
  await page.bringToFront();
  const area = page.locator('.pane-host').first();
  await area.click();
  await page.mouse.wheel(0, 80);
  await page.evaluate(() => active.term.scrollToBottom());
  opts.completions = [{ sid: 'demo02', id: 'finished1', time: Date.now() / 1000 }];
  await page.evaluate(async () => {
    await new Promise(resolve => active.term.write('\r\nReady\r\n', resolve));
    await ccUnread.refresh(true);
  });
  await expect.poll(() => opts.completions.length).toBe(0);
  await expect(page.locator('.pane.ws-unread-pane')).toHaveCount(0);
  expect(f.errors).toEqual([]);
});

for (const width of [320, 900, 1440]) {
  test('reopening a later screen reveals its tab without losing the add button at ' + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 820 });
    const extraTabs = Array.from({ length: 15 }, (_, i) => ({
      id: 'session' + i, name: 'Terminal ' + i, cwd: '/workspace/demo', type: 'shell', alive: true,
    }));
    const saved = layout(...extraTabs.map(t => [t.id]));
    saved.screens.forEach(s => { s.name = '工作区多屏幕长标题 - ' + s.id; });
    saved.activeScreen = 'screen14';
    saved.active = 'session14';
    saved.panes = [saved.active];
    const fixture = await workspace(page, 'dark', {
      profile: 'review', extraTabs, deck: false,
      layouts: { ['/api/layouts/' + (width < 821 ? 'mobile' : 'desktop') + '_user_review']: saved },
    });
    const selected = page.locator('#ws-screen-tabs [aria-selected="true"]');
    await expect(selected).toHaveAttribute('data-screen', 'screen14');
    await expect(selected).toBeInViewport({ ratio: 0.99 });
    await expect(page.locator('#ws-screen-add')).toBeInViewport({ ratio: 1 });
    const strip = page.locator('#ws-screen-tabs');
    const end = await strip.evaluate(el => el.scrollLeft);
    expect(end).toBeGreaterThan(0);
    await strip.dispatchEvent('wheel', { deltaY: -54, bubbles: true });
    expect(await strip.evaluate(el => el.scrollLeft)).toBeLessThan(end);
    await selected.focus();
    await page.keyboard.press('Home');
    await expect(selected).toHaveAttribute('data-screen', 'screen0');
    await expect(selected).toBeInViewport({ ratio: 0.99 });
    await expect(page.locator('#ws-screen-add')).toBeInViewport({ ratio: 1 });
    expect(await inputs(page)).toBe('');
    expect(fixture.errors).toEqual([]);
  });
}

test('session status remains readable and the default name only appears once on a narrow sidebar', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 690 });
  const f = await workspace(page, 'dark', { ...options(), deck: true });
  const row = page.locator('.ws-session[data-session="demo02"]');
  await expect(row.locator('.ws-session-phase')).toHaveText('处理中');
  expect((await row.innerText()).match(/Codex/g)).toHaveLength(1);
  const clipped = await page.locator('.ws-session-meta:visible').evaluateAll(items => items.some(item => {
    const phase = item.querySelector('.ws-session-phase').getBoundingClientRect();
    const meta = item.getBoundingClientRect();
    return phase.left < meta.left || phase.right > meta.right + 0.5 || phase.bottom > meta.bottom + 0.5;
  }));
  expect(clipped).toBe(false);
  expect(f.errors).toEqual([]);
});

test('a workspace metadata outage keeps live terminals responsive and can be retried without remounting', async ({ page }) => {
  const opts = { ...options(), workspacesFailure: true };
  const f = await workspace(page, 'dark', opts);
  const retry = page.getByRole('button', { name: '重新读取工作区' });
  await expect(retry).toBeEnabled();
  await expect(page.locator('.ws-workspace [class="ws-workspace-main"] b')).toHaveText('全部终端');
  expect(f.requests.some(r => r.path === '/api/fleet')).toBe(true);
  await page.evaluate(() => {
    window.originalTab = active;
    window.originalSocket = active.ws;
    active.term.focus();
  });
  await page.keyboard.type('checking');
  await expect.poll(() => inputs(page)).toBe('checking');
  opts.workspacesFailure = false;
  await retry.click();
  await expect(retry).toBeHidden();
  await expect(page.locator('[data-workspace="ws_demo"]')).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('[data-group="ws_demo"] [data-session="demo02"] .ws-session-open')).toHaveAttribute('aria-current', 'true');
  expect(await page.evaluate(() => active === originalTab && active.ws === originalSocket)).toBe(true);
  expect(await inputs(page)).toBe('checking');
  expect(f.errors).toEqual([]);
});

test.describe('temporary mobile reading view', () => {
  test.use({ hasTouch: true, isMobile: true });
  for (const [width, height] of [[390, 844], [844, 390]]) {
    test('expands without focusing the keyboard, changing the profile or remounting at ' + width, async ({ page }) => {
      await page.setViewportSize({ width, height });
      const f = await workspace(page, 'dark', options());
      await page.evaluate(() => {
        window.original = { ws: active.ws, term: active.term, focused: 0 };
        document.activeElement?.blur();
        active.host.addEventListener('focusin', () => original.focused++);
      });
      const before = await page.evaluate(() => active.term.rows);
      const expand = page.locator('.pane-expand');
      await expand.tap();
      await expect(expand).toHaveAccessibleName('退出专注视图');
      await expect(page.locator('#topbar')).toBeHidden();
      await expect(page.locator('#term-header')).toBeHidden();
      await expect(page.locator('#ws-screen-bar')).toBeHidden();
      await expect(page.locator('#auxbar')).toBeVisible();
      await expect.poll(() => page.evaluate(() => active.term.rows)).toBeGreaterThan(before);
      await expand.tap();
      await expect(page.locator('#ws-screen-bar')).toBeVisible();
      await expect(page.locator('#term-header')).toBeVisible();
      await expect.poll(() => page.evaluate(() => active.term.rows)).toBe(before);
      expect(await page.evaluate(() => [active.ws === original.ws, active.term === original.term, original.focused])).toEqual([true, true, 0]);
      expect(f.requests.filter(r => r.path.startsWith('/api/layouts/') && r.method === 'PUT')).toEqual([]);
      await expand.tap();
      await page.locator('.pane-x').tap();
      await expect(page.locator('#topbar')).toBeVisible();
      await expect(page.locator('#ws-screen-bar')).toBeVisible();
      expect(await inputs(page)).toBe('');
      expect(f.requests.filter(r => r.path.startsWith('/api/sessions/') && r.method !== 'GET')).toEqual([]);
      expect(f.errors).toEqual([]);
    });
  }
});

test('only a confirmed native Codex normalizes wheel deltas, without changing split focus', async ({ page }) => {
  const f = await workspace(page, 'dark', options());
  const result = await page.evaluate(async () => {
    const codex = panes.find(p => p.tab.id === 'demo02'), other = panes.find(p => p !== codex);
    focusPane(other);
    const term = codex.term;
    await new Promise(resolve => term.write('\x1b[?1049h\x1b[?1003h\x1b[?1006hDemo\r\n', resolve));
    const surface = term.element.querySelector('.xterm-screen'), rect = surface.getBoundingClientRect();
    const wheel = (lines, y) => surface.dispatchEvent(new WheelEvent('wheel', {
      bubbles: true, cancelable: true, deltaY: lines, deltaMode: 1, clientX: rect.left + 12, clientY: y,
    }));
    codex.tab.codexWheel = true;
    window.sent = [];
    wheel(-3, rect.top + 2);
    wheel(1, rect.bottom - 3);
    const normalized = window.sent.slice();
    codex.tab.codexWheel = false;
    window.sent = [];
    wheel(-3, rect.top + 20);
    return {
      normalized, native: window.sent, stayed: active === other, socket: codex.ws.url, rows: term.rows,
    };
  });
  expect(result.normalized).toEqual([
    { type: 'scroll', socket: result.socket, lines: -3, row: 1, codexWheel: true },
    { type: 'scroll', socket: result.socket, lines: 1, row: result.rows, codexWheel: true },
  ]);
  expect(result.native.some(m => m.type === 'input' && /\x1b\[<64;/.test(m.data))).toBe(true);
  expect(result.native.some(m => m.type === 'scroll')).toBe(false);
  expect(result.stayed).toBe(true);
  expect(f.errors).toEqual([]);
});

for (const count of [4, 44, 104, 254]) {
  test('pane focus keeps existing tree nodes and sockets with ' + count + ' sessions', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const extraTabs = Array.from({ length: count - 4 }, (_, i) => ({
      id: 'z' + String(i).padStart(5, '0'), cwd: '/workspace/example-' + Math.floor(i / 5),
      name: 'Session ' + i, type: i % 2 ? 'codex' : 'claude', alive: i % 4 === 0,
      activity: { phase: i % 4 === 0 ? 'online' : 'offline' },
    }));
    const extraSpaces = Array.from({ length: extraTabs.length / 5 }, (_, i) => ({
      id: 'ws_extra_' + i, name: 'Space ' + i, cwd: extraTabs[i * 5].cwd, revision: 1, pinned: false,
      members: extraTabs.slice(i * 5, i * 5 + 5).map(t => t.id),
    }));
    const f = await workspace(page, 'dark', {
      ...options(), extraTabs, extraSpaces, layouts: {
        '/api/layouts/desktop_user_review': layout(['demo02', 'demo01', 'demo03', 'demo04']),
      },
    });
    await page.waitForFunction(() => panes.length === 4 && panes.every(p => p.ws?.readyState === 1));
    const result = await page.evaluate(async () => {
      const list = document.querySelector('#ws-workspace-list'), original = [...list.querySelectorAll('.ws-tree-group')];
      const nodes = original.map(el => el.querySelector('.ws-workspace'));
      const sockets = panes.map(p => p.ws), times = [], mutations = [];
      const observer = new MutationObserver(() => {});
      observer.observe(list, { childList: true, subtree: true, characterData: true, attributes: true });
      for (let i = 0; i < 23; i++) {
        await new Promise(resolve => requestAnimationFrame(resolve));
        const start = performance.now();
        focusPane(panes[(panes.indexOf(active) + 1) % 4], false);
        const elapsed = performance.now() - start, edits = observer.takeRecords().length;
        if (i >= 3) { times.push(elapsed); mutations.push(edits); }
      }
      observer.disconnect();
      const summary = a => { a.sort((x, y) => x - y); return { median: a[9], p95: a[18] }; };
      return {
        sessions: state.tabs.length, groups: original.length, stable: nodes.every(n => n.isConnected),
        sockets: panes.every((p, i) => p.ws === sockets[i]),
        legacy: document.querySelector('#chat-list').childElementCount,
        synchronousMs: summary(times), sidebarEdits: summary(mutations),
      };
    });
    expect(result).toMatchObject({ sessions: count, groups: extraSpaces.length + 2, stable: true, sockets: true, legacy: 0 });
    if (process.env.WEBCC_UI_AUDIT) console.log('focus-benchmark', JSON.stringify(result));
    expect(f.errors).toEqual([]);
  });
}
