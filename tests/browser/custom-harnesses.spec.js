const { test, expect } = require('@playwright/test');
const { workspace } = require('./workspace.fixture.cjs');

for (const theme of ['dark', 'light']) for (const width of [320, 390, 1440]) {
  test(`custom harness modal creates, nests Escape cleanly, and launches (${theme} ${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const fixture = await workspace(page, theme);

    if (width <= 820) await page.locator('#hamburger').click();
    const newBtn = width <= 820
      ? page.locator('#sidebar').getByRole('button', { name: '新终端', exact: true })
      : page.locator('#header-new');
    await newBtn.click();
    await expect(page.locator('#dir-modal')).toBeVisible();

    await page.locator('#btn-manage-harnesses').click();
    await expect(page.locator('#harness-modal')).toBeVisible();
    expect(await page.locator('#harness-command').evaluate(el => {
      const css = getComputedStyle(el);
      return css.borderTopStyle !== 'none' && parseFloat(css.borderTopWidth) > 0 && css.backgroundColor !== 'rgba(0, 0, 0, 0)';
    })).toBe(true);

    // Verify modal bounds fit viewport without horizontal overflow
    const fits = await page.locator('#harness-modal .harness-box').evaluate(el => {
      const r = el.getBoundingClientRect();
      return r.left >= 0 && r.right <= innerWidth && document.documentElement.scrollWidth <= innerWidth;
    });
    expect(fits).toBe(true);

    // Fill out Custom Harness form
    await page.locator('#harness-name').fill('Aider');
    await page.locator('#harness-command').fill('AIDER_DARK=1 aider --architect');
    await page.locator('#harness-continue').fill('--restore-chat-history');
    await page.locator('#harness-resume').fill('--resume {id}');
    await page.locator('#harness-quick').fill('/architect 架构, /clear 清空');
    await page.locator('#harness-alt-scroll').check();
    await page.locator('#harness-save').click();

    await expect(page.locator('#harness-list .harness-card')).toContainText('Aider');
    await expect(page.locator('#harness-list .harness-card')).toContainText('按 ID 恢复');
    await expect(page.locator('#harness-list .harness-card')).toContainText('全屏滚轮');

    // Run axe-core WCAG 2.2 AA audit on #harness-modal when available
    if (process.env.NODE_PATH) {
      const AxeBuilder = require('@axe-core/playwright').default;
      const axeRes = await new AxeBuilder({ page }).include('#harness-modal').withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']).analyze();
      expect(axeRes.violations).toEqual([]);
    }

    // Escape closes ONLY #harness-modal and preserves #dir-modal underneath!
    await page.keyboard.press('Escape');
    await expect(page.locator('#harness-modal')).toBeHidden();
    await expect(page.locator('#dir-modal')).toBeVisible();

    // Dynamic launch buttons appear immediately inside #mode-row
    const customGroup = page.locator('#custom-mode-groups .mode-group[data-agent="custom"]');
    await expect(customGroup).toBeVisible();
    await expect(customGroup.locator('button[data-mode="new"]')).toHaveText('Aider · 新对话');
    await expect(customGroup.locator('button[data-mode="continue"]')).toHaveText('续上次');

    // Launch Aider · 续上次
    await customGroup.locator('button[data-mode="continue"]').click();
    await expect(page.locator('#dir-modal')).toBeHidden();
    await expect(page.locator('.pane[data-agent="custom_aaaaaaa1"]')).toHaveCount(1);
    if (width > 820) {
      await expect(page.locator('.pane[data-agent="custom_aaaaaaa1"] .pane-agent')).toHaveText('Aider');
    }
    expect(fixture.errors).toEqual([]);
  });
}

test('custom harness supports bind + restart by session ID, copy ID, quick commands, and safe deletion', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const preset = {
    id: 'custom_12345678',
    name: 'Gemini CLI',
    command: 'gemini --sandbox',
    continueCommand: '--continue',
    resumeTemplate: '--resume {id}',
    altScroll: true,
    quickCommands: [{ command: '/plan', label: '规划' }, { command: '/clear', label: '清空' }],
  };
  const customTab = {
    id: 'cust01',
    name: 'Gemini Task',
    cwd: '/workspace/demo',
    type: 'custom_12345678',
    harnessName: 'Gemini CLI',
    harnessSnapshot: preset,
    hasResumeTemplate: true,
    quickCommands: preset.quickCommands,
    alive: true,
    activity: { phase: 'online', source: 'tmux' },
  };
  const fixture = await workspace(page, 'dark', {
    harnesses: [preset],
    extraTabs: [customTab],
    initial: { panes: ['cust01'], active: 'cust01' },
  });
  await page.evaluate(() => {
    window.copiedIds = [];
    document.execCommand = command => {
      if (command === 'copy') copiedIds.push(document.activeElement.value);
      return true;
    };
  });

  // 1. Mobile quick slash commands configured on the custom harness
  await page.locator('#cap-commands').click();
  await expect(page.locator('#quick-commands')).toBeVisible();
  await expect(page.locator('#quick-commands-title')).toContainText('Gemini CLI');
  await expect(page.locator('#quick-command-list')).toContainText('/plan');
  await expect(page.locator('#quick-command-list')).toContainText('/clear');
  await page.keyboard.press('Escape');

  // 2. Unbound copy session ID copies window ID cc_cust01
  await page.locator('#btn-copy-session-id').click();
  await expect.poll(() => page.evaluate(() => copiedIds)).toEqual(['cc_cust01']);

  // 3. Bind session ID via #btn-restart -> restart & resume -> copy bound ID
  await page.locator('#btn-restart').scrollIntoViewIfNeeded();
  await page.locator('#btn-restart').click();
  await expect(page.locator('.ui-dialog')).toContainText('原会话编号');
  await page.locator('.ui-dialog-input').fill('gem-run:09');
  await page.keyboard.press('Enter');

  await expect(page.locator('.ui-dialog')).toContainText('gem-run:09');
  await page.getByRole('button', { name: '重启并恢复', exact: true }).click();
  await expect.poll(() => fixture.requests.filter(r => r.path === '/api/sessions/cust01/restart' && r.method === 'POST')).toHaveLength(1);

  await page.locator('#btn-copy-session-id').click();
  await expect.poll(() => page.evaluate(() => copiedIds)).toEqual(['cc_cust01', 'gem-run:09']);

  // 4. Deleting the preset removes it from #mode-row without breaking the running pane's label
  await page.locator('#hamburger').click();
  await page.locator('#sidebar').getByRole('button', { name: '新终端', exact: true }).click();
  await page.locator('#btn-manage-harnesses').click();
  await page.locator('#harness-list .harness-card').getByRole('button', { name: /删除/ }).click();
  await page.locator('.ui-dialog').getByRole('button', { name: '删除', exact: true }).click();
  await expect(page.locator('#harness-list .harness-empty')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#custom-mode-groups .mode-group')).toHaveCount(0);
  await page.keyboard.press('Escape');
  expect(await page.evaluate(() => typeLabel(active.tab.type, active.tab))).toBe('Gemini CLI');
  expect(fixture.errors).toEqual([]);
});
