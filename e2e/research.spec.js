/**
 * Deep research: a large question, a plan to start or change, real steps, stopping, leaving,
 * and the report. The research API is mocked with the server's contract examples.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import { readFileSync } from 'node:fs';
import { AssistantPage, t } from './pages/assistantPage.js';

const QUESTION = 'How do the sources describe the evening Shema?';
const he = JSON.parse(readFileSync(new URL('../src/i18n/locales/he.json', import.meta.url), 'utf-8'));

async function setUp(page, context, options) {
  await mockChatServer(context);
  const server = await mockResearchServer(context, options);
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  return { server, assistant };
}

/** A run that has been started and is under way. */
async function running(page, context) {
  const { server, assistant } = await setUp(page, context);
  await assistant.askResearch(QUESTION);
  await assistant.researchButton('plan.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
  return { server, assistant };
}

test.describe('switched off', () => {
  test('a user the server does not offer it to sees the chat as it was', async ({ page, context }) => {
    await mockChatServer(context);
    const server = await mockResearchServer(context);
    server.errors.capability = { status: 404, json: { error: 'research_unavailable' } };
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();
    await assistant.ask('What is Shabbat?');
    await assistant.close();
    await assistant.open();

    expect(server.paths()).toEqual(['capability']);
    await expect(assistant.researchChip).toHaveCount(0);
    await expect(assistant.researchStatus).toHaveCount(0);
    await expect(assistant.footer).not.toHaveClass(/with-research/);
  });

  test('a logged-out visitor causes no research request at all', async ({ page, context }) => {
    await mockChatServer(context);
    const server = await mockResearchServer(context);
    const assistant = new AssistantPage(page);
    await assistant.goto();
    await assistant.open();
    await assistant.ask('What is Shabbat?');

    expect(server.requests).toEqual([]);
    await expect(assistant.researchChip).toHaveCount(0);
  });
});

test('the whole journey: a question back, the plan, the steps and the report', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.after.create = 'planning';

  await assistant.researchChip.click();
  await expect(assistant.researchChip).toHaveAttribute('aria-pressed', 'true');
  await expect(assistant.input).toHaveAttribute('placeholder', t('assistant.research.placeholder'));
  await assistant.send(QUESTION);

  await expect(assistant.heading('planning.title')).toBeVisible();
  await expect(assistant.input).toBeDisabled();
  server.now('needs_answer');
  await expect(assistant.research.getByText('Should I include later halakhic codes?')).toBeVisible();
  await expect(assistant.researchStatus).toHaveText(t('assistant.research.announce.question'));
  await expect(assistant.researchChip).toHaveAttribute('aria-disabled', 'true');
  await expect(assistant.input).toHaveAttribute('placeholder', t('assistant.research.clarify.placeholder'));

  await assistant.send('Yes, include them.');
  await expect(assistant.heading('plan.title')).toBeVisible();
  expect(server.bodies('answer')[0].text).toBe('Yes, include them.');
  await expect(assistant.researchHeading).toContainText('The time for the evening Shema');
  // The three steps; the questions under them and the report's lines are list items too
  await expect(assistant.research.locator('.steps > li')).toHaveCount(3);
  await expect(assistant.research).toContainText('About 3 to 8 minutes');
  await expect(assistant.researchText('plan.last')).toHaveCount(0);
  await expect(assistant.sendButton).toBeDisabled();

  server.after.start = 'queued';
  await assistant.researchButton('plan.start').click();
  await expect(assistant.heading('queued.title')).toBeVisible();
  await expect(assistant.researchText('leave')).toBeVisible();
  await expect(assistant.researchButton('stop')).toBeVisible();

  server.now('running');
  await expect(assistant.heading('running.title')).toBeVisible();
  // What it is doing now, and what it has read, under its category
  await expect(assistant.researchSteps).toHaveCount(1);
  const mishnah = assistant.research.getByRole('region', { name: 'Mishnah', exact: true });
  await expect(mishnah.getByRole('link', { name: 'Mishnah Berakhot 1:1' })).toHaveAttribute('href', /\/Mishnah_Berakhot\.1\.1$/);
  await assistant.showSteps();
  await expect(assistant.researchSteps).toHaveCount(4);
  await expect(assistant.researchSteps.nth(1)).toContainText('Reading Mishnah Berakhot 1:1');
  await expect(assistant.researchSteps.last()).toHaveAttribute('aria-current', 'step');
  await expect(assistant.researchStatus).toHaveText(t('assistant.research.announce.started'));

  // Only the events after those already seen are asked for
  server.now('running', { events: [...server.run.events, { seq: 5, type: 'check', args: {} }] });
  await expect(assistant.researchSteps.last()).toContainText(t('assistant.research.step.check'));
  expect(server.bodies('status').at(-1).after).toBeGreaterThanOrEqual(4);
  await expect(assistant.research.getByRole('button', { name: 'All steps (5)' })).toBeVisible();
  await expect(assistant.research.getByText('Searching for “evening Shema time”')).toHaveCount(1);

  server.now('done');
  // A card with the short answer; the report itself opens on request, on its title
  await expect(assistant.openReportButton).toBeVisible();
  await expect(assistant.research).toContainText('1 source · 3 min');
  await expect(assistant.researchStatus).toHaveText(t('assistant.research.announce.ready'));
  await expect(assistant.report).toHaveCount(0);
  await assistant.readReport();
  await expect(assistant.report.getByRole('heading', { level: 3 })).toBeFocused();
  await expect(assistant.report.getByRole('heading', { level: 3 })).toBeInViewport();
  for (const section of ['short', 'findings', 'disagreements']) {
    await expect(assistant.report.getByRole('heading', { name: t(`assistant.research.report.${section}`), exact: true })).toBeVisible();
  }
  await expect(assistant.report).toContainText('Deep research · 1 source · 3 min');
  await expect(assistant.report.locator('.quoted')).toHaveCSS('direction', 'rtl');
  await expect(assistant.report).toContainText(t('assistant.research.report.translation'));
  // A source is a number in the text, and the same number in the list
  await expect(assistant.citations.first()).toHaveText('1');
  await expect(assistant.citations.first()).toHaveAccessibleName('Source 1: Mishnah Berakhot 1:1');
  await expect(assistant.citations.first()).toHaveAttribute('href', 'https://www.sefaria.org/Mishnah_Berakhot.1.1');
  // What was not found and the sources open on request
  await expect(assistant.report).not.toContainText(t('assistant.research.report.notfound.note'));
  await assistant.reportFold('notfound').click();
  await expect(assistant.report).toContainText(t('assistant.research.report.notfound.note'));
  await expect(assistant.reportFold('sources')).toHaveAttribute('aria-expanded', 'false');
  await assistant.reportFold('sources').click();
  await expect(assistant.report.getByRole('listitem').last()).toHaveText(/^1\s*Mishnah Berakhot 1:1 Torat Emet 357, Hebrew$/);

  // Ordinary chat again
  await assistant.reportBack.click();
  await expect(assistant.report).toHaveCount(0);
  await expect(assistant.openReportButton).toBeFocused();
  await expect(assistant.input).toBeEnabled();
  await expect(assistant.researchChip).toHaveAttribute('aria-pressed', 'false');
  await assistant.ask('And the morning Shema?');
});

/** The report of a run whose library was PageIndex says so. */
async function pageindexReport(page, context, changes) {
  const { server, assistant } = await running(page, context);
  const { report } = (server.now('done'), server.run);
  server.now('done', { report: { ...report, ...changes, stats: { ...report.stats, pageindex: true } } });
  await assistant.readReport();
  return assistant;
}

for (const lang of ['en', 'he']) {
  test(`a report searched with PageIndex ends by saying so, with a guide (${lang})`, async ({ page, context }) => {
    const assistant = await pageindexReport(page, context, { lang });
    const line = assistant.report.locator('> p').last();
    const word = lang === 'he' ? (key) => he[key] : t;
    await expect(line).toContainText(word('assistant.research.report.pageindex'));
    const link = line.getByRole('link', { name: word('assistant.research.report.pageindex.link') });
    await expect(link).toHaveAttribute('href', 'https://github.com/Sefaria/sefaria-pageindex/blob/main/docs/connect-to-claude.md');
    await expect(link).toHaveAttribute('target', '_blank');
    await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });
}

test('the guide opens as an ordinary link, not the way a source does', async ({ page, context }) => {
  await context.route('https://github.com/**', (route) => route.fulfill({ body: 'guide' }));
  const assistant = await pageindexReport(page, context);
  // A source link is taken over by the widget, which calls window.open itself
  await page.evaluate(() => {
    window.opened = [];
    window.open = (url) => window.opened.push(url);
  });
  const popup = page.waitForEvent('popup');
  await assistant.report.getByRole('link', { name: t('assistant.research.report.pageindex.link') }).click();
  await popup;
  expect(await page.evaluate(() => window.opened)).toEqual([]);
});

test('a report that does not say it used PageIndex has no such line', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  server.now('done');
  await assistant.readReport();
  await expect(assistant.report).toContainText(t('assistant.research.report.method'));
  await expect(assistant.report).not.toContainText('PageIndex');
});

test('text from the model is shown as text', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  const { report } = (server.now('done'), server.run);
  server.now('done', { report: { ...report, title: '<img src=x onerror="window.injected=1">' } });
  await assistant.readReport();
  await expect(assistant.report.getByRole('heading', { level: 3 })).toHaveText('<img src=x onerror="window.injected=1">');
  await expect(assistant.report.locator('img')).toHaveCount(0);
});

test('a version the library does not name is left out', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  const { report } = (server.now('done'), server.run);
  const unnamed = (item) => (item.kind === 'quote' ? { ...item, translated_by: '' } : item);
  server.now('done', {
    report: {
      ...report,
      findings: report.findings.map((f) => ({ ...f, items: f.items.map(unnamed) })),
      sources: report.sources.map((source) => ({ ...source, version: '' })),
    },
  });
  await assistant.readReport();
  await expect(assistant.report).toContainText(t('assistant.research.report.translation.library'));
  await assistant.reportFold('sources').click();
  await expect(assistant.report).not.toContainText('Torat Emet 357');
});

test('the plan can be edited before it starts', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  await assistant.askResearch(QUESTION);

  await assistant.researchButton('plan.edit').click();
  await expect(assistant.planEditor).toBeFocused();
  await assistant.planEditor.fill('');
  await assistant.researchButton('edit.start').click();
  await expect(assistant.researchText('edit.error.empty')).toBeVisible();
  // Said as it is typed, and Start sends nothing
  await assistant.planEditor.fill('1\n2\n3\n4\n5\n6\n7\n8\n9');
  await expect(assistant.research).toContainText('There are 9 steps. The most is 8.');
  await assistant.researchButton('edit.start').click();
  expect(server.bodies('start')).toEqual([]);

  // Escape discards, without closing the panel
  await assistant.planEditor.press('Escape');
  await expect(assistant.researchButton('plan.edit')).toBeFocused();
  await expect(assistant.panel).toBeVisible();

  server.errors.start = { status: 422, json: { error: 'not_allowed_question' } };
  await assistant.researchButton('plan.edit').click();
  await assistant.planEditor.fill('Only the Mishnah\nOnly the Talmud');
  await assistant.researchButton('edit.start').click();
  await expect(assistant.researchText('edit.error.blocked')).toBeVisible();

  delete server.errors.start;
  await assistant.researchButton('edit.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
  expect(server.bodies('start').at(-1).plan).toEqual(['Only the Mishnah', 'Only the Talmud']);
});

test('an unchanged plan starts without sending lines', async ({ page, context }) => {
  const { server } = await running(page, context);
  expect(server.bodies('start')[0].plan).toBeUndefined();
});

test('a refused answer stays said, and the answer stays in the box', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.after.create = 'needs_answer';
  server.errors.answer = { status: 422, json: { error: 'not_allowed_question' } };
  await assistant.askResearch(QUESTION);
  await assistant.send('Something else');

  await expect(assistant.researchText('refused.question')).toBeVisible();
  await expect(assistant.input).toHaveValue('Something else');
  delete server.errors.answer;
  await assistant.research.getByRole('button', { name: t('assistant.research.clarify.skip') }).click();
  await expect(assistant.heading('plan.title')).toBeVisible();
  expect(server.bodies('answer').at(-1).skip).toBe(true);
});

test('cancelling the plan returns the question to the text box', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.after.stop = 'cancelled';
  await assistant.askResearch(QUESTION);
  await assistant.researchButton('plan.cancel').click();

  await expect(assistant.input).toHaveValue(QUESTION);
  await expect(assistant.input).toBeEnabled();
  await expect(assistant.research).toHaveCount(0);
});

test('stopping offers what was found so far', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  await assistant.researchButton('stop').click();
  await expect(assistant.heading('stopping.title')).toBeVisible();
  await expect(assistant.researchButton('stop')).toBeDisabled();
  await expect(assistant.researchHeading).toBeFocused();

  server.now('stopped');
  await expect(assistant.heading('stopped.title')).toBeVisible();
  await expect(assistant.research).toContainText('1 source was read.');
  await expect(assistant.report).toHaveCount(0);
  await assistant.researchButton('partial.show').click();
  await expect(assistant.report).toContainText(t('assistant.research.partial.stopped'));
  await page.keyboard.press('Escape');
  await expect(assistant.report).toHaveCount(0);
  await expect(assistant.panel).toBeVisible();

  await assistant.researchButton('again').click();
  await expect(assistant.input).toHaveValue(QUESTION);
  await expect(assistant.researchChip).toHaveAttribute('aria-pressed', 'true');
});

test('stopping before anything was checked offers only to start again', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  await assistant.researchButton('stop').click();
  server.now('stopped', { report: null, sourcesRead: 0 });

  await expect(assistant.researchText('stopped.none')).toBeVisible();
  await expect(assistant.researchButton('partial.show')).toHaveCount(0);
  await expect(assistant.researchButton('again')).toBeVisible();
});

test('a stop that cannot be confirmed says so and can be tried again', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  server.errors.stop = { status: 500 };
  await assistant.researchButton('stop').click();
  await expect(assistant.alerts).toHaveText(t('assistant.stop.error'));
  await expect(assistant.researchButton('stop')).toBeEnabled();
});

for (const [lang, minutes, says] of [
  ['en', [10, 40], 'usually 10 to 40 minutes'],
  ['he', [10, 40], 'בדרך כלל בין 10 ל-40 דקות'],
  ['en', [8, 8], 'usually about 8 minutes'],
  ['he', [8, 8], 'בדרך כלל כ-8 דקות']
]) {
  test(`a running research says the usual time, not a limit: ${says}`, async ({ page, context }) => {
    const { server, assistant } = await running(page, context);
    if (lang === 'he') await assistant.setInterfaceLanguage('he');
    server.now('running', { minutes, elapsedSeconds: 60 });
    await expect(assistant.research.locator('.research-time')).toContainText(says);
  });
}

for (const [lang, says] of [
  ['en', 'About 8 minutes.'],
  ['he', 'כ-8 דקות.']
]) {
  test(`a plan whose shortest and longest time are one says it once: ${says}`, async ({ page, context }) => {
    const { server, assistant } = await setUp(page, context);
    server.after.create = ['plan_ready', { minutes: [8, 8] }];
    await assistant.askResearch(QUESTION);
    await assistant.setInterfaceLanguage(lang);
    await expect(assistant.research).toContainText(says);
    await expect(assistant.research).not.toContainText(lang === 'he' ? '8 עד 8' : '8 to 8');
  });
}

test('past the usual time the bar stays full and nothing says the research is late', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  server.now('running', { minutes: [10, 40], elapsedSeconds: 4000 });
  const time = assistant.research.locator('.research-time');
  await expect(time).toContainText('usually 10 to 40 minutes');
  await expect(time.locator('.bar span')).toHaveAttribute('style', /inline-size: 100%/);
  await expect(assistant.heading('running.title')).toBeVisible();
  await expect(assistant.research).not.toContainText(/late|over|limit|longer/i);
});

for (const [stopReason, lang, says] of [
  ['time_limit', 'en', 'the research reached its time limit before'],
  ['tool_limit', 'en', 'the research used all its searches and readings before'],
  ['cost_limit', 'en', 'the research reached its cost limit before'],
  ['time_limit', 'he', 'המחקר הגיע למגבלת הזמן לפני'],
  ['tool_limit', 'he', 'המחקר ניצל את כל החיפושים והקריאות שלו לפני'],
  ['cost_limit', 'he', 'המחקר הגיע למגבלת העלות לפני']
]) {
  test(`a run that reached its ${stopReason} names the limit on its card and in its report (${lang})`, async ({ page, context }) => {
    const { server, assistant } = await running(page, context);
    if (lang === 'he') await assistant.setInterfaceLanguage('he');
    server.now('partial', { stopReason, minutes: [3, 12] });
    await expect(assistant.research).toContainText(says);
    await assistant.research.locator('.research-btn.primary').click();
    await expect(assistant.report).toContainText(says);
  });
}

test('a failed run says so', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  server.now('failed', { sourcesRead: 0 });
  await expect(assistant.heading('failed.title')).toBeVisible();
  await expect(assistant.research).toContainText(t('assistant.research.failed.notcounted'));
  await expect(assistant.researchButton('again')).toBeVisible();
  await expect(assistant.input).toBeEnabled();
});

test('a lost connection keeps the steps and says the research continues', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  await assistant.showSteps();
  server.errors.status = { status: 500 };
  await expect(assistant.researchText('offline')).toBeVisible();
  await expect(assistant.researchSteps).toHaveCount(4);
  delete server.errors.status;
  await expect(assistant.researchText('offline')).toHaveCount(0, { timeout: 15_000 });
});

test('the daily limit offers an ordinary answer instead', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.errors.create = { status: 429, json: { error: 'daily_limit' } };
  await assistant.askResearch(QUESTION);

  await expect(assistant.research).toContainText("You've used today's 3 research runs.");
  await expect(assistant.input).toHaveValue(QUESTION);
  await assistant.researchButton('limit.ordinary').click();
  await expect(assistant.answers).toHaveCount(1);
  await expect(assistant.userMessages).toHaveCount(1);
  await expect(assistant.research).toHaveCount(0);
});

test('a busy service can be tried again as research', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.errors.create = { status: 429, json: { error: 'busy' } };
  await assistant.askResearch(QUESTION);
  await expect(assistant.researchText('limit.busy')).toBeVisible();

  // What was typed since is neither sent nor lost
  await assistant.input.fill('Another thought');
  delete server.errors.create;
  await assistant.researchButton('again').click();
  await expect(assistant.input).toHaveValue('Another thought');
  expect(server.bodies('create').map((body) => body.text)).toEqual([QUESTION, QUESTION]);
  await expect(assistant.heading('plan.title')).toBeVisible();
  await expect(assistant.userMessages).toHaveCount(1);
  await expect(assistant.answers).toHaveCount(0);
});

test('a busy service says so, and a new send clears the notice', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.errors.create = { status: 429, json: { error: 'busy' } };
  await assistant.askResearch(QUESTION);
  await expect(assistant.researchText('limit.busy')).toBeVisible();

  await assistant.input.press('Enter');
  await expect(assistant.answers).toHaveCount(1);
  await expect(assistant.userMessages).toHaveCount(1);
  await expect(assistant.research).toHaveCount(0);
});

test('with the service down the chip is shown but does nothing', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context, { capability: { available: false } });
  await expect(assistant.researchChip).toHaveAttribute('aria-disabled', 'true');
  await expect(assistant.researchText('unavailable')).toBeVisible();
  await assistant.researchChip.click({ force: true });
  await assistant.ask(QUESTION);
  expect(server.paths()).not.toContain('create');
});

test('a run keeps going after leaving, and its report is there on return', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  await assistant.close();
  server.now('done');
  await expect(assistant.host.getByRole('button', { name: t('assistant.floating_button.aria') }))
    .toBeVisible();
  await expect.poll(() => server.run.status).toBe('done');
  await assistant.host.getByText(t('assistant.header.response_ready_announcement')).waitFor({ state: 'attached' });

  // A reload: the saved conversation asks for its run again
  await page.reload();
  await assistant.open();
  await assistant.readReport();
  await expect(assistant.report).toContainText('Researched Jan 5');
});

test('returning while it still runs shows where it is', async ({ page, context }) => {
  const { assistant } = await running(page, context);
  await page.reload();
  await assistant.open();
  await expect(assistant.heading('running.title')).toBeVisible();
  await expect(assistant.researchStatus).toHaveText(t('assistant.research.announce.inProgress'));
});

test('a run this browser does not know of is found by its conversation', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  await page.evaluate(() => {
    for (const key of Object.keys(localStorage).filter((k) => k.includes('messages'))) {
      const messages = JSON.parse(localStorage.getItem(key));
      localStorage.setItem(key, JSON.stringify(messages.filter((m) => m.role !== 'research')));
    }
  });
  await page.reload();
  await assistant.open();
  await expect(assistant.heading('running.title')).toBeVisible();
  expect(server.paths()).toContain('active');
});

test('history says where a research stands, and it opens again; other chats are not blocked', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  // The real server saves the question, so the conversation is in the list
  await context.route('**/api/history/conversations?*', (route) => route.fulfill({ json: {
    conversations: [{ sessionId: server.ids.sessionId, title: QUESTION, lastActivity: new Date().toISOString() }],
    hasMore: false
  } }));
  await assistant.openHistory();
  await expect(assistant.historyConversations.first()).toContainText(t('assistant.research.history.running'));

  await assistant.startChatFromHistory();
  await expect(assistant.input).toBeEnabled();
  await assistant.ask('What is Shabbat?');

  server.now('done');
  await assistant.historyConversations.filter({ hasText: QUESTION }).click();
  await assistant.readReport();
  await expect(assistant.report).toBeVisible();
  // Another conversation is not covered by it
  await assistant.startChatFromHistory();
  await expect(assistant.report).toHaveCount(0);
  await expect(assistant.input).toBeEnabled();
  await expect(assistant.historyConversations.filter({ hasText: QUESTION }))
    .toContainText(t('assistant.research.history.ready'));
});

test('in Hebrew the steps run right to left and the report follows its own language', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  await assistant.setInterfaceLanguage('he');
  await expect(assistant.research.locator('.progress-trail-list').first()).toHaveAttribute('dir', 'rtl');
  await expect(assistant.research).toContainText('משנה ברכות א׳:א׳');

  server.now('done');
  const open = assistant.research.locator('.research-btn.primary');
  await open.click();
  await expect(assistant.report).toHaveAttribute('dir', 'ltr');
  server.now('done', { report: { ...server.run.report, lang: 'he' } });
  await page.reload();
  await assistant.open();
  await open.click();
  await expect(assistant.report).toHaveAttribute('dir', 'rtl');
  await expect(assistant.report).toHaveAttribute('lang', 'he');
  await expect(assistant.citations.first()).toHaveAccessibleName('מקור 1: משנה ברכות א׳:א׳');
});

test('the whole journey by keyboard', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  await assistant.input.focus();
  // Textarea, then the chip, then Send
  await page.keyboard.press('Tab');
  await expect(assistant.researchChip).toBeFocused();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Escape');
  await expect(assistant.researchChip).toHaveAttribute('aria-pressed', 'false');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Space');
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.type(QUESTION);
  await page.keyboard.press('Enter');

  // The disabled text box hands focus to the plan's heading, not the one of the wait before it
  await expect(assistant.researchButton('plan.start')).toBeVisible();
  await expect(assistant.researchHeading).toBeFocused();
  // The plan first: the control that opens every step, then the three steps
  await page.keyboard.press('Tab');
  await expect(assistant.researchButton('plan.open_all')).toBeFocused();
  for (let step = 0; step < 3; step += 1) await page.keyboard.press('Tab');
  await page.keyboard.press('Tab');
  await expect(assistant.research.getByRole('button', { name: /^Where to search/ })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(assistant.researchButton('plan.start')).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(assistant.heading('running.title')).toBeVisible();
  await expect(assistant.researchHeading).toBeFocused();

  await assistant.researchButton('stop').focus();
  await page.keyboard.press('Enter');
  await expect(assistant.researchHeading).toBeFocused();
  server.now('stopped');
  await expect(assistant.heading('stopped.title')).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(assistant.researchButton('partial.show')).toBeFocused();
});

test('a report arriving does not move focus', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  const close = assistant.host.getByRole('button', { name: t('assistant.header.close.tooltip'), exact: true });
  await close.focus();
  server.now('done');
  await expect(assistant.openReportButton).toBeVisible();
  await expect(close).toBeFocused();
});

test('history from the server shows its status word, and the saved report opens as a report', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.ids = { sessionId: 'sess_elsewhere', messageId: 'msg_elsewhere', question: QUESTION };
  server.now('done');
  const at = '2027-01-05T12:00:00Z';
  const conversation = { sessionId: 'sess_elsewhere', title: QUESTION, lastActivity: at, researchStatus: 'done' };
  await context.route('**/api/history/conversations?*', (route) =>
    route.fulfill({ json: { conversations: [conversation], hasMore: false } }));
  await context.route('**/api/history/conversations/sess_elsewhere?*', (route) => route.fulfill({ json: {
    conversation,
    messages: [
      { messageId: 'msg_elsewhere', role: 'user', content: QUESTION, timestamp: at, researchRunId: server.run.id },
      { messageId: 'msg_report', role: 'assistant', content: 'The saved report as text', timestamp: at, researchRunId: server.run.id }
    ]
  } }));

  await assistant.openHistory();
  await expect(assistant.historyConversations.first()).toContainText(`${t('assistant.research.history.ready')} · `);
  await assistant.historyConversations.first().click();
  await assistant.readReport();
  await expect(assistant.report).toContainText('Researched Jan 5');
  await expect(assistant.messageList).not.toContainText('The saved report as text');
});

test('a plan that expired can be researched again', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.after.create = 'expired';
  await assistant.askResearch(QUESTION);
  await expect(assistant.researchText('plan.expired')).toBeVisible();
  await assistant.researchButton('again').click();
  await expect(assistant.input).toHaveValue(QUESTION);
});

test('a report whose run was purged opens as the saved text', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.errors.status = { status: 404, json: { error: 'not_found' } };
  const at = '2027-01-05T12:00:00Z';
  const conversation = { sessionId: 'sess_old', title: QUESTION, lastActivity: at };
  await context.route('**/api/history/conversations?*', (route) =>
    route.fulfill({ json: { conversations: [conversation], hasMore: false } }));
  await context.route('**/api/history/conversations/sess_old?*', (route) => route.fulfill({ json: {
    conversation,
    messages: [
      { messageId: 'msg_q', role: 'user', content: QUESTION, timestamp: at, researchRunId: 'gone' },
      { messageId: 'msg_report', role: 'assistant', content: 'The saved report as text', timestamp: at, researchRunId: 'gone' }
    ]
  } }));

  await assistant.openHistory();
  await assistant.historyConversations.first().click();
  await expect(assistant.answers).toContainText('The saved report as text');
  expect(server.paths()).toContain('status');
  await expect(assistant.input).toBeEnabled();
});

for (const [name, next] of [['signs out', ''], ['is replaced by another', 'another-user-token']]) {
  test(`nothing of the research stays when the user ${name} without a reload`, async ({ page, context }) => {
    const { server, assistant } = await running(page, context);
    // The server has not offered it to the new user
    server.errors.capability = { status: 404, json: { error: 'research_unavailable' } };
    await assistant.setUserId(next);

    await expect(assistant.researchChip).toHaveCount(0);
    await expect(assistant.researchStatus).toHaveCount(0);
    await expect(assistant.research).toHaveCount(0);
    await expect(assistant.footer).not.toHaveClass(/with-research/);
    await expect(assistant.input).toBeEnabled();
    const asked = server.requests.length;
    // Longer than the poll interval
    await page.waitForTimeout(2500);
    expect(server.requests.slice(asked).filter(([path]) => path !== 'capability')).toEqual([]);
    expect(server.requests.filter(([, body]) => body.userId === next).map(([path]) => path))
      .toEqual(next ? ['capability'] : []);
  });
}

test('the report keeps its place, jumps between its sections, and lets the chat be', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  const { report } = (server.now('done'), server.run);
  const long = Array.from({ length: 12 }, () => report.findings[0]);
  server.now('done', { report: { ...report, findings: long } });
  await assistant.readReport();

  const header = assistant.host.getByRole('banner');
  await assistant.reportSection('report.sources.title').click();
  await expect(assistant.reportSection('report.sources.title')).toHaveAttribute('aria-current', 'true');
  await expect(assistant.report.getByRole('link', { name: 'Mishnah Berakhot 1:1' }).last()).toBeInViewport();
  // Only the report scrolled, not the panel around it
  await expect(header).toBeInViewport({ ratio: 1 });
  // The covered chat can't be reached meanwhile
  await expect(assistant.footer).toHaveAttribute('inert', '');

  const scroller = assistant.host.locator('.reader .scroller');
  const place = await scroller.evaluate((el) => el.scrollTop);
  expect(place).toBeGreaterThan(200);
  await assistant.reportBack.click();
  await expect(assistant.input).toBeEnabled();
  await assistant.readReport();
  expect(await scroller.evaluate((el) => el.scrollTop)).toBeCloseTo(place, -1);
});

test('Escape closes the report wherever focus is in the panel, and on phones history comes first', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  server.now('done');
  await assistant.readReport();
  await assistant.report.getByRole('heading', { level: 3 }).click();
  await assistant.reportBack.focus();
  await page.keyboard.press('Escape');
  await expect(assistant.report).toHaveCount(0);
  await expect(assistant.panel).toBeVisible();

  await page.setViewportSize({ width: 390, height: 800 });
  await assistant.readReport();
  await assistant.openHistory();
  await expect(assistant.reportBack).toHaveCount(0);
});

test('a source without a category is listed all the same', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  const { report } = (server.now('done'), server.run);
  // As a report saved before categories were kept
  server.now('done', { report: { ...report, sources: report.sources.map(({ category, ...source }) => source) } });
  await assistant.readReport();
  await assistant.reportFold('sources').click();
  await expect(assistant.report.getByRole('region', { name: t('assistant.research.category.other') })
    .getByRole('link', { name: 'Mishnah Berakhot 1:1' })).toBeVisible();
});

test('where to search is chosen on the plan and kept, with one search always on', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  await assistant.askResearch(QUESTION);
  await assistant.research.getByRole('button', { name: 'Where to search (4 of 4)' }).click();

  await assistant.searchSwitch('dictionaries').uncheck();
  await expect.poll(() => server.bodies('preferences').at(-1)?.sources).toEqual(['pageindex', 'semantic', 'topics']);
  await assistant.searchSwitch('pageindex').uncheck();
  await expect(assistant.searchSwitch('semantic')).toBeDisabled();
  await expect(assistant.research.getByRole('button', { name: 'Where to search (2 of 4)' })).toBeVisible();

  // Not saved: it says so and goes back
  server.errors.preferences = { status: 500 };
  await assistant.searchSwitch('topics').click();
  await expect(assistant.researchText('choice.error')).toBeVisible();
  await expect(assistant.searchSwitch('topics')).toBeChecked();

  await assistant.researchButton('plan.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
});

test('quick changes to where to search end on the last one, also when an early one is not saved', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  const sent = [];
  await context.route('**/api/v2/research/preferences', async (route) => {
    const { sources } = route.request().postDataJSON();
    sent.push(sources);
    const first = sent.length === 1;
    await new Promise((resolve) => setTimeout(resolve, first ? 700 : 50));
    if (first) return route.fulfill({ status: 500, json: {} });
    const all = ['pageindex', 'semantic', 'topics', 'dictionaries'];
    return route.fulfill({ json: { sources: Object.fromEntries(all.map((name) => [name, sources.includes(name)])) } });
  });
  await assistant.askResearch(QUESTION);
  await assistant.research.getByRole('button', { name: /^Where to search/ }).click();
  await assistant.searchSwitch('semantic').click();
  await assistant.searchSwitch('topics').click();

  await expect.poll(() => sent.length).toBe(2);
  await expect(assistant.research.getByRole('button', { name: 'Where to search (2 of 4)' })).toBeVisible();
  expect(sent[1]).toEqual(['pageindex', 'dictionaries']);
  await expect(assistant.searchSwitch('semantic')).not.toBeChecked();
  await expect(assistant.searchSwitch('topics')).not.toBeChecked();
});

/** The first request to save where to search is held until `release`; `sent` has every body. */
async function holdFirstSave(context) {
  const all = ['pageindex', 'semantic', 'topics', 'dictionaries'];
  const held = { sent: [] };
  const released = new Promise((resolve) => { held.release = resolve; });
  await context.route('**/api/v2/research/preferences', async (route) => {
    const body = route.request().postDataJSON();
    held.sent.push(body);
    if (held.sent.length === 1) await released;
    return route.fulfill({ json: { sources: Object.fromEntries(all.map((name) => [name, body.sources.includes(name)])) } });
  });
  return held;
}

test('the next user waits for no save of the previous one', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  const held = await holdFirstSave(context);
  await assistant.askResearch(QUESTION);
  await assistant.research.getByRole('button', { name: /^Where to search/ }).click();
  await assistant.searchSwitch('dictionaries').click();
  await expect.poll(() => held.sent.length).toBe(1);

  await assistant.setUserId('another-user-token');
  // The new user's own choice, not the previous one's
  const choice = assistant.research.getByRole('button', { name: 'Where to search (4 of 4)' });
  await expect(choice).toBeVisible();
  if (await choice.getAttribute('aria-expanded') !== 'true') await choice.click();
  await assistant.searchSwitch('semantic').click();
  await expect.poll(() => held.sent.at(-1).userId).toBe('another-user-token');
  expect(held.sent.at(-1).sources).toEqual(['pageindex', 'topics', 'dictionaries']);

  await assistant.researchButton('plan.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
  expect(server.bodies('start').map((body) => body.userId)).toEqual(['another-user-token']);
});

test('what the previous user had not sent yet is never sent as the next one', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  const held = await holdFirstSave(context);
  await assistant.askResearch(QUESTION);
  await assistant.research.getByRole('button', { name: /^Where to search/ }).click();
  // One save on its way, one queued behind it, and a Start waiting for both
  await assistant.searchSwitch('dictionaries').click();
  await assistant.searchSwitch('topics').click();
  await assistant.researchButton('plan.start').click();
  await expect.poll(() => held.sent.length).toBe(1);

  await assistant.setUserId('another-user-token');
  await expect.poll(() => server.bodies('capability').at(-1).userId).toBe('another-user-token');
  const answered = page.waitForResponse('**/api/v2/research/preferences');
  held.release();
  await (await answered).finished();
  // The page has its answer, so anything queued is sent by now: it would reach the server
  // before this save of the new user's own
  const choice = assistant.research.getByRole('button', { name: /^Where to search/ });
  if (await choice.getAttribute('aria-expanded') !== 'true') await choice.click();
  await assistant.searchSwitch('semantic').click();
  await expect.poll(() => held.sent.at(-1).sources).toEqual(['pageindex', 'topics', 'dictionaries']);
  expect(held.sent.map((body) => body.userId)).toEqual(['test-user-token', 'another-user-token']);
  expect(server.bodies('start')).toEqual([]);
});

test('a server that gives no choice of sources shows none', async ({ page, context }) => {
  const { assistant } = await setUp(page, context, { capability: { sources: undefined } });
  await assistant.askResearch(QUESTION);
  await expect(assistant.researchButton('plan.start')).toBeVisible();
  await expect(assistant.research.getByRole('button', { name: /^Where to search/ })).toHaveCount(0);
});

test('the last research of the day says so', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.after.create = 'planning';
  await assistant.askResearch(QUESTION);
  server.now('plan_ready', { runsLeft: 1 });
  await expect(assistant.research).toContainText(t('assistant.research.plan.last'));
});

test('the chip and the plan editor make their own element ids', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  await expect(assistant.researchChip).toHaveAccessibleDescription(t('assistant.research.mode.help'));
  await expect(assistant.researchChip).not.toHaveAttribute('aria-describedby', 'lc-research-help');

  await assistant.askResearch(QUESTION);
  await assistant.researchButton('plan.edit').click();
  await expect(assistant.planEditor).not.toHaveAttribute('id', 'lc-research-edit');
  await assistant.planEditor.fill('');
  await assistant.researchButton('edit.start').click();
  await expect(assistant.planEditor).toHaveAccessibleDescription(
    `${t('assistant.research.edit.error.empty')} ${t('assistant.research.edit.help')}`);
  await expect(assistant.planEditor).not.toHaveAttribute('aria-describedby', 'lc-research-edit-error');
});

/** The on-screen rectangle of a locator. */
const rect = (locator) => locator.evaluate((el) => {
  const { left, right, top, bottom, width, height } = el.getBoundingClientRect();
  return { left, right, top, bottom, width, height };
});

function expectInside(inner, outer) {
  expect(inner.left).toBeGreaterThanOrEqual(outer.left);
  expect(inner.right).toBeLessThanOrEqual(outer.right);
  expect(inner.top).toBeGreaterThanOrEqual(outer.top);
  expect(inner.bottom).toBeLessThanOrEqual(outer.bottom);
}

test.describe('the composer box', () => {
  for (const width of [320, 420, 640]) {
    for (const lang of ['en', 'he']) {
      test(`holds the text box, then the chip and Send (${lang}, ${width}px)`, async ({ page, context }) => {
        await page.setViewportSize({ width, height: 800 });
        const { assistant } = await setUp(page, context);
        if (lang === 'he') await assistant.setInterfaceLanguage('he');
        // Names change with the language, so find the parts by place
        const chip = assistant.footer.locator('.research-chip');
        const send = assistant.footer.locator('.send-btn');
        const input = assistant.footer.locator('textarea');
        await chip.click();
        await input.fill(QUESTION);

        const [box, text, chipBox, sendBox] =
          await Promise.all([assistant.composerBox, input, chip, send].map(rect));
        for (const part of [text, chipBox, sendBox]) expectInside(part, box);
        expect(chipBox.top).toBeGreaterThanOrEqual(text.bottom);
        expect(sendBox.top).toBeGreaterThanOrEqual(text.bottom);
        // One row: their middles line up
        expect(Math.abs((chipBox.top + chipBox.bottom) - (sendBox.top + sendBox.bottom))).toBeLessThanOrEqual(2);
        const [start, end] = lang === 'he' ? [sendBox, chipBox] : [chipBox, sendBox];
        expect(start.right).toBeLessThan(end.left);
        expect(start.left - box.left).toBeLessThan(16);
        expect(box.right - end.right).toBeLessThan(16);
        // Nothing wraps, spills, or gets smaller to touch
        const phone = width <= 600;
        expect(chipBox.height).toBe(phone ? 44 : 36);
        expect(sendBox.width).toBe(phone ? 44 : 40);
        expect(sendBox.height).toBe(phone ? 44 : 40);
        expect(text.height).toBeGreaterThanOrEqual(phone ? 44 : 40);
        expect(await assistant.footer.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
      });
    }
  }

  test('shows the focus ring, and its empty space focuses the text box', async ({ page, context }) => {
    const { assistant } = await setUp(page, context);
    const border = () => assistant.composerBox.evaluate((el) => getComputedStyle(el).borderTopColor);
    await assistant.input.blur();
    const resting = await border();
    await expect(assistant.input).toHaveCSS('border-top-width', '0px');
    // White, as the text box is without the feature
    await expect(assistant.composerBox).toHaveCSS('background-color', 'rgb(255, 255, 255)');

    // Between the chip and the microphone
    const box = await rect(assistant.composerBox);
    const chip = await rect(assistant.researchChip);
    const mic = await rect(assistant.micButton);
    await page.mouse.click((chip.right + mic.left) / 2, (chip.top + chip.bottom) / 2);
    await expect(assistant.input).toBeFocused();
    await expect.poll(border).not.toBe(resting);
    // A second click there keeps it
    await page.mouse.click((chip.right + mic.left) / 2, (chip.top + chip.bottom) / 2);
    await expect(assistant.input).toBeFocused();

    await page.keyboard.type('Shema');
    await page.keyboard.press('Tab');
    await expect(assistant.researchChip).toBeFocused();
    await expect.poll(border).toBe(resting);
    await page.keyboard.press('Tab');
    await expect(assistant.micButton).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(assistant.sendButton).toBeFocused();
  });

  test('grows with several lines up to three, then scrolls', async ({ page, context }) => {
    const { assistant } = await setUp(page, context);
    const before = await rect(assistant.composerBox);
    await assistant.input.fill('one\ntwo\nthree');
    await expect.poll(async () => (await rect(assistant.composerBox)).height).toBeGreaterThan(before.height);
    // All three lines show
    expect(await assistant.input.evaluate((el) => el.scrollHeight <= el.clientHeight)).toBe(true);
    const three = await rect(assistant.input);
    // Scrolled text is cut off clear of the box's border, not against it
    expect(three.top - (await rect(assistant.composerBox)).top).toBeGreaterThanOrEqual(6);
    await assistant.input.fill('one\ntwo\nthree\nfour\nfive');
    expect((await rect(assistant.input)).height).toBeCloseTo(three.height, 0);
    expect((await rect(assistant.researchChip)).top).toBeGreaterThanOrEqual((await rect(assistant.input)).bottom);
  });

  test('keeps Send, then Stop, in the box while the plan waits and the research runs', async ({ page, context }) => {
    const { assistant } = await setUp(page, context);
    await assistant.askResearch(QUESTION);
    await expect(assistant.heading('plan.title')).toBeVisible();
    await expect(assistant.input).toBeDisabled();
    await expect(assistant.researchChip).toHaveAttribute('aria-disabled', 'true');
    expectInside(await rect(assistant.sendButton), await rect(assistant.composerBox));

    await assistant.researchButton('plan.start').click();
    await expect(assistant.heading('running.title')).toBeVisible();
    await expect(assistant.input).toBeDisabled();
    const stop = await rect(assistant.stopButton());
    expectInside(stop, await rect(assistant.composerBox));
    expect(stop.top).toBeGreaterThanOrEqual((await rect(assistant.input)).bottom);
  });

  test('text being typed stays, with its focus, when the feature arrives late', async ({ page, context }) => {
    await mockChatServer(context);
    await mockResearchServer(context);
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    await context.route('**/api/v2/research/capability', async (route) => { await held; await route.fallback(); });
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();
    await assistant.input.pressSequentially('What is');
    release();
    await expect(assistant.composerBox).toBeVisible();
    await expect(assistant.input).toBeFocused();
    await page.keyboard.type(' Shabbat?');
    await expect(assistant.input).toHaveValue('What is Shabbat?');
  });

  test('is not there for someone without the feature', async ({ page, context }) => {
    await mockChatServer(context);
    const server = await mockResearchServer(context);
    server.errors.capability = { status: 404, json: { error: 'research_unavailable' } };
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();
    await expect.poll(() => server.paths()).toEqual(['capability']);

    expect(await assistant.footer.evaluate((el) => [...el.children].map((child) => child.tagName)))
      .toEqual(['TEXTAREA', 'BUTTON']);
    await expect(assistant.footer).toHaveCSS('display', 'flex');
    await expect(assistant.input).toHaveCSS('border-top-width', '1px');
  });
});
