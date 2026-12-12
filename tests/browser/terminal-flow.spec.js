const { test, expect } = require('@playwright/test');
const { workspace } = require('./workspace.fixture.cjs');

async function ready(page) {
  await page.waitForFunction(() => active?.ws?.readyState === 1);
}

test('output credits count UTF-8 bytes only after parser completion', async ({ page }) => {
  await workspace(page);
  await ready(page);
  await page.evaluate(() => {
    window.sent = [];
    window.parseCallbacks = [];
    active.term.write = (_bytes, callback) => parseCallbacks.push(callback);
    const bytes = new TextEncoder().encode('中文输入和输出🙂');
    window.expectedCredit = bytes.byteLength;
    active.ws.onmessage({ data: bytes.buffer });
  });
  expect(await page.evaluate(() => sent.filter(m => m.type === 'ack'))).toEqual([]);
  expect(await page.evaluate(() => new URL(active.ws.url).searchParams.get('flow'))).toBe('1');
  await page.evaluate(() => parseCallbacks.shift()());
  await expect.poll(() => page.evaluate(() => sent.filter(m => m.type === 'ack').reduce((n, m) => n + m.bytes, 0)))
    .toBe(await page.evaluate(() => expectedCredit));
});

test('small output is acknowledged in batches and old callbacks cannot credit a new connection', async ({ page }) => {
  await workspace(page);
  await ready(page);
  await page.evaluate(() => {
    window.sent = [];
    window.oldTermWrite = active.term.write;
    window.parseCallbacks = [];
    active.term.write = (_bytes, callback) => parseCallbacks.push(callback);
    for (let i = 0; i < 100; i++) active.ws.onmessage({ data: new TextEncoder().encode('x').buffer });
    parseCallbacks.splice(0, 90).forEach(callback => callback());
  });
  await expect.poll(() => page.evaluate(() => sent.filter(m => m.type === 'ack').length)).toBe(1);
  expect(await page.evaluate(() => sent.find(m => m.type === 'ack').bytes)).toBe(90);
  await page.evaluate(() => {
    window.oldSocket = active.ws;
    active.term.write = oldTermWrite;
    active._resumeConnection();
  });
  await page.waitForFunction(() => active.ws !== oldSocket && active.ws?.readyState === 1);
  await page.evaluate(() => parseCallbacks.forEach(callback => callback()));
  await page.waitForTimeout(60);
  expect(await page.evaluate(() => sent.filter(m => m.type === 'ack').length)).toBe(1);
});

test('input overload is visible and reconnect never replays terminal input', async ({ page }) => {
  await workspace(page);
  await ready(page);
  await page.evaluate(() => {
    window.sent = []; window.fullSocket = active.ws;
    fullSocket.close(); fullSocket.onclose({ code: 1013 });
  });
  await expect(page.locator('#toast')).toContainText('终端输入积压');
  await page.waitForFunction(() => active.ws !== fullSocket && active.ws?.readyState === 1);
  expect(await page.evaluate(() => sent.filter(message => message.type === 'input'))).toEqual([]);
});

for (const mobile of [false, true]) test(`bounded ${mobile ? 'mobile' : 'four-pane'} output benchmark`, async ({ page }, testInfo) => {
  test.setTimeout(45000);
  await page.setViewportSize(mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 });
  await workspace(page, 'dark', { deck: false, initial: {
    panes: mobile ? ['demo01'] : ['demo01', 'demo02', 'demo03', 'demo04'], active: 'demo01',
  } });
  await page.waitForFunction(count => panes.length === count && panes.every(p => p.ws?.readyState === 1), mobile ? 1 : 4);
  const report = await page.evaluate(async () => {
    const longTasks = [];
    const observer = typeof PerformanceObserver === 'function' ? new PerformanceObserver(list => {
      for (const entry of list.getEntries()) longTasks.push(entry.duration);
    }) : null;
    observer?.observe({ type: 'longtask', buffered: false });
    const began = performance.now();
    const results = await Promise.all(panes.map((pane, index) => new Promise((resolve, reject) => {
      const socket = pane.ws, originalSend = socket.send.bind(socket);
      const marker = 'END-FLOW-' + index;
      const payload = new TextEncoder().encode(('\x1b[36mOutput 中文 0123456789\x1b[0m\r\n').repeat(16000) + marker + '\r\n');
      let sentBytes = 0, processed = 0, peak = 0, messages = 0, input = false;
      const timeout = setTimeout(() => reject(new Error('Output credit stalled')), 20000);
      function pump() {
        while (sentBytes < payload.length && sentBytes - processed < 262144) {
          const size = Math.min(16384, payload.length - sentBytes, 262144 - (sentBytes - processed));
          const chunk = payload.slice(sentBytes, sentBytes + size);
          sentBytes += size; peak = Math.max(peak, sentBytes - processed);
          socket.onmessage({ data: chunk.buffer });
        }
      }
      socket.send = data => {
        const message = JSON.parse(data);
        if (message.type === 'ack') {
          processed += message.bytes; messages++;
          if (processed > sentBytes) return reject(new Error('Excess output credit'));
          if (processed === payload.length) {
            clearTimeout(timeout); socket.send = originalSend;
            const buffer = pane.term.buffer.active;
            const tail = Array.from({ length: Math.min(buffer.length, 12) }, (_, n) =>
              buffer.getLine(buffer.length - 1 - n)?.translateToString(true) || '').join('\n');
            return resolve({ bytes: processed, peak, messages, input, markerPresent: tail.includes(marker) });
          }
          pump();
        } else {
          if (message.type === 'input') input = true;
          originalSend(data);
        }
      };
      pump();
      deliverTo(pane, '中文输入');
    })));
    observer?.disconnect();
    return { durationMs: performance.now() - began, longTasksMs: longTasks, results };
  });
  for (const result of report.results) {
    expect(result.peak).toBeLessThanOrEqual(262144);
    expect(result.markerPresent).toBe(true);
    expect(result.input).toBe(true);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await testInfo.attach('flow-benchmark.json', { body: JSON.stringify(report, null, 2), contentType: 'application/json' });
  await page.screenshot({ path: `/tmp/webcc-v138-flow-${mobile ? 'mobile' : 'desktop'}.png` });
  console.log(JSON.stringify({ scenario: mobile ? 'mobile' : 'four-pane', ...report }));
});
