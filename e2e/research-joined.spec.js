/** The report's actions, the map and the microphone together: order, Escape and a narrow panel. */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import { installFakeSpeech, microphoneOpen, say } from './support/fakeSpeech.js';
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
  await map.showSteps();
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

const ONCE = {
  en: 'There is one deep research to a chat. To research another question, open a new chat.',
  he: 'בכל שיחה יש מחקר מעמיק אחד. לשאלה נוספת למחקר, פתחו שיחה חדשה.'
};

for (const lang of ['en', 'he']) {
  test(`after a full report the chip is unavailable and says why, ${lang}`, async ({ page, context }) => {
    const { server, assistant } = await finished(page, context);
    await assistant.setInterfaceLanguage(lang);
    const chip = assistant.host.locator('.research-chip');
    await expect(chip).toHaveAttribute('aria-disabled', 'true');
    await expect(chip).toHaveAccessibleDescription(ONCE[lang]);
    const reason = assistant.host.locator('.research-help');
    await expect(reason).toHaveCount(0);
    await chip.click({ force: true });
    await expect(reason).toHaveText(ONCE[lang]);
    await expect(chip).toHaveAttribute('aria-pressed', 'false');

    // What is typed goes to the chat, and starts no research
    const box = assistant.host.locator('footer textarea');
    await box.fill('And what about a town rabbi?');
    await box.press('Enter');
    // By class, as the list's name is in the interface's language
    await expect(assistant.host.locator('.message.user')).toHaveCount(2);
    expect(server.bodies('create')).toHaveLength(1);
  });
}

test('a new chat can research again', async ({ page, context }) => {
  const { assistant } = await finished(page, context);
  await assistant.startNewChat();
  await expect(assistant.researchChip).not.toHaveAttribute('aria-disabled', 'true');
  await assistant.researchChip.click();
  await expect(assistant.researchChip).toHaveAttribute('aria-pressed', 'true');
});

for (const status of ['partial', 'stopped', 'failed']) {
  test(`a research that ended ${status} may be tried again in its chat`, async ({ page, context }) => {
    const { server, assistant } = await setUp(page, context);
    await assistant.askResearch('May one earn a living from Torah study?');
    server.after.start = status;
    await assistant.researchButton('plan.start').click();
    await expect(assistant.researchButton('again')).toBeVisible();
    await expect(assistant.researchChip).not.toHaveAttribute('aria-disabled', 'true');
  });
}

test('when the server says the chat already has its research, the question is kept and the reason shown', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.errors.create = { status: 409, json: { error: 'already_researched' } };
  await assistant.askResearch('May a town rabbi be paid?');

  await expect(assistant.research).toContainText(ONCE.en);
  await expect(assistant.input).toHaveValue('May a town rabbi be paid?');
  await expect(assistant.userMessages).toContainText(['May a town rabbi be paid?']);
  await expect(assistant.researchChip).toHaveAttribute('aria-disabled', 'true');
  await expect(assistant.researchButton('again')).toHaveCount(0);
  await assistant.researchButton('limit.ordinary').click();
  await expect(assistant.userMessages).toHaveCount(1);
  await expect(assistant.input).toHaveValue('');
});

test('the sheet link on the card opens the sheet itself, wherever the widget is', async ({ page, context }) => {
  const sheet = 'https://www.sefaria.org/sheets/613';
  const { assistant } = await finished(page, context);
  await context.route('**/api/v2/research/runs/*/sheet', (route) => route.fulfill({ json: { url: sheet, skipped: 0 } }));
  await context.route('https://www.sefaria.org/sheets/**', (route) => route.fulfill({ body: 'the sheet' }));
  const opened = [];
  context.on('page', (tab) => opened.push(tab));
  const urls = () => opened.map((tab) => tab.url());
  await action(assistant.research, 'sheet').click();
  // The tab the button opened has its sheet before the link is tried
  await expect.poll(urls).toEqual([sheet]);
  await assistant.research.getByRole('link', { name: t('assistant.research.actions.sheet.link') }).click();
  await expect.poll(urls).toEqual([sheet, sheet]);
});

test('Back to chat over the map closes both, with focus where the report gives it', async ({ page, context }) => {
  const { assistant, map } = await finished(page, context);
  await assistant.readReport();
  await map.reportButton.click();
  await expect(map.title).toBeFocused();

  await assistant.reportBack.click();
  await expect(map.root).toHaveCount(0);
  await expect(assistant.report).toHaveCount(0);
  await expect(assistant.openReportButton).toBeFocused();
  await expect(assistant.footer).not.toHaveAttribute('inert');
});

test('Enter while an answer is still being wrapped up leaves the microphone listening', async ({ page, context }) => {
  // The answer's text is done but the turn isn't: the box is open and sending is not
  await page.addInitScript(() => {
    const real = window.fetch;
    window.fetch = (url, options) => (String(url).endsWith('/chat/stream')
      ? Promise.resolve(new Response(new ReadableStream({
        start: (stream) => stream.enqueue(new TextEncoder().encode('event: progress\ndata: {"type":"content_done"}\n\n'))
      }), { headers: { 'Content-Type': 'text/event-stream' } }))
      : real(url, options));
  });
  const { assistant } = await setUp(page, context);
  await assistant.input.fill('What is Shabbat?');
  await assistant.input.press('Enter');
  await expect(assistant.input).toHaveValue('');
  await assistant.micButton.click();
  await say(page, 'and why', { final: false });
  await expect(assistant.input).toHaveValue('and why');

  await assistant.input.press('Enter');
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(() => microphoneOpen(page)).toBe(true);
  await expect(assistant.input).toHaveValue('and why');
});

// A machine's fallback font can be much wider than the design system's own (CI's is, by about
// 15%). Each text is spaced out to a set width, so that every machine is asked for the same: its
// width in Roboto, or Heebo for Hebrew, plus 15%. The widths are in ems at font weights 500, 600
// and 700, measured in Chromium with the Google Fonts files of those two families
const OWN_WIDTH = {
  'Deep research': [6.43, 6.45, 6.47], 'Research map': [6.4, 6.42, 6.43], Map: [1.97, 1.98, 1.98], List: [1.63, 1.65, 1.65],
  'מחקר מעמיק': [5.43, 5.53, 5.62], 'מפת המחקר': [5.13, 5.2, 5.27], 'מפה': [1.88, 1.91, 1.94], 'רשימה': [2.85, 2.92, 2.98]
};

/** Space the letters of one text out to its set width; a font already wider is left as it is. */
const widen = (locator) => locator.evaluate((el, widths) => {
  const text = el.textContent.trim();
  const style = getComputedStyle(el);
  const own = widths[text]?.[['500', '600', '700'].indexOf(style.fontWeight)];
  if (!own) throw new Error(`No reference width for "${text}" at weight ${style.fontWeight}`);
  el.style.letterSpacing = '0px';
  const probe = document.createElement('span');
  probe.style.cssText = `position: absolute; white-space: nowrap; font: ${style.font}; letter-spacing: 0`;
  probe.textContent = text;
  el.getRootNode().append(probe);
  const short = own * parseFloat(style.fontSize) * 1.15 - probe.getBoundingClientRect().width;
  probe.remove();
  // Chromium spaces after every letter, the last one too
  el.style.letterSpacing = `${Math.max(0, short) / text.length}px`;
}, OWN_WIDTH);

for (const lang of ['en', 'he']) {
  for (const [width, panel, phone] of [[1280, 300, false], [320, 320, true]]) {
    test(`with a wider font the chip and the map's name stay on one line: ${lang}, ${panel}px panel`, async ({ page, context }) => {
      await page.setViewportSize({ width, height: 800 });
      const { server, assistant, map } = await setUp(page, context);
      await assistant.setInterfaceLanguage(lang);
      const chip = assistant.host.locator('.research-chip');
      const mic = assistant.host.locator('.dictation-btn');
      const send = assistant.host.locator('.send-btn');
      for (const on of [false, true]) {
        if (on) await chip.click();
        await widen(chip.locator('span'));
        const label = await chip.locator('span').evaluate((el) => ({
          // The chip's line height is "normal": one line is under two of its font's size
          lines: Math.round(el.getBoundingClientRect().height / (parseFloat(getComputedStyle(el).fontSize) * 1.4)),
          cut: el.scrollWidth > el.clientWidth
        }));
        expect(label).toEqual({ lines: 1, cut: false });
        await expect(chip).toHaveCSS('padding', '6.4px 12.8px');
        await expect(chip).toHaveCSS('border-top-width', '1px');
        const [own, micBox, sendBox, outer] = await Promise.all(
          [chip, mic, send, assistant.composerBox].map((part) => part.boundingBox())
        );
        expect(own.height).toBe(phone ? 44 : 36);
        for (const other of [micBox, sendBox]) {
          expect(own.x + own.width <= other.x || other.x + other.width <= own.x).toBe(true);
        }
        // With a pointer the microphone gives 4px to the gap beside Send; on touch both stay 44
        expect([micBox.width, sendBox.width]).toEqual(phone ? [44, 44] : [36, 40]);
        expect(own.x).toBeGreaterThanOrEqual(outer.x);
        expect(own.x + own.width).toBeLessThanOrEqual(outer.x + outer.width);
      }

      server.after.create = ['done', { plan, events, report, sourcesRead }];
      await assistant.host.locator('footer textarea').fill('May one earn a living from Torah study?');
      await send.click();
      await map.cardLine.click();
      // The switch's words take the name's room, so they are as wide as it
      for (const text of [map.title, map.switchButtons.first(), map.switchButtons.last()]) await widen(text);
      expect(await map.titleFit()).toEqual({ lines: 1, cut: false });
      expect(await map.overflow()).toBeLessThanOrEqual(0);
      await expect(map.root.locator('header button').last()).toBeInViewport({ ratio: 1 });
    });
  }
}

// The microphone and Send never touch: 4px in the narrowest footers, 8px where there is room
for (const lang of ['en', 'he']) {
  for (const [width, panel, gap] of [[1280, 300, 4], [320, 320, 4], [420, 420, 8]]) {
    test(`the microphone keeps clear of Send, idle and listening: ${lang}, ${panel}px panel`, async ({ page, context }) => {
      await page.setViewportSize({ width, height: 800 });
      const { assistant } = await setUp(page, context);
      await assistant.setInterfaceLanguage(lang);
      const mic = assistant.host.locator('.dictation-btn');
      const between = async () => {
        const [a, b] = await Promise.all([mic, assistant.host.locator('.send-btn')].map((part) => part.boundingBox()));
        return Math.round(Math.max(a.x - (b.x + b.width), b.x - (a.x + a.width)));
      };
      await expect(mic).toBeVisible();
      expect(await between()).toBeGreaterThanOrEqual(gap);
      await mic.click();
      await expect(mic).toHaveAttribute('aria-pressed', 'true');
      expect(await between()).toBeGreaterThanOrEqual(gap);
    });
  }
}
