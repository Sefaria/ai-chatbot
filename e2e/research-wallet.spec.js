/**
 * A research on the person's own AI account: offered only where the server says so, started by
 * a click that names the account, and answered by this page. The wallet and the research API
 * are both pretend (support/fakeWallet.js, support/mockResearchServer.js).
 */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { fakeWallet } from './support/fakeWallet.js';
import { mockChatServer } from './support/mockChatServer.js';
import { contract, mockResearchServer } from './support/mockResearchServer.js';
import { AssistantPage, t } from './pages/assistantPage.js';

const he = JSON.parse(readFileSync(new URL('../src/i18n/locales/he.json', import.meta.url), 'utf-8'));
const QUESTION = 'How do the sources describe the evening Shema?';
const OFFERED = { wallet: { available: true } };
const MESSAGES = [
  { role: 'system', content: 'You research a question in the library.' },
  { role: 'user', content: QUESTION }
];
const NEXT = [
  ...MESSAGES,
  { role: 'assistant', content: 'I will search.', toolCalls: [{ id: 'call_1', name: 'search', arguments: { query: 'Shema' } }] },
  { role: 'tool', toolCallId: 'call_1', name: 'search', content: 'Mishnah Berakhot 1:1' }
];
const turnOf = (seq, messages) => ({
  id: `22222222-2222-4222-8222-22222222222${seq}`,
  seq,
  conversation: 'c0ffee00c0ffee00c0ffee00c0ffee00',
  messages,
  tools: [{ name: 'search', description: 'Search the library.', inputSchema: { type: 'object' } }],
  options: { maxTokens: 64000, toolChoice: 'auto' }
});
const ANSWER = {
  message: { role: 'assistant', content: 'I will search.', toolCalls: NEXT[2].toolCalls },
  finishReason: 'toolCalls',
  model: 'claude-sonnet-5-6',
  usage: { inputTokens: 1200, outputTokens: 40, cachedInputTokens: 0 }
};

async function setUp(page, context, { capability = OFFERED, wallet = {}, lang } = {}) {
  const pretend = await fakeWallet(page, wallet);
  await mockChatServer(context);
  const server = await mockResearchServer(context, { capability });
  server.after.start = 'running_wallet';
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  await assistant.askResearch(QUESTION);
  if (lang) await assistant.setInterfaceLanguage(lang);
  else await expect(assistant.researchButton('plan.start')).toBeVisible();
  return { server, assistant, wallet: pretend };
}

/** Started on the account, with the first turn at the wallet. */
async function answering(page, context, options) {
  const set = await setUp(page, context, options);
  set.server.turn = turnOf(1, MESSAGES);
  await set.assistant.ownAccountButton('Claude').click();
  await expect.poll(async () => (await set.wallet.chats()).length).toBe(1);
  return set;
}

for (const [who, capability] of [['anyone but staff', {}], ['staff with no wallet worker', { wallet: { available: false } }]]) {
  test(`a start on one's own account is not offered to ${who}`, async ({ page, context }) => {
    const { assistant, wallet, server } = await setUp(page, context, { capability });
    await expect(assistant.research.getByText(t('assistant.research.wallet.terms'))).toHaveCount(0);
    await expect(assistant.ownAccountButton('Claude')).toHaveCount(0);
    expect(await wallet.calls()).toEqual([]);
    await assistant.researchButton('plan.start').click();
    await expect.poll(() => server.bodies('start').length).toBe(1);
    expect(server.bodies('start')[0]).not.toHaveProperty('provider');
  });
}

test('the button names the account that will pay, before any start', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  await expect(assistant.ownAccountButton('Claude')).toBeVisible();
  await expect(assistant.walletText('pays')).toBeVisible();
  // The ordinary start is still there
  await expect(assistant.researchButton('plan.start')).toBeVisible();
});

test('the terms line is read with the button', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  await expect(assistant.research.getByText(t('assistant.research.wallet.terms'))).toBeVisible();
  await expect(assistant.ownAccountButton('Claude')).toHaveAccessibleDescription(
    new RegExp("goes against Anthropic's terms .* An API key does not have this problem")
  );
});

test('nothing before the click: the wallet is only asked which account, and nothing starts', async ({ page, context }) => {
  const { assistant, wallet, server } = await setUp(page, context);
  server.turn = turnOf(1, MESSAGES);
  await expect(assistant.ownAccountButton('Claude')).toBeVisible();
  expect(await wallet.methods()).toEqual(['status']);
  expect(server.paths()).not.toContain('start');
  expect(server.paths()).not.toContain('turn');

  await assistant.ownAccountButton('Claude').click();
  await expect.poll(async () => (await wallet.chats()).length).toBe(1);
  const connect = (await wallet.calls()).find((call) => call.method === 'connect');
  expect(connect.clicked).not.toBe(false);
  expect(server.bodies('start')).toEqual([expect.objectContaining({ provider: 'wallet', account: 'Claude' })]);
});

test('an account not yet connected is connected on a click and named before it is used', async ({ page, context }) => {
  const { assistant, wallet, server } = await setUp(page, context, { wallet: { connected: false } });
  const connect = assistant.researchButton('wallet.connect');
  await connect.focus();
  await page.keyboard.press('Enter');
  await expect(assistant.ownAccountButton('Claude')).toBeFocused();
  expect(server.paths()).not.toContain('start');
  expect(await wallet.methods()).toEqual(['status', 'connect']);
  await page.keyboard.press('Enter');
  await expect.poll(() => server.bodies('start').length).toBe(1);
});

test('an account that changed since it was named does not start', async ({ page, context }) => {
  const { assistant, wallet, server } = await setUp(page, context);
  await expect(assistant.ownAccountButton('Claude')).toBeVisible();
  await wallet.set({ providerName: 'ChatGPT' });
  await assistant.ownAccountButton('Claude').click();
  await expect(assistant.walletText('changed', 'ChatGPT')).toBeVisible();
  expect(server.paths()).not.toContain('start');
});

test('the model turns are answered in order, and the page never adds the answer itself', async ({ page, context }) => {
  const { assistant, wallet, server } = await answering(page, context);
  await expect(assistant.walletText('waiting')).toBeVisible();
  await expect(assistant.walletText('keepopen')).toBeVisible();
  await expect(assistant.researchText('leave')).toHaveCount(0);
  const [chat] = await wallet.chats();
  expect(chat.params).toEqual({ messages: MESSAGES, tools: turnOf(1, MESSAGES).tools, options: turnOf(1, MESSAGES).options });

  await wallet.answer(ANSWER);
  await expect.poll(() => server.bodies('turn/answer').length).toBe(1);
  const [sent] = server.bodies('turn/answer');
  expect(sent.turn).toBe(turnOf(1, MESSAGES).id);
  expect(sent.response).toEqual({
    message: { content: 'I will search.', toolCalls: NEXT[2].toolCalls },
    finishReason: 'toolCalls',
    model: 'claude-sonnet-5-6',
    provider: 'Claude',
    usage: ANSWER.usage
  });

  server.turn = turnOf(2, NEXT);
  await expect.poll(async () => (await wallet.chats()).length).toBe(2);
  expect((await wallet.chats())[1].params.messages).toEqual(NEXT);
  const asked = server.bodies('turn').at(-1);
  expect(asked).toMatchObject({ clientId: sent.clientId, conversation: turnOf(1, MESSAGES).conversation });
  expect([MESSAGES.length, NEXT.length]).toContain(asked.have);
});

test('the research goes on while the person is in another chat', async ({ page, context }) => {
  const { assistant, wallet, server } = await answering(page, context);
  await assistant.startNewChat();
  await expect(assistant.research).toHaveCount(0);
  await wallet.answer(ANSWER);
  await expect.poll(() => server.bodies('turn/answer').length).toBe(1);
  server.turn = turnOf(2, NEXT);
  await expect.poll(async () => (await wallet.chats()).length).toBe(2);
});

test('after a reload the same tab picks the run up again, from its first message', async ({ page, context }) => {
  const { wallet, server, assistant } = await answering(page, context);
  const { clientId } = server.bodies('turn')[0];
  const asked = server.bodies('turn').length;
  await page.reload();
  await assistant.open();
  await expect.poll(async () => (await wallet.chats()).length).toBe(1);
  expect(server.bodies('turn')[asked]).toEqual(expect.objectContaining({ clientId, conversation: '', have: 0 }));
  expect((await wallet.chats())[0].params.messages).toEqual(MESSAGES);
});

for (const locks of [true, false]) {
  test(`a second tab with the same stored id is another page to the server, ${locks ? 'with' : 'without'} web locks`, async ({ page, context }) => {
    if (!locks) await context.addInitScript(() => Object.defineProperty(Navigator.prototype, 'locks', { get: () => undefined }));
    const { wallet, server } = await answering(page, context);
    const { clientId } = server.bodies('turn')[0];
    // As the browser's Duplicate tab: a window opened by the page starts with its sessionStorage
    const [copy] = await Promise.all([
      context.waitForEvent('page'),
      page.evaluate(() => { window.open('about:blank'); })
    ]);
    const second = await fakeWallet(copy);
    server.errors.turn = { status: 409, json: { error: 'held_elsewhere' } };
    const asked = server.bodies('turn').length;
    await copy.goto(page.url());
    await new AssistantPage(copy).open();
    await expect.poll(() => server.bodies('turn').length).toBeGreaterThan(asked);
    expect(server.bodies('turn')[asked].clientId).not.toBe(clientId);
    expect(await second.chats()).toEqual([]);
    expect(await wallet.chats()).toHaveLength(1);
  });
}

test('after a reload with the panel closed the run is still answered', async ({ page, context }) => {
  const { wallet, server, assistant } = await answering(page, context);
  const { clientId } = server.bodies('turn')[0];
  await assistant.close();
  await page.reload();
  await expect.poll(async () => (await wallet.chats()).length).toBe(1);
  await expect(assistant.panel).toBeHidden();
  expect(server.bodies('turn').at(-1).clientId).toBe(clientId);
});

test('while the model answers the page says it is still there, and drops a call that is over', async ({ page, context }) => {
  // The time runs as usual, and can be moved on
  await page.clock.install();
  const { wallet, server } = await answering(page, context);
  const { clientId } = server.bodies('turn')[0];
  await page.clock.runFor(11_000);
  await expect.poll(() => server.bodies('turn/alive').length).toBeGreaterThan(0);
  expect(server.bodies('turn/alive')[0]).toEqual(expect.objectContaining({ clientId }));
  expect((await wallet.chats())[0].aborted).toBe(false);

  // The server now waits on another turn
  server.turn = turnOf(2, NEXT);
  await page.clock.runFor(11_000);
  await expect.poll(async () => (await wallet.chats())[0].aborted).toBe(true);
  expect(server.bodies('turn/answer')).toEqual([]);
});

test('a locked wallet keeps the turn and waits for a click', async ({ page, context }) => {
  const { assistant, wallet, server } = await setUp(page, context);
  server.turn = turnOf(1, MESSAGES);
  // Locked between the start and the first model call
  server.after.start = 'queued';
  await assistant.ownAccountButton('Claude').click();
  await expect.poll(() => server.bodies('start').length).toBe(1);
  await wallet.set({ locked: true });
  server.now('running_wallet');
  await expect(assistant.walletText('locked')).toBeVisible();
  await expect(assistant.researchStatus).toHaveText(t('assistant.research.announce.locked'));
  expect(server.bodies('turn/answer')).toEqual([]);

  await assistant.researchButton('wallet.unlock').click();
  await expect(assistant.walletText('waiting')).toBeVisible();
  await wallet.answer(ANSWER);
  await expect.poll(() => server.bodies('turn/answer').length).toBe(1);
});

test('an error of the account is sent to the server, and a changed account gets nothing', async ({ page, context }) => {
  const { wallet, server } = await answering(page, context);
  await wallet.fail({ code: 'site_daily_limit', status: 429 });
  await expect.poll(() => server.bodies('turn/answer').length).toBe(1);
  expect(server.bodies('turn/answer')[0].error).toEqual({ code: 'site_daily_limit', status: 429 });

  await wallet.set({ providerName: 'ChatGPT' });
  server.turn = turnOf(2, NEXT);
  await expect.poll(() => server.bodies('turn/answer').length).toBe(2);
  expect(server.bodies('turn/answer')[1].error).toEqual({ code: 'account_changed' });
  expect(await wallet.chats()).toHaveLength(1);
});

test('stopping the research calls off the model call', async ({ page, context }) => {
  const { assistant, wallet, server } = await answering(page, context);
  server.after.stop = ['stopping', { provider: 'wallet', account: 'Claude', relay: null }];
  await assistant.stopButton().click();
  await expect.poll(async () => (await wallet.chats())[0].aborted).toBe(true);
  expect(server.bodies('turn/answer')).toEqual([]);
});

for (const reason of ['page_gone', 'wallet_limit', 'wallet_error']) {
  test(`a report cut short says why: ${reason}`, async ({ page, context }) => {
    const { assistant, server } = await setUp(page, context);
    const { report } = contract('partial');
    server.after.start = ['partial', { provider: 'wallet', account: 'Claude', relay: null, stopReason: reason, report }];
    await assistant.ownAccountButton('Claude').click();
    await expect(assistant.research.getByText(t(`assistant.research.partial.${reason}`))).toBeVisible();
  });
}

test('in Hebrew the account and the terms are said right to left', async ({ page, context }) => {
  const { assistant } = await setUp(page, context, { lang: 'he' });
  const button = assistant.research.getByRole('button', {
    name: he['assistant.research.wallet.start'].replace('{account}', 'Claude')
  });
  await expect(button).toBeVisible();
  const terms = assistant.research.getByText(he['assistant.research.wallet.terms']);
  await expect(terms).toBeVisible();
  expect(await terms.evaluate((el) => getComputedStyle(el).direction)).toBe('rtl');
});
