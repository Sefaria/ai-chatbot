// Library Assistant screenshots for marketing (Impact Report canvas).
// Renders the real widget from this repo with a mocked chat server and real
// production answers. Run on a Mac so chat text uses SF Pro, as on sefaria.org:
//   npx vite --port 5173            (in one terminal)
//   node scripts/la-screenshots/capture.mjs                 (Hillel and Shammai)
//   CONV=gratitude node scripts/la-screenshots/capture.mjs  (gratitude)
// PNGs land in scripts/la-screenshots/out/<conv>/ (git-ignored).
import { chromium, devices } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const OUT = process.argv[2] || `${ROOT}scripts/la-screenshots/out/${process.env.CONV || 'hillel'}`;
mkdirSync(OUT, { recursive: true });
const BASE = 'http://localhost:5173';

const Q1 = 'What were the main disputes between Hillel and Shammai?';
const A1 = "<p class=\"response-generic\">The disputes between Hillel and Shammai \u2014 and later between their schools, Beit Hillel and Beit Shammai \u2014 are among the most formative debates in rabbinic tradition. The Talmud records hundreds of disagreements spanning nearly every area of Jewish law. What began as a handful of disputes became so extensive that the tradition worried it had become <span class=\"response-quote\">\"like two Torahs instead of one.\"</span></p>\n\n<h3 class=\"response-title\">The Nature of Their Disputes</h3>\n\n<p class=\"response-generic\">The original Hillel-Shammai disputes were few \u2014 the Jerusalem Talmud says they personally disagreed on only four matters. But their disciples, who <span class=\"response-quote\">\"did not attend to their masters as much as necessary,\"</span> multiplied the disputes dramatically. Generally, Beit Shammai tended toward stricter rulings, Beit Hillel toward more lenient ones.</p>\n\n<h3 class=\"response-title\">Key Areas of Dispute</h3>\n<ul class=\"response-list\">\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Jerusalem_Talmud_Chagigah.2.2.2\">Jerusalem Talmud Chagigah 2:2 \u2014 Origin and growth of the disputes</a></li>\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Mishnah_Yevamot.1.4\">Mishnah Yevamot 1:4 \u2014 Marriage laws (levirate marriage, rival wives)</a></li>\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Mishnah_Gittin.8.8\">Mishnah Gittin 8:8 \u2014 Divorce law (get)</a></li>\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Eruvin.13b\">Eruvin 13b \u2014 The famous ruling: \"These and those are the words of the living God\"</a></li>\n</ul>\n\n<h3 class=\"response-title\">Why Did Hillel Win?</h3>\n<p class=\"response-generic\">A heavenly voice (bat kol) ultimately ruled in favor of Beit Hillel \u2014 not because they were right and Beit Shammai wrong, but because, as Eruvin 13b explains, <span class=\"response-quote\">\"they were kind and modest... and were even so humble as to mention the teachings of the school of Shammai before their own.\"</span></p>\n\n<p class=\"response-signoff\">Worth exploring: How did the two schools continue to intermarry and share vessels despite their legal disputes (Yevamot 1:4)? What does it mean for both sides to be \"words of the living God\"? The Mishnah's tractates on Shabbat, family law, and purity are especially rich with Hillel-Shammai debates.</p>";

const Q2 = 'What does it mean that both sides are "words of the living God"?';
const A2 = null; // follow-up is only shown while thinking

const TURNS = [
  { q: Q1, a: A1 },
  { q: Q2, a: A2 },
];

let ANCHOR = 'Key Areas';
if (process.env.CONV === 'gratitude') {
  ANCHOR = 'A Few Key';
  TURNS[0] = { q: 'What do Jewish sources say about gratitude?', a: "<p class=\"response-generic\">Gratitude \u2014 <em>hakarat hatov</em>, literally \"recognizing the good\" \u2014 is woven into the very fabric of Jewish life, from the first words spoken each morning to the structure of daily prayer. The tradition doesn't treat gratitude as merely a feeling; it's a practice, a discipline, and even a defining feature of Jewish identity.</p>\n\n<h3 class=\"response-title\">A Few Key Entry Points</h3>\n\n<ul class=\"response-list\">\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Genesis.29.35\">Genesis 29:35 \u2014 Leah names her son Judah</a>: <span class=\"response-quote\">\"This time I will thank God.\"</span> The name <em>Yehudi</em> (Jew) shares its root with <em>modeh</em> \u2014 \"I give thanks.\" Gratitude is literally embedded in what it means to be a Jew.</li>\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Psalm.107\">Psalm 107 \u2014 The great song of thanksgiving</a>: Opens with <span class=\"response-quote\">\"Give thanks to the Lord, for His lovingkindness is forever.\"</span> The Rabbis drew on this Psalm to define when the <em>HaGomel</em> blessing is recited after surviving danger.</li>\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Deuteronomy.8.10\">Deuteronomy 8:10 \u2014 Birkat Hamazon</a>: <span class=\"response-quote\">\"When you have eaten your fill, give thanks to the Lord your God.\"</span> The Torah specifically commands gratitude <em>after</em> eating \u2014 when we're least likely to feel it.</li>\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Shulchan_Arukh,_Orach_Chayim.127.1\">Shulchan Arukh, Orach Chayyim 127:1 \u2014 Modim D'Rabbanan</a>: Uniquely, when the prayer leader recites the thanksgiving blessing of the Amida, the congregation recites their <em>own</em> parallel prayer \u2014 because thanks cannot be delegated to another person.</li>\n  <li><a class=\"response-link\" href=\"https://www.sefaria.org/Zohar,_Terumah.46.499\">Zohar, Terumah 46 \u2014 Kabbalistic perspective</a>: The Zohar teaches that offering thanks while eating brings <span class=\"response-quote\">\"joy above\"</span> \u2014 gratitude has a cosmic, not just personal, dimension.</li>\n</ul>\n\n<p class=\"response-signoff\">Some threads worth following: What is <em>Modeh Ani</em>, the morning prayer of gratitude? How does Bahya ibn Pakuda's <em>Chovot HaLevavot</em> (Duties of the Heart) develop the ethics of gratitude toward both God and other people? And what is the <em>korban todah</em> \u2014 the thanksgiving offering \u2014 and what traces of it survive in Jewish practice today?</p>" };
  TURNS[1] = { q: 'What is Modeh Ani?', a: null };
}

function sse(e, d) { return `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`; }

async function mock(context, { hangOn } = {}) {
  let n = 0;
  await context.route('**/static/icons/**', (route) => {
    const file = new URL(route.request().url()).pathname.split('/').pop();
    return route.fulfill({ path: `${ROOT}server/static/icons/${file}`, contentType: 'image/svg+xml' });
  });
  await context.route('**/api/**', (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path.endsWith('/chat/stream')) {
      const body = req.postDataJSON();
      const turn = TURNS[n]; n += 1;
      if (hangOn === n) return; // leave pending: "thinking" state
      let out = '';
      out += sse('message', { messageId: `m${n}`, sessionId: body.sessionId, timestamp: new Date().toISOString(),
        markdown: turn.a, traceId: `t${n}`, toolCalls: [], stats: {}, session: { turnCount: n } });
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: out });
    }
    if (path.endsWith('/v2/prompts/defaults')) return route.fulfill({ json: { corePromptSlug: '', labs: false } });
    if (path.endsWith('/history/conversations')) return route.fulfill({ json: { conversations: [], hasMore: false, total: 0 } });
    if (path.endsWith('/history')) return route.fulfill({ json: { messages: [], hasMore: false, session: null } });
    return route.fulfill({ json: { success: true } });
  });
}

const CLEAN = `body{background:#fff!important} body > *:not(lc-chatbot){visibility:hidden!important}`;

async function run(name, ctxOpts, { hangOn, scrollTop, size, anchor } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const context = await browser.newContext({ ...ctxOpts, reducedMotion: 'reduce' });
  await mock(context, { hangOn });
  if (size) await context.addInitScript((v) => localStorage.setItem('lc_chatbot:size', v), JSON.stringify(size));
  const page = await context.newPage();
  await page.goto(`${BASE}/?user-id=demo`);
  await page.addStyleTag({ content: CLEAN });
  // The same Google Fonts link sefaria.org loads on every page (Roboto + Heebo)
  await page.addStyleTag({ url: 'https://fonts.googleapis.com/css?family=Roboto:100,200,300,400,500,600,700,800,900%7CHeebo:100,200,300,400,500,600,700,800,900&subset=hebrew' });
  await page.waitForTimeout(1500);
  // The sign-off shows blue on sefaria.org; this repo's CSS leaves it inheriting dark text
  await page.evaluate(() => { const st = document.createElement('style'); st.textContent = '.message-content .response-signoff{color:var(--module-primary)}'; document.querySelector('lc-chatbot').shadowRoot.appendChild(st); });
  await page.evaluate(() => document.dispatchEvent(new CustomEvent('chatbot:open', { detail: { source: 'header' } })));
  await page.locator('lc-chatbot').getByRole('dialog', { name: 'Chat window' }).waitFor();
  const box = page.locator('lc-chatbot textarea');
  const turns = hangOn ? TURNS : TURNS.slice(0, 1);
  for (let i = 0; i < turns.length; i++) {
    await box.fill(TURNS[i].q);
    await box.press('Enter');
    if (hangOn === i + 1) { await page.waitForTimeout(2500); break; }
    await page.locator('lc-chatbot .message.assistant .feedback-btn').nth(i * 2).waitFor();
    await page.waitForTimeout(600);
  }
  await page.locator('lc-chatbot textarea').blur();
  if (scrollTop === undefined && !hangOn && !anchor) {
    // Show the last question in full above its answer
    await page.evaluate(() => {
      const root = document.querySelector('lc-chatbot').shadowRoot;
      const users = root.querySelectorAll('.message.user');
      const last = users[users.length - 1];
      let box = last.parentElement;
      while (box && box.scrollHeight <= box.clientHeight) box = box.parentElement;
      box.scrollTop += last.getBoundingClientRect().top - box.getBoundingClientRect().top - 16;
    });
  }
  if (anchor) {
    await page.evaluate((a) => {
      const root = document.querySelector('lc-chatbot').shadowRoot;
      const h = [...root.querySelectorAll('h3')].find((e) => e.textContent.includes(a));
      let box = h.parentElement;
      while (box && box.scrollHeight <= box.clientHeight) box = box.parentElement;
      box.scrollTop += h.getBoundingClientRect().top - box.getBoundingClientRect().top - 16;
    }, anchor);
  }
  if (scrollTop !== undefined) {
    await page.evaluate((t) => { const el = document.querySelector('lc-chatbot').shadowRoot.querySelector('.messages, .lc-messages, [class*="messages"]'); if (el) el.scrollTop = t; }, scrollTop);
  }
  await page.evaluate(async () => { await document.fonts.load('600 18px Roboto'); await document.fonts.ready; });
  await page.mouse.move(0, 0);
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${OUT}/${name}-fullscreen.png` });
  const panel = page.locator('lc-chatbot').getByRole('dialog', { name: 'Chat window' });
  await panel.screenshot({ path: `${OUT}/${name}-panel.png`, omitBackground: true });
  await browser.close();
}

const desktop = { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 };
const mobile = { ...devices['iPhone 14 Pro'] };
await run('desktop-tall-conversation', desktop, { size: { width: 340, height: 640 } });
await run('desktop-tall-thinking', desktop, { hangOn: 2, size: { width: 340, height: 640 } });
await run('desktop-conversation', desktop, { size: { width: 340, height: 456 } });
await run('desktop-thinking', desktop, { hangOn: 2, size: { width: 340, height: 456 } });
await run('mobile-conversation', mobile, { anchor: ANCHOR });
await run('mobile-thinking', mobile, { hangOn: 2 });
await run('mobile-conversation-top', mobile, { scrollTop: 0 });
console.log('done');
