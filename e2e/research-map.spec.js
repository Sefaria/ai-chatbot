/** The research map: from the question, through the plan and each search, to what the report cites. */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { contract, mockResearchServer } from './support/mockResearchServer.js';
import { AssistantPage } from './pages/assistantPage.js';
import { ResearchMapView } from './pages/researchMap.js';
import { installFakeSpeech, microphoneOpen, say } from './support/fakeSpeech.js';

const mapRun = JSON.parse(readFileSync(new URL('./support/mapRun.json', import.meta.url), 'utf-8'));
const { plan, events, report, sourcesRead } = mapRun;
const RECORDED = { plan, events, report, sourcesRead };

/** A finished research in the conversation. */
async function finished(page, context, changes = RECORDED) {
  await mockChatServer(context);
  const server = await mockResearchServer(context);
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  await assistant.askResearch('May one earn a living from Torah study?');
  server.after.start = ['done', changes];
  await assistant.researchButton('plan.start').click();
  const map = new ResearchMapView(assistant);
  await expect(map.cardLine).toBeVisible();
  return { server, assistant, map };
}

async function opened(page, context, changes) {
  const made = await finished(page, context, changes);
  await made.map.cardLine.click();
  await expect(made.map.title).toBeFocused();
  await made.map.showSteps();
  return made;
}

test('the map opens from the card, shows the whole path, and gives focus back on close', async ({ page, context }) => {
  const { map } = await finished(page, context);
  await expect(map.cardLine).toHaveText(/Research completed · 3 searches · 2 sources · 3 min/);
  await map.cardLine.click();
  await expect(map.title).toBeFocused();
  await map.showSteps();

  await expect(map.totals).toHaveText([/3\s*searches/, /14\s*found/, /4\s*opened/, /2\s*cited/]);
  await expect(map.card('l1')).toHaveAttribute('aria-expanded', 'true');
  await expect(map.card('s1')).toContainText('evening Shema time');
  await expect(map.card('s1')).toContainText('PageIndex: 10 results');
  await expect(map.card('s1')).toContainText('Search by meaning: 1 result');
  await expect(map.card('s4')).toContainText('Search by meaning: took too long');
  await expect(map.card('s4')).toContainText('nothing opened');
  await expect(map.card('s10')).toContainText('Only in Ruth');
  await expect(map.card('p2')).toContainText('cited');
  await expect(map.card('p7')).toContainText('not cited');
  await expect(map.card('l3')).toContainText('No search was made for this line.');
  await expect(map.card('r')).toContainText('Cites 2 of the 4 places opened');

  await map.card('l1').press('Enter');
  await expect(map.card('s1')).toHaveCount(0);
  await map.card('l1').press('Enter');
  await expect(map.card('s1')).toBeVisible();

  await map.closeButton.click();
  await expect(map.root).toHaveCount(0);
  await expect(map.cardLine).toBeFocused();
});

test('the list holds the same steps as an ordered list', async ({ page, context }) => {
  const { map } = await opened(page, context);
  await map.button('view.list').click();
  await expect(map.button('view.list')).toHaveAttribute('aria-pressed', 'true');
  await expect(map.cards).toHaveCount(0);
  expect(await map.list.evaluate((list) => list.tagName)).toBe('OL');
  for (const text of ['evening Shema time', 'Links of Berakhot 2a', 'Opened directly', 'Exodus 2:2', 'not cited', 'No search was made']) {
    await expect(map.list).toContainText(text);
  }
  await map.button('view.steps').click();
  await expect(map.card('q')).toBeVisible();
});

test('a card tapped shows its details; Escape closes them, then the map, back on the report', async ({ page, context }) => {
  const { assistant, map } = await finished(page, context);
  await assistant.readReport();
  await map.reportButton.click();
  await map.showSteps();

  await map.card('p2').click();
  await expect(map.sheet.getByRole('heading', { level: 4 })).toBeFocused();
  await expect(map.sheet).toContainText('Found through: evening Shema time (PageIndex)');
  await expect(map.sheet.getByRole('link', { name: 'Open in Sefaria' }))
    .toHaveAttribute('href', 'https://www.sefaria.org/Mishnah_Berakhot.1.1');

  await page.keyboard.press('Escape');
  await expect(map.sheet).toHaveCount(0);
  await expect(map.card('p2')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(map.root).toHaveCount(0);
  await expect(assistant.report).toBeVisible();
  await expect(map.reportButton).toBeFocused();
});

test('full screen draws the path in columns, and Escape leaves it in order', async ({ page, context }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const { map } = await opened(page, context);
  await expect(map.wires).toHaveCount(0);
  await map.button('full').click();
  await expect(map.root).toHaveClass(/full/);
  expect((await map.root.boundingBox()).width).toBe(1280);
  await expect(map.wires.first()).toBeAttached();
  const columns = async () => Promise.all(['q', 'l1', 's1', 'p2', 'r'].map(async (id) => (await map.card(id).boundingBox()).x));
  const left = await columns();
  expect(left).toEqual([...left].sort((a, b) => a - b));

  await map.card('p2').click();
  await expect(map.card('p7')).toHaveClass(/faint/);
  await expect(map.card('s1')).not.toHaveClass(/faint/);
  await expect(map.root.locator('.wires path.chosen')).toHaveCount(4);

  await page.keyboard.press('Escape');
  await expect(map.sheet).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(map.root).not.toHaveClass(/full/);
  await expect(map.wires).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(map.root).toHaveCount(0);
  await expect(map.cardLine).toBeFocused();
});

test('in Hebrew at 320px nothing scrolls sideways, and Hebrew runs right to left', async ({ page, context }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const { assistant, map } = await finished(page, context);
  await assistant.setInterfaceLanguage('he');
  await map.cardLine.click();
  await map.showSteps();
  await expect(map.root).toHaveAttribute('dir', 'rtl');
  await expect(map.card('p2')).toContainText('משנה ברכות א׳:א׳');
  await expect(map.root).toContainText('מפת המחקר');
  await expect(map.root.locator('header').getByRole('button')).toHaveCount(2);
  await expect(map.switchButtons).toHaveText(['מפה', 'שלבים', 'רשימה']);
  expect(await map.overflow()).toBeLessThanOrEqual(0);
  await map.card('p2').click();
  await expect(map.sheet).toBeVisible();
  expect(await map.overflow()).toBeLessThanOrEqual(0);
});

test('a run from before its steps were recorded is shown in time order, without counts', async ({ page, context }) => {
  const old = contract('done');
  const { map } = await opened(page, context, { events: old.events, report: old.report });
  await expect(map.cardLine).toHaveText(/Research completed · 1 source · 3 min/);
  await expect(map.root).toContainText('Less was recorded when this research ran.');
  await expect(map.totals).toHaveCount(0);
  await expect(map.card('o2')).toContainText('Opened');
  await expect(map.card('p2')).toContainText('cited');
  await expect(map.card('r')).not.toContainText('Cites');
  await expect(map.root).not.toContainText('nothing opened');
});

test('a long run starts folded and shows the rest on request', async ({ page, context }) => {
  const many = Array.from({ length: 36 }, (_, i) => ({
    seq: i + 1, type: 'search',
    args: { planLine: (i % 3) + 1, query: `search ${i + 1} <img src=x>`, searches: [{ name: 'words', hits: 0 }], results: [], doneSeq: i + 1 }
  }));
  const { map } = await opened(page, context, { ...RECORDED, events: many });
  await expect(map.card('l1')).toHaveAttribute('aria-expanded', 'true');
  await expect(map.card('l2')).toHaveAttribute('aria-expanded', 'false');
  await expect(map.cards).toHaveCount(2 + 3 + 8);
  await map.more('4 more steps').click();
  await expect(map.cards).toHaveCount(2 + 3 + 12);
  // Text from the server is text
  await expect(map.card('s1')).toContainText('search 1 <img src=x>');
  await expect(map.root.locator('img')).toHaveCount(0);
});

const LONG = 'Rashba Rivash Ran receiving wages Torah permitted salary community and the livelihood of its teachers';
const LONG_RUN = {
  ...RECORDED,
  events: events.map((event) => (event.seq === 1 ? { ...event, args: { ...event.args, query: LONG } } : event))
};

for (const lang of ['he', 'en']) {
  for (const [where, width] of [['the panel', 1280], ['full screen', 1280], ['320px', 320]]) {
    test(`the title of the details starts at the start and clears the close button: ${lang}, ${where}`, async ({ page, context }) => {
      await page.setViewportSize({ width, height: 800 });
      const { assistant, map } = await finished(page, context, LONG_RUN);
      await assistant.setInterfaceLanguage(lang);
      await map.cardLine.click();
      await map.showSteps();
      if (where === 'full screen') await map.root.locator('header button.icon').first().click();
      for (const id of ['p2', 's1']) {
        await map.card(id).click();
        await expect(map.sheetTitle).toBeFocused();
        expect(await map.sheetHeading(lang === 'he'), id).toEqual({ fromStart: 0, textMeets: false, boxMeets: false, buttonAtEnd: true });
        await page.keyboard.press('Escape');
      }
    });
  }

  for (const width of [1280, 320]) {
    test(`the map's name fits on one line in the header: ${lang}, ${width}px wide`, async ({ page, context }) => {
      await page.setViewportSize({ width, height: 800 });
      const { assistant, map } = await finished(page, context);
      await assistant.setInterfaceLanguage(lang);
      await map.cardLine.click();
      expect(await map.titleFit()).toEqual({ lines: 1, cut: false });
      expect(await map.overflow()).toBeLessThanOrEqual(0);
    });
  }
}

test('the card names the research in a quiet underlined line, under one main button', async ({ page, context }) => {
  const { map } = await finished(page, context);
  await expect(map.cardLine).toHaveCSS('border-top-width', '0px');
  await expect(map.cardLine).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await expect(map.cardLine).toHaveCSS('text-decoration-line', 'underline');
  expect((await map.cardLine.boundingBox()).height).toBeGreaterThanOrEqual(44);
});

test('with forced colours the pressed switch, the chosen card and its path still show', async ({ page, context }) => {
  await page.emulateMedia({ forcedColors: 'active' });
  await page.setViewportSize({ width: 1280, height: 800 });
  const { map } = await opened(page, context);
  const highlight = await map.systemColor('Highlight');
  await expect(map.button('view.steps')).toHaveCSS('background-color', highlight);
  await expect(map.button('view.list')).not.toHaveCSS('background-color', highlight);

  await map.button('full').click();
  await map.card('p2').click();
  await expect(map.card('p2')).toHaveCSS('outline-style', 'solid');
  await expect(map.card('p7')).not.toHaveCSS('outline-style', 'solid');
  await expect(map.root.locator('.wires path.chosen').first()).toHaveCSS('stroke', highlight);
  await expect(map.root.locator('.wires path.faint').first()).toHaveCSS('stroke', await map.systemColor('CanvasText'));
});

test('the map covers the text box, so opening it closes the microphone', async ({ page, context }) => {
  await installFakeSpeech(page);
  const { assistant, map } = await finished(page, context);
  await assistant.micButton.click();
  await say(page, 'and the morning');
  await expect.poll(() => microphoneOpen(page)).toBe(true);

  await map.cardLine.click();
  await expect(map.title).toBeFocused();
  await expect.poll(() => microphoneOpen(page)).toBe(false);

  await map.closeButton.click();
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'false');
  await expect(assistant.input).toHaveValue('and the morning');
});
