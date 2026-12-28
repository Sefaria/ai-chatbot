/**
 * The report and the card fill their lines: no line of a paragraph or a heading ends where the
 * next word would still fit, and the text has the same margin on both sides. A reader's report
 * from an iPhone, where Hebrew lines stopped short and left the left side empty.
 */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer, contract } from './support/mockResearchServer.js';
import { AssistantPage, t } from './pages/assistantPage.js';

const he = JSON.parse(readFileSync(new URL('../src/i18n/locales/he.json', import.meta.url), 'utf-8'));
const SHOTS = process.env.SHOTS;

const TEXT = {
  he: {
    title: 'למה לא גזרו על מילה בשבת כמו על שופר ולולב',
    lines: [
      'מילה בזמנה דוחה את השבת, ואילו תקיעת שופר ונטילת לולב אינן דוחות אותה משום גזרה שמא יעביר ארבע אמות ברשות הרבים. בשאלה אם המילה עצמה כרוכה בחילול שבת נחלקו הראשונים. בשאלה למעשה יש לפנות לרב.',
      'מכשירי המילה שאפשר היה להכין מבעוד יום, כמו הבאת הסכין, אינם דוחים את השבת.',
      'פניני הלכה כותב שאין לאחר את הברית מטעמים אחרים, למשל כדי לאפשר לקרובי משפחה להגיע. הדברים נאמרו על איחור הברית, ולא על מניעת חילול שבת.',
      'חכמים אסרו תקיעת שופר בשבת, וכן נטילת לולב, מחשש שמא ילך אצל בקי ללמוד ויעביר את הכלי ברשות הרבים.'
    ],
    quote: 'מילה דוחה י״ט ושבת בזמנה אבל שלא בזמנה אינה דוחה ואפי׳ בזמנה אינו דוחה אלא המילה עצמה ופריעה ומציצה'
  },
  en: {
    title: 'Why no decree was made on circumcision on Shabbat as on the shofar and the lulav',
    lines: [
      'Circumcision at its time overrides Shabbat, while the sounding of the shofar and the taking of the lulav do not, because of a decree that one might carry them four cubits in the public domain. The early authorities disagree on the reason. For practice, ask a rabbi.',
      'What is needed for the circumcision and could have been prepared the day before, such as bringing the knife, does not override Shabbat.',
      'Peninei Halakhah writes that the circumcision is not to be delayed for other reasons, for instance so that relatives can arrive in time for it.',
      'The sages forbade the sounding of the shofar on Shabbat, and the taking of the lulav, for fear that one would go to an expert to learn and carry it there.'
    ],
    quote: 'Circumcision overrides a festival and Shabbat at its time, but not at another time, and even at its time only the circumcision itself overrides them.'
  }
};

function reportOf(lang) {
  const { report } = contract('done');
  const { title, lines, quote } = TEXT[lang];
  const refs = report.sources.map((source) => source.ref);
  const text = (line) => ({ kind: 'text', text: line, refs });
  return {
    ...report, lang, title,
    short_answer: [text(lines[0])],
    findings: [{ heading: title, items: [{ kind: 'quote', ref: refs[0], text: quote, translation: lines[1], translated_by: 'assistant' }, ...lines.slice(1).map(text)] }],
    disagreements: [{ topic: title, positions: [{ holder: title, text: lines[2], refs }] }],
    not_found: [lines[3]]
  };
}

/** Every line of `root` that stopped early, and every block whose two margins differ. */
const measure = (root) => root.evaluate((el) => {
  const shortLines = [];
  const lopsided = [];
  const outer = el.getBoundingClientRect();
  const outerStyle = getComputedStyle(el);
  const inner = {
    left: outer.left + parseFloat(outerStyle.paddingLeft) + parseFloat(outerStyle.borderLeftWidth),
    right: outer.right - parseFloat(outerStyle.paddingRight) - parseFloat(outerStyle.borderRightWidth)
  };
  for (const block of el.querySelectorAll('p, h3, h5')) {
    const box = block.getBoundingClientRect();
    const style = getComputedStyle(block);
    if (box.width < 2 || style.display !== 'block') continue;
    const [before, after] = [box.left - inner.left, inner.right - box.right];
    if (Math.abs(before - after) > 1) lopsided.push([block.textContent.trim().slice(0, 30), before, after]);

    // Words, as what a line may break between: each with what is glued to it
    const words = [];
    let open = false;
    const add = (rects) => {
      if (!open) words.push([]);
      words.at(-1).push(...rects);
      open = true;
    };
    const walk = (node) => {
      for (const child of node.childNodes) {
        if (child.nodeType === 3) {
          let at = 0;
          for (const part of child.data.split(/([ \n\t]+)/)) {
            if (/^[ \n\t]+$/.test(part)) open = false;
            else if (part) {
              const range = document.createRange();
              range.setStart(child, at);
              range.setEnd(child, at + part.length);
              add([...range.getClientRects()]);
            }
            at += part.length;
          }
        } else if (child.nodeType === 1) {
          if (child.matches('a.cite')) add([...child.getClientRects()]);
          else walk(child);
        }
      }
    };
    walk(block);

    const lines = [];
    for (const word of words) {
      for (const rect of word) {
        const middle = rect.top + rect.height / 2;
        let line = lines.find((found) => middle > found.top && middle < found.bottom);
        if (!line) lines.push(line = { top: rect.top, bottom: rect.bottom, words: new Map() });
        const [left, right] = line.words.get(word) ?? [Infinity, -Infinity];
        line.words.set(word, [Math.min(left, rect.left), Math.max(right, rect.right)]);
      }
    }
    lines.sort((a, b) => a.top - b.top);
    const width = box.width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const space = ctx.measureText(' ').width;
    for (let i = 0; i < lines.length - 1; i += 1) {
      const spans = [...lines[i].words.values()];
      const used = Math.max(...spans.map(([, right]) => right)) - Math.min(...spans.map(([left]) => left));
      const [left, right] = lines[i + 1].words.values().next().value;
      // A few px for what a box holds besides its glyphs
      if (used + space + (right - left) + 6 <= width) shortLines.push([block.textContent.trim().slice(0, 30), i, Math.round(width - used), Math.round(right - left)]);
    }
  }
  return { shortLines, lopsided };
});

const SIZES = [
  { width: 300, viewport: 1280 },
  { width: 390, viewport: 390 },
  { width: 640, viewport: 1280 }
];

for (const lang of ['he', 'en']) {
  for (const { width, viewport } of SIZES) {
    test(`the lines of the card and the report are filled, with equal margins: ${lang} ${width}px`, async ({ page, context }) => {
      await page.setViewportSize({ width: viewport, height: 1100 });
      await page.addInitScript((w) => localStorage.setItem('lc_chatbot:size', JSON.stringify({ width: w, height: 900 })), width);
      await mockChatServer(context);
      const server = await mockResearchServer(context);
      server.after.start = ['done', { report: reportOf(lang) }];
      const assistant = new AssistantPage(page);
      await assistant.logIn();
      await assistant.open();
      // One font, so that the measure does not depend on the machine's
      await assistant.host.evaluate((el) => {
        const style = document.createElement('style');
        style.textContent = '* { font-family: "DejaVu Sans", sans-serif !important; }';
        el.shadowRoot.append(style);
      });
      await assistant.askResearch('A large question?');
      await assistant.researchButton('plan.start').click();
      await expect(assistant.openReportButton).toBeVisible();
      await assistant.setInterfaceLanguage(lang);
      const word = (key) => (lang === 'he' ? he[key] : t(key));

      expect(await measure(assistant.host.locator('.research-card'))).toEqual({ shortLines: [], lopsided: [] });
      await assistant.research.getByRole('button', { name: word('assistant.research.report.open') }).click();
      const article = assistant.report;
      await article.getByRole('button', { name: word('assistant.research.report.notfound') }).click();
      expect(await measure(article)).toEqual({ shortLines: [], lopsided: [] });

      // The page itself: the same margin on both sides, and no sideways scroll
      const sides = await article.evaluate((el) => {
        const [own, held] = [el.getBoundingClientRect(), el.parentElement.getBoundingClientRect()];
        return [own.left - held.left, held.right - own.right, el.parentElement.scrollWidth - el.parentElement.clientWidth];
      });
      expect(Math.abs(sides[0] - sides[1])).toBeLessThanOrEqual(1);
      expect(sides[2]).toBeLessThanOrEqual(0);
      if (SHOTS) {
        await article.evaluate((el) => { el.parentElement.scrollTop = 0; });
        await page.mouse.move(0, 0);
        await assistant.host.locator('.lc-chatbot-panel').screenshot({ path: `${SHOTS}/report-lines-${lang}-${width}.png` });
      }
    });
  }
}
