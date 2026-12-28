/**
 * What can be done with a report: a source sheet, copy, download, asking about it, and the
 * research chip's states. The research API is mocked with the server's contract examples.
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import { AssistantPage, t } from './pages/assistantPage.js';

const QUESTION = 'How do the sources describe the evening Shema?';
const SHEET = 'https://www.sefaria.org/sheets/613';
const a = (key) => t(`assistant.research.actions.${key}`);

async function setUp(page, context, options) {
  await mockChatServer(context);
  const server = await mockResearchServer(context, options);
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  return { server, assistant };
}

/** A finished research: its card in the chat. */
async function done(page, context) {
  const { server, assistant } = await setUp(page, context);
  await assistant.askResearch(QUESTION);
  await assistant.researchButton('plan.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
  server.now('done');
  await expect(assistant.openReportButton).toBeVisible();
  return { server, assistant };
}

const PLACES = {
  card: async (assistant) => assistant.research,
  report: async (assistant) => {
    await assistant.readReport();
    return assistant.report;
  }
};

const button = (scope, name) => scope.getByRole('button', { name: a(name), exact: true });
const item = (assistant, name) => assistant.host.getByRole('menuitem', { name: a(name), exact: true });

async function choose(scope, assistant, menu, name) {
  await button(scope, menu).click();
  await item(assistant, name).click();
}

const clipboard = (page) => page.evaluate(async () => {
  const [entry] = await navigator.clipboard.read();
  const read = async (type) => (await entry.getType(type)).text();
  return { html: await read('text/html'), text: await read('text/plain') };
});

/**
 * The sheet endpoint; `hold` keeps the answer until `release`. The first `pending` requests are
 * told another one is still making it.
 */
async function sheetRoute(context, { status = 200, hold = false, pending = 0, skipped = 0 } = {}) {
  const sheet = { sent: [] };
  const released = new Promise((resolve) => { sheet.release = resolve; });
  await context.route('**/api/v2/research/runs/*/sheet', async (route) => {
    sheet.sent.push(route.request().postDataJSON());
    if (hold) await released;
    if (sheet.sent.length <= pending) return route.fulfill({ status: 409, json: { error: 'sheet_pending' } });
    return route.fulfill({ status, json: status === 200 ? { url: SHEET, skipped } : { error: 'sheet_failed' } });
  });
  await context.route('https://www.sefaria.org/sheets/**', (route) => route.fulfill({ body: 'the sheet' }));
  return sheet;
}

for (const [place, show] of Object.entries(PLACES)) {
  test(`the ${place} copies the report as rich and plain text, and its sources alone`, async ({ page, context }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    const { assistant } = await done(page, context);
    const scope = await show(assistant);

    await choose(scope, assistant, 'copy', 'copy.report');
    await expect(scope.getByRole('status')).toContainText(a('copied.report'));
    const copied = await clipboard(page);
    expect(copied.text).toContain('מאימתי קורין את שמע בערבין');
    expect(copied.text).toContain(t('assistant.research.report.method'));
    expect(copied.html).toContain('href="https://www.sefaria.org/Mishnah_Berakhot.1.1"');
    await expect(button(scope, 'copy')).toBeFocused();

    await choose(scope, assistant, 'copy', 'copy.sources');
    await expect(scope.getByRole('status')).toContainText(a('copied.sources'));
    expect((await clipboard(page)).text).toBe('Mishnah Berakhot 1:1, Torat Emet 357\nhttps://www.sefaria.org/Mishnah_Berakhot.1.1');
  });

  test(`the ${place} downloads Markdown and prints for PDF`, async ({ page, context }) => {
    await context.addInitScript(() => {
      window.print = () => { window.top.printed = document.documentElement.outerHTML; };
    });
    const { assistant } = await done(page, context);
    const scope = await show(assistant);

    const downloading = page.waitForEvent('download');
    await choose(scope, assistant, 'download', 'download.md');
    const download = await downloading;
    expect(download.suggestedFilename()).toBe('The time for the evening Shema.md');
    expect(readFileSync(await download.path(), 'utf-8')).toContain('[Mishnah Berakhot 1:1](https://www.sefaria.org/Mishnah_Berakhot.1.1)');

    await choose(scope, assistant, 'download', 'download.pdf');
    await expect.poll(() => page.evaluate(() => window.printed ?? '')).toContain('מאימתי קורין את שמע בערבין');
    await expect(scope.getByRole('status')).toContainText(a('printing'));
  });

  test(`the ${place} makes one source sheet and opens it`, async ({ page, context }) => {
    const { assistant } = await done(page, context);
    const sheet = await sheetRoute(context, { hold: true });
    const scope = await show(assistant);

    const opening = context.waitForEvent('page');
    await button(scope, 'sheet').click();
    const tab = await opening;
    await expect(button(scope, 'sheet')).toHaveAttribute('aria-disabled', 'true');
    await expect(scope.getByRole('status')).toContainText(a('sheet.working'));
    await button(scope, 'sheet').click({ force: true });
    sheet.release();
    await tab.waitForURL(SHEET);
    await expect(scope.getByRole('status')).toContainText(a('sheet.done'));
    await expect(scope.getByRole('status').getByRole('link', { name: a('sheet.link') })).toHaveAttribute('href', SHEET);

    await expect(scope.getByRole('status')).toContainText(a('sheet.public'));
    const again = context.waitForEvent('page');
    await button(scope, 'sheet.open').click();
    await (await again).waitForURL(SHEET);
    expect(sheet.sent).toEqual([{ userId: 'test-user-token' }]);
  });
}

test('a sheet that could not be made closes its tab, says so and can be tried again', async ({ page, context }) => {
  const { assistant } = await done(page, context);
  const sheet = await sheetRoute(context, { status: 502 });

  const opening = context.waitForEvent('page');
  await button(assistant.research, 'sheet').click();
  const tab = await opening;
  await expect.poll(() => tab.isClosed()).toBe(true);
  await expect(assistant.research.getByRole('status')).toContainText(a('sheet.failed'));
  await assistant.research.getByRole('button', { name: a('retry') }).click();
  await expect.poll(() => sheet.sent.length).toBe(2);
});

test('a report that has a sheet opens it at once, and says who can read it and what it lacks', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  const sheet = await sheetRoute(context);
  await assistant.askResearch(QUESTION);
  await assistant.researchButton('plan.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
  server.now('done');
  const { report } = server.run;
  server.now('done', { report: { ...report, sheet: { id: 613, url: SHEET, skipped: 2 } } });

  const opening = context.waitForEvent('page');
  await button(assistant.research, 'sheet.open').click();
  await (await opening).waitForURL(SHEET);
  const status = assistant.research.getByRole('status');
  await expect(status).toContainText(a('sheet.public'));
  await expect(status).toContainText('2 sources could not be added.');
  expect(sheet.sent).toEqual([]);
});

test('while another click is still making the sheet, it is asked for again', async ({ page, context }) => {
  const { assistant } = await done(page, context);
  const sheet = await sheetRoute(context, { pending: 1, skipped: 1 });

  const opening = context.waitForEvent('page');
  await button(assistant.research, 'sheet').click();
  const tab = await opening;
  const status = assistant.research.getByRole('status');
  await expect(status).toContainText(a('sheet.working'));
  await tab.waitForURL(SHEET);
  await expect(status).toContainText('1 source could not be added.');
  expect(sheet.sent).toHaveLength(2);
});

test('a sheet still not made after a minute is said to have failed', async ({ page, context }) => {
  const { assistant } = await done(page, context);
  const sheet = await sheetRoute(context, { pending: 1000 });
  await page.clock.install();

  const opening = context.waitForEvent('page');
  await button(assistant.research, 'sheet').click();
  const tab = await opening;
  await expect.poll(() => sheet.sent.length).toBe(1);
  const status = assistant.research.getByRole('status');
  await expect.poll(async () => {
    await page.clock.runFor(4000);
    return status.textContent();
  }, { timeout: 25_000, intervals: [50] }).toContain(a('sheet.failed'));
  expect(sheet.sent.length).toBeGreaterThan(5);
  expect(sheet.sent.length).toBeLessThan(25);
  await expect.poll(() => tab.isClosed()).toBe(true);
});

test('a clipboard that refuses is said', async ({ page, context }) => {
  await context.addInitScript(() => {
    navigator.clipboard.write = () => Promise.reject(new Error('no'));
    navigator.clipboard.writeText = () => Promise.reject(new Error('no'));
    document.execCommand = () => false;
  });
  const { assistant } = await done(page, context);
  await choose(assistant.research, assistant, 'copy', 'copy.report');
  await expect(assistant.research.getByRole('status')).toContainText(a('copy.failed'));
});

test('without the clipboard API the copy is made the old way, in both forms', async ({ page, context }) => {
  await context.addInitScript(() => {
    navigator.clipboard.write = () => Promise.reject(new Error('no'));
    navigator.clipboard.writeText = () => Promise.reject(new Error('no'));
    // Heard after the field's own listener, while the data can still be read
    document.addEventListener('copy', (e) => { window.copied = [...e.clipboardData.types].sort(); });
  });
  const { assistant } = await done(page, context);
  await choose(assistant.research, assistant, 'copy', 'copy.report');
  await expect(assistant.research.getByRole('status')).toContainText(a('copied.report'));
  await expect.poll(() => page.evaluate(() => window.copied)).toEqual(['text/html', 'text/plain']);
});

test('the menus work by keyboard, close outside, and stay inside the panel', async ({ page, context }) => {
  const { assistant } = await done(page, context);
  const trigger = button(assistant.research, 'download');
  await trigger.focus();
  await page.keyboard.press('Enter');
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  await expect(item(assistant, 'download.pdf')).toBeFocused();
  await page.keyboard.press('ArrowDown');
  await expect(item(assistant, 'download.md')).toBeFocused();
  await page.keyboard.press('ArrowDown');
  await expect(item(assistant, 'download.pdf')).toBeFocused();

  const menu = assistant.host.getByRole('menu');
  const [box, panel] = [await menu.boundingBox(), await assistant.panel.boundingBox()];
  expect(box.x).toBeGreaterThanOrEqual(panel.x + 8);
  expect(box.y).toBeGreaterThanOrEqual(panel.y + 8);
  expect(box.x + box.width).toBeLessThanOrEqual(panel.x + panel.width - 8);
  expect(box.y + box.height).toBeLessThanOrEqual(panel.y + panel.height - 8);
  // On top, not cut off by the card
  expect(await item(assistant, 'download.md').evaluate((el) => {
    const r = el.getBoundingClientRect();
    return el.getRootNode().elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('[role="menuitem"]') === el;
  })).toBe(true);

  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused();

  await trigger.click();
  await assistant.input.click();
  await expect(menu).toHaveCount(0);
});

test('Escape in the menu of the report leaves the report open', async ({ page, context }) => {
  const { assistant } = await done(page, context);
  await assistant.readReport();
  await button(assistant.report, 'copy').click();
  await page.keyboard.press('Escape');
  await expect(assistant.host.getByRole('menu')).toHaveCount(0);
  await expect(assistant.report).toBeVisible();
});

test('from the end of the report the person goes on to ask about it in the chat', async ({ page, context }) => {
  const { server, assistant } = await done(page, context);
  await expect(assistant.research).toContainText(t('assistant.research.followup.cue'));
  await assistant.readReport();
  await assistant.report.getByRole('button', { name: t('assistant.research.followup.ask') }).click();

  await expect(assistant.report).toHaveCount(0);
  await expect(assistant.input).toBeFocused();
  await expect(assistant.input).toHaveAttribute('placeholder', t('assistant.research.followup.placeholder'));
  await assistant.ask('Why until midnight?');
  expect(server.paths().filter((path) => path === 'create')).toHaveLength(1);
  await expect(assistant.input).toHaveAttribute('placeholder', t('assistant.input.placeholder'));
});

const look = (locator) => locator.evaluate((el) => {
  const style = getComputedStyle(el);
  const light = (color) => {
    const [r, g, b] = color.match(/[\d.]+/g).map(Number)
      .map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  return {
    line: style.borderTopStyle,
    contrast: 1.05 / (light(style.borderTopColor) + 0.05),
    padding: [parseFloat(style.paddingTop), parseFloat(style.paddingLeft)],
    icons: el.querySelectorAll('svg').length
  };
});

test('the chip is outlined when off and filled with a check and an x when on', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  const off = await look(assistant.researchChip);
  expect(off.line).toBe('solid');
  expect(off.contrast).toBeGreaterThanOrEqual(3);
  expect(off.padding[0]).toBeGreaterThanOrEqual(6.4);
  expect(off.padding[1]).toBeGreaterThanOrEqual(12.8);
  expect(off.icons).toBe(1);

  await assistant.researchChip.click();
  await expect(assistant.researchChip.locator('svg')).toHaveCount(2);
  await expect(assistant.researchChip.locator('[data-icon="check"]')).toHaveCount(1);
  await expect(assistant.researchChip.locator('[data-icon="x"]')).toHaveCount(1);
  // Retried: the fill fades in
  await expect(assistant.researchChip).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
});

test('an unavailable chip is dashed and gives its reason when pressed', async ({ page, context }) => {
  const { assistant } = await setUp(page, context, { capability: { available: false } });
  const chip = await look(assistant.researchChip);
  expect(chip.line).toBe('dashed');
  expect(chip.contrast).toBeGreaterThanOrEqual(3);
  const reason = assistant.researchText('unavailable');
  await expect(assistant.researchChip).toHaveAccessibleDescription(t('assistant.research.unavailable'));
  await expect(reason).toHaveClass(/sr-only/);
  await assistant.researchChip.click({ force: true });
  await expect(reason).not.toHaveClass(/sr-only/);
});
