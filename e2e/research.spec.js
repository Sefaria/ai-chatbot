/**
 * Deep research: a large question, a plan to start or change, real steps, stopping, leaving,
 * and the report. The research API is mocked with the server's contract examples.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import { AssistantPage, t } from './pages/assistantPage.js';

const QUESTION = 'How do the sources describe the evening Shema?';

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
  await expect(assistant.research.getByRole('listitem')).toHaveCount(3);
  await expect(assistant.research).toContainText('About 3–8 minutes');
  await expect(assistant.research).toContainText('2 of 3 research runs left today');
  await expect(assistant.sendButton).toBeDisabled();

  server.after.start = 'queued';
  await assistant.researchButton('plan.start').click();
  await expect(assistant.heading('queued.title')).toBeVisible();
  await expect(assistant.researchText('leave')).toBeVisible();
  await expect(assistant.researchButton('stop')).toBeVisible();

  server.now('running');
  await expect(assistant.heading('running.title')).toBeVisible();
  await expect(assistant.research).toContainText('1 source read');
  await expect(assistant.researchSteps).toHaveCount(4);
  await expect(assistant.researchSteps.nth(1)).toContainText('Reading Mishnah Berakhot 1:1');
  await expect(assistant.researchSteps.last()).toHaveAttribute('aria-current', 'step');
  await expect(assistant.researchStatus).toHaveText(t('assistant.research.announce.started'));

  // Only the events after those already seen are asked for
  server.now('running', { events: [...server.run.events, { seq: 5, type: 'check', args: {} }] });
  await expect(assistant.researchSteps.last()).toContainText(t('assistant.research.step.check'));
  expect(server.bodies('status').at(-1).after).toBeGreaterThanOrEqual(4);
  await assistant.research.getByRole('button', { name: 'All steps (5)' }).click();
  await expect(assistant.research.getByText('Searching for “evening Shema time”')).toHaveCount(1);

  server.now('done');
  await expect(assistant.report).toBeVisible();
  // It opens on its title, not its end
  await expect(assistant.report.getByRole('heading', { level: 3 })).toBeInViewport();
  await expect(assistant.researchStatus).toHaveText(t('assistant.research.announce.ready'));
  for (const section of ['short', 'findings', 'disagreements', 'sources.title', 'notfound']) {
    await expect(assistant.report.getByRole('heading', { name: t(`assistant.research.report.${section}`), exact: true })).toBeVisible();
  }
  await expect(assistant.report).toContainText('Deep research · 1 source · 3 min');
  await expect(assistant.report.locator('blockquote')).toHaveCSS('direction', 'rtl');
  await expect(assistant.report).toContainText(t('assistant.research.report.translation'));
  await expect(assistant.report).toContainText(t('assistant.research.report.notfound.note'));
  await expect(assistant.report.getByRole('link', { name: 'Mishnah Berakhot 1:1' }).first())
    .toHaveAttribute('href', 'https://www.sefaria.org/Mishnah_Berakhot.1.1');
  await assistant.report.getByRole('button', { name: 'Sources (1)' }).click();
  await expect(assistant.report).toContainText('Torat Emet 357');

  // Ordinary chat again
  await expect(assistant.input).toBeEnabled();
  await expect(assistant.researchChip).toHaveAttribute('aria-pressed', 'false');
  await assistant.ask('And the morning Shema?');
});

test('text from the model is shown as text', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  const { report } = (server.now('done'), server.run);
  server.now('done', { report: { ...report, title: '<img src=x onerror="window.injected=1">' } });
  await expect(assistant.report.getByRole('heading', { level: 3 })).toHaveText('<img src=x onerror="window.injected=1">');
  await expect(assistant.report.locator('img')).toHaveCount(0);
});

test('the plan can be edited before it starts', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  await assistant.askResearch(QUESTION);

  await assistant.researchButton('plan.edit').click();
  await expect(assistant.planEditor).toBeFocused();
  await assistant.planEditor.fill('');
  await assistant.researchButton('edit.start').click();
  await expect(assistant.researchText('edit.error.empty')).toBeVisible();
  await assistant.planEditor.fill('1\n2\n3\n4\n5\n6');
  await assistant.researchButton('edit.start').click();
  await expect(assistant.researchText('edit.error.long')).toBeVisible();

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
  const show = assistant.researchButton('partial.show');
  await show.click();
  await expect(show).toHaveAttribute('aria-expanded', 'true');
  await expect(assistant.research).toContainText(t('assistant.research.partial.stopped'));
  await expect(assistant.report).toBeVisible();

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

test('a run that reached its limit shows the partial report straight away', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  server.now('partial');
  await expect(assistant.research).toContainText(t('assistant.research.partial.limit'));
  await expect(assistant.report).toBeVisible();
});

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
  await expect(assistant.report).toBeVisible();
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
  await expect(assistant.report).toBeVisible();
  await expect(assistant.historyConversations.filter({ hasText: QUESTION }))
    .toContainText(t('assistant.research.history.ready'));
});

test('in Hebrew the steps run right to left and the report follows its own language', async ({ page, context }) => {
  const { server, assistant } = await running(page, context);
  await assistant.setInterfaceLanguage('he');
  await expect(assistant.research.getByRole('list').first()).toHaveAttribute('dir', 'rtl');
  await expect(assistant.research).toContainText('משנה ברכות א׳:א׳');

  server.now('done');
  await expect(assistant.report).toHaveAttribute('dir', 'ltr');
  server.now('done', { report: { ...server.run.report, lang: 'he' } });
  await page.reload();
  await assistant.open();
  await expect(assistant.report).toHaveAttribute('dir', 'rtl');
  await expect(assistant.report).toHaveAttribute('lang', 'he');
  await expect(assistant.report.getByRole('link', { name: 'משנה ברכות א׳:א׳' }).first()).toBeVisible();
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

  // The disabled text box hands focus to the plan's heading
  await expect(assistant.researchHeading).toBeFocused();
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
  await expect(assistant.report).toBeVisible();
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
  await expect(assistant.report).toBeVisible();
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

test('the chip and the plan editor make their own element ids', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  await expect(assistant.researchChip).toHaveAccessibleDescription(t('assistant.research.mode.help'));
  await expect(assistant.researchChip).not.toHaveAttribute('aria-describedby', 'lc-research-help');

  await assistant.askResearch(QUESTION);
  await assistant.researchButton('plan.edit').click();
  await expect(assistant.planEditor).not.toHaveAttribute('id', 'lc-research-edit');
  await assistant.planEditor.fill('');
  await assistant.researchButton('edit.start').click();
  await expect(assistant.planEditor).toHaveAccessibleDescription(t('assistant.research.edit.error.empty'));
  await expect(assistant.planEditor).not.toHaveAttribute('aria-describedby', 'lc-research-edit-error');
});
