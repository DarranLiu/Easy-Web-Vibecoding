const { test, expect } = require('@playwright/test');
const { workspace } = require('./workspace.fixture.cjs');

for (const theme of ['dark', 'light']) for (const width of [320, 390, 1440]) {
  test(`clone icon opens cross-agent context clone modal, keeps exact cwd, and passes WCAG (${theme} ${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const customPreset = {
      id: 'custom_99887766',
      name: 'Aider',
      command: 'aider --architect',
      promptTemplate: '--message {prompt}',
      quickCommands: [],
    };
    const fixture = await workspace(page, theme, {
      harnesses: [customPreset],
      initial: { panes: ['demo02'], active: 'demo02' },
    });

    await page.evaluate(() => {
      window.sourceRef = { pane: active, term: active.term, ws: active.ws };
    });

    // Trigger via pane header .pane-clone on desktop, or toolbar #btn-clone on mobile single-pane
    if (width > 820) {
      const paneClone = page.locator('.pane[data-agent="codex"] .pane-clone');
      await expect(paneClone).toBeVisible();
      await paneClone.click();
    } else {
      await page.locator('#btn-clone').scrollIntoViewIfNeeded();
      await page.locator('#btn-clone').click();
    }

    await expect(page.locator('#clone-modal')).toBeVisible();
    await expect(page.locator('#clone-source-cwd')).toHaveText('/workspace/demo');
    expect(await page.locator('#clone-note').evaluate(el => {
      const css = getComputedStyle(el);
      return css.borderTopStyle !== 'none' && parseFloat(css.borderTopWidth) > 0 && css.backgroundColor !== 'rgba(0, 0, 0, 0)';
    })).toBe(true);
    await expect(page.locator('#clone-source-detail')).toContainText('87654321-1234-4234-8234-123456789abc');

    // Verify modal fits cleanly inside viewport without horizontal overflow
    const fits = await page.locator('#clone-modal .clone-box').evaluate(el => {
      const r = el.getBoundingClientRect();
      return r.left >= 0 && r.right <= innerWidth && document.documentElement.scrollWidth <= innerWidth;
    });
    expect(fits).toBe(true);

    // Run live axe-core WCAG 2.2 AA audit on #clone-modal
    if (process.env.NODE_PATH) {
      const AxeBuilder = require('@axe-core/playwright').default;
      const axeRes = await new AxeBuilder({ page }).include('#clone-modal').withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']).analyze();
      expect(axeRes.violations).toEqual([]);
    }

    // Select cross-agent target: Antigravity (from Codex source!)
    await page.locator('#clone-targets button[data-target-type="antigravity"]').click();
    await expect(page.locator('#clone-targets button[data-target-type="antigravity"]')).toHaveAttribute('aria-checked', 'true');
    await page.locator('#clone-note').fill('继续排查并优化前端性能');
    await page.locator('#clone-submit').click();

    await expect(page.locator('#clone-modal')).toBeHidden();

    // Verify POST /api/sessions/demo02/clone payload
    const cloneReqs = fixture.requests.filter(r => r.path === '/api/sessions/demo02/clone' && r.method === 'POST');
    expect(cloneReqs).toHaveLength(1);
    expect(cloneReqs[0].body).toEqual({
      targetType: 'antigravity',
      autoSync: true,
      note: '继续排查并优化前端性能',
    });

    // Cloned window has exact same cwd (/workspace/demo) and never sent input to source Codex terminal
    expect(await page.evaluate(() => active.tab.cwd)).toBe('/workspace/demo');
    expect(await page.evaluate(() => active.tab.type)).toBe('antigravity');
    if (width > 820) {
      expect(await page.evaluate(() => panes.length)).toBe(2);
      expect(await page.evaluate(() => panes[0] === sourceRef.pane && panes[0].term === sourceRef.term && panes[0].ws === sourceRef.ws)).toBe(true);
    }
    expect(await page.evaluate(() => sent.filter(m => m.type === 'input'))).toEqual([]);
    expect(fixture.errors).toEqual([]);
  });
}

test('sidebar session actions also expose cross-harness context clone into a Custom Harness', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const customPreset = {
    id: 'custom_99887766',
    name: 'Qwen Harness',
    command: 'qwen-agent --interactive',
    promptTemplate: '--prompt {prompt}',
    quickCommands: [],
  };
  const fixture = await workspace(page, 'dark', {
    harnesses: [customPreset],
    initial: { panes: ['demo03'], active: 'demo03' },
  });

  // Clone Claude Code (demo03, /workspace/tools) -> Custom Harness (Qwen Harness) via sidebar actions menu
  await page.locator('[data-group="ws_tools"] [data-session="demo03"] .ws-session-actions').click();
  await page.getByRole('button', { name: '克隆上下文到新窗口（支持跨 Agent）…', exact: true }).click();
  await expect(page.locator('#clone-modal')).toBeVisible();
  await expect(page.locator('#clone-source-cwd')).toHaveText('/workspace/tools');

  await page.locator('#clone-targets button[data-target-type="custom_99887766"]').click();
  await page.locator('#clone-submit').click();
  await expect(page.locator('#clone-modal')).toBeHidden();

  // Cloned custom harness opens side-by-side in exact /workspace/tools directory and joins ws_tools workspace!
  expect(await page.evaluate(() => active.tab.cwd)).toBe('/workspace/tools');
  expect(await page.evaluate(() => active.tab.type)).toBe('custom_99887766');
  await expect(page.locator('.pane[data-agent="custom_99887766"] .pane-agent')).toHaveText('Qwen Harness');
  await expect(page.locator('[data-group="ws_tools"] [data-session="clone05"]')).toBeVisible();
  expect(fixture.errors).toEqual([]);
});
