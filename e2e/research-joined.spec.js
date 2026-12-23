/** The report's actions, the map and the microphone together: order, Escape and a narrow panel. */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import { installFakeSpeech, microphoneOpen } from './support/fakeSpeech.js';
import { AssistantPage, t } from './pages/assistantPage.js';
import { ResearchMapView } from './pages/researchMap.js';

const { plan, events, report, sourcesRead } = JSON.parse(readFileSync(new URL('./support/mapRun.json', import.meta.url), 'utf-8'));

async function setUp(page, context) {
  await installFakeSpeech(page);
  await mockChatServer(context);
  const server = await mockResearchServer(context);
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  return { server, assistant, map: new ResearchMapView(assistant) };
}

async function finished(page, context) {
  const made = await setUp(page, context);
  await made.assistant.askResearch('May one earn a living from Torah study?');
  made.server.after.start = ['done', { plan, events, report, sourcesRead }];
  await made.assistant.researchButton('plan.start').click();
  await expect(made.map.cardLine).toBeVisible();
  return made;
}

const action = (scope, name) => scope.getByRole('button', { name: t(`assistant.research.actions.${name}`), exact: true });
/** The top of each, in the order given. */
const tops = async (...parts) => Promise.all(parts.map(async (part) => (await part.boundingBox()).y));
const ascending = (values) => expect(values).toEqual([...values].sort((a, b) => a - b));

test('the card: answer, map line, read the report, the icons, the cue', async ({ page, context }) => {
  const { assistant, map } = await finished(page, context);
  const card = assistant.research;
  ascending(await tops(
    card.locator('.research-answer'), map.cardLine, assistant.openReportButton,
    action(card, 'copy'), card.getByText(t('assistant.research.followup.cue'))
  ));
});

for (const [lang, width] of [['en', 1280], ['he', 1280], ['he', 320]]) {
  test(`under the report's title: meta, then one row with the map at its end, ${lang} ${width}px`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 800 });
    const { assistant, map } = await finished(page, context);
    await assistant.readReport();
    await assistant.setInterfaceLanguage(lang);
    const copy = assistant.report.locator('.actions .row button').nth(1);
    ascending(await tops(assistant.report.locator('header h3'), assistant.report.locator('header p'), copy, assistant.report.locator('[data-part="short"]')));
    const row = await assistant.report.locator('.actions .row').boundingBox();
    const button = await map.reportButton.boundingBox();
    expect(button.y).toBeGreaterThanOrEqual(row.y);
    expect(button.y + button.height).toBeLessThanOrEqual(row.y + row.height + 1);
    // At the end of the row, which follows the report's language (Hebrew here)
    const rtl = report.lang === 'he';
    expect(Math.abs(rtl ? button.x - row.x : row.x + row.width - (button.x + button.width))).toBeLessThanOrEqual(1);
  });
}

test('Escape closes a menu on the card only after the microphone', async ({ page, context }) => {
  const { assistant } = await finished(page, context);
  await assistant.micButton.click();
  await expect.poll(() => microphoneOpen(page)).toBe(true);
  await action(assistant.research, 'copy').click();
  const menu = assistant.host.getByRole('menu', { name: t('assistant.research.actions.copy') });
  await expect(menu).toBeVisible();

  await page.keyboard.press('Escape');
  await expect.poll(() => microphoneOpen(page)).toBe(false);
  await expect(menu).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
});

test('Escape from the report: menu, the map\'s details, the map, then the report', async ({ page, context }) => {
  const { assistant, map } = await finished(page, context);
  await assistant.readReport();
  await action(assistant.report, 'download').click();
  await page.keyboard.press('Escape');
  await expect(assistant.host.getByRole('menu')).toHaveCount(0);
  await expect(assistant.report).toBeVisible();

  await map.reportButton.click();
  await map.card('p2').click();
  // From outside the map, too, the details close before the map does
  await assistant.reportBack.focus();
  await page.keyboard.press('Escape');
  await expect(map.sheet).toHaveCount(0);
  await expect(map.root).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(map.root).toHaveCount(0);
  await expect(assistant.report).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(assistant.report).toHaveCount(0);
});

for (const [lang, width, panel] of [['en', 1280, '300px'], ['he', 1280, '300px'], ['en', 320, '320px'], ['he', 320, '320px']]) {
  test(`the chip keeps its outline and padding beside the microphone, ${panel} panel: ${lang}`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 800 });
    const { assistant } = await setUp(page, context);
    await assistant.setInterfaceLanguage(lang);
    const chip = assistant.host.locator('.research-chip');
    await expect(assistant.host.locator('.lc-chatbot-panel')).toHaveCSS('width', panel);
    for (const on of [false, true]) {
      if (on) await chip.click();
      await expect(chip).toHaveCSS('border-top-width', '1px');
      await expect(chip).toHaveCSS('padding-inline-start', '12.8px');
      const [box, mic, outer] = await Promise.all([
        chip.boundingBox(), assistant.host.locator('.dictation-btn').boundingBox(), assistant.composerBox.boundingBox()
      ]);
      // One line, clear of the microphone, inside the box
      expect((await chip.locator('span').boundingBox()).height).toBeLessThanOrEqual(24);
      expect(box.x + box.width <= mic.x || mic.x + mic.width <= box.x).toBe(true);
      expect(box.x).toBeGreaterThanOrEqual(outer.x);
      expect(box.x + box.width).toBeLessThanOrEqual(outer.x + outer.width);
    }
  });
}
