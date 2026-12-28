/**
 * A research on the person's own AI account against the real Django server and both workers, on
 * Postgres, with a pretend wallet (support/fakeWallet.js) and no outside service
 * (server/research/tests/live_server.py). The test answers the wallet's model calls with the
 * steps of the server's script.
 *
 * Postgres and RESEARCH_LIVE are as in research-live-server.spec.js.
 */
import { test, expect } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { fileURLToPath } from 'node:url';
import { fakeWallet } from './support/fakeWallet.js';
import { AssistantPage, t } from './pages/assistantPage.js';

const SERVER_DIR = fileURLToPath(new URL('../server/', import.meta.url));
const PYTHON = existsSync(`${SERVER_DIR}venv/bin/python`) ? `${SERVER_DIR}venv/bin/python` : 'python3';
// Longer than the 10 s between two words of a page that waits for its model
const PAGE_WAIT_SECONDS = 20;
const ENV = {
  ...process.env,
  DB_HOST: process.env.DB_HOST ?? '127.0.0.1',
  DB_PORT: process.env.DB_PORT ?? '55442',
  DB_USER: process.env.DB_USER ?? 'test',
  DB_PASSWORD: process.env.DB_PASSWORD ?? 'test',
  DB_NAME: `research_wallet_live_${process.pid}`,
  LIVE_PAGE_WAIT_SECONDS: String(PAGE_WAIT_SECONDS),
  PYTHONUNBUFFERED: '1'
};
const NO_POSTGRES = 3;
const QUESTION = 'How do the sources describe the evening Shema?';

const python = (...args) =>
  spawnSync(PYTHON, ['-m', 'research.tests.live_server', ...args], { cwd: SERVER_DIR, env: ENV, encoding: 'utf-8' });
const lastLine = (result) => {
  if (result.status !== 0) throw new Error(`live_server failed:\n${result.stderr}`);
  return result.stdout.trim().split('\n').at(-1);
};
// What the database holds: { turns, runs: [{ provider, status, stop_reason, sources_read }] }
const state = () => JSON.parse(lastLine(python('state')));

const freePort = () => new Promise((resolve) => {
  const probe = createServer().listen(0, '127.0.0.1', () => {
    const { port } = probe.address();
    probe.close(() => resolve(port));
  });
});

test.describe.configure({ mode: 'serial' });

let token;
let port;
let steps;
let missing = '';
let processes = [];
let log = '';

test.beforeAll(async () => {
  test.setTimeout(120_000); // migrations, then three processes
  const created = python('create');
  const noPackages = !!created.error || /ModuleNotFoundError/.test(created.stderr);
  if (created.status === NO_POSTGRES || noPackages) {
    missing = noPackages
      ? `the server's Python packages are not installed (${PYTHON})`
      : `no Postgres at ${ENV.DB_HOST}:${ENV.DB_PORT}`;
    if (process.env.RESEARCH_LIVE === 'required') throw new Error(`Live research test: ${missing}`);
    console.warn(`Live research test skipped: ${missing}`);
    return;
  }
  token = lastLine(created);
  steps = JSON.parse(lastLine(python('script')));
  port = await freePort();
  processes = [['serve', String(port)], ['worker'], ['wallet-worker']].map((args) => {
    const child = spawn(PYTHON, ['-m', 'research.tests.live_server', ...args], { cwd: SERVER_DIR, env: ENV });
    for (const stream of [child.stdout, child.stderr]) stream.on('data', (chunk) => (log += chunk));
    return child;
  });
  // All are up once the server says both kinds of worker are there
  await expect.poll(async () => {
    try {
      const response = await fetch(`http://127.0.0.1:${port}/api/v2/research/capability`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ userId: token })
      });
      const capability = await response.json();
      return capability.available && capability.wallet?.available;
    } catch {
      return false;
    }
  }, { timeout: 60_000, message: 'live server and both workers' }).toBe(true);
});

test.afterAll(async () => {
  await Promise.all(processes.map((child) => new Promise((resolve) => {
    if (child.exitCode !== null) return resolve();
    child.once('exit', resolve);
    child.kill('SIGTERM');
  })));
  if (token) python('drop');
});

test.beforeEach(async ({ context }) => {
  test.skip(!!missing, `Live research test skipped: ${missing}`);
  // The widget calls /api on the page's own origin: send it to the live server
  await context.route('**/api/**', (route) => {
    const url = new URL(route.request().url());
    url.port = String(port);
    url.hostname = '127.0.0.1';
    return route.continue({ url: url.href });
  });
});

test.afterEach(async ({}, testInfo) => {
  if (testInfo.status !== testInfo.expectedStatus) await testInfo.attach('server log', { body: log });
});

async function openAssistant(page) {
  const assistant = new AssistantPage(page);
  await assistant.logIn({ token });
  await assistant.open();
  return assistant;
}

/** A planned research, started on the pretend account. */
async function startOwn(page) {
  const wallet = await fakeWallet(page);
  const assistant = await openAssistant(page);
  await assistant.askResearch(QUESTION);
  await expect(assistant.heading('plan.title')).toBeVisible();
  await assistant.ownAccountButton('Claude').click();
  return { assistant, wallet };
}

/** Answer the model calls `from` to `to` (not `to`) with the script's steps. */
async function answer(wallet, from = 0, to = steps.length) {
  for (let number = from; number < to; number += 1) {
    await expect.poll(async () => (await wallet.chats()).length, { timeout: 20_000 }).toBe(number + 1);
    const { tool, input } = steps[number];
    await wallet.answer({
      message: { role: 'assistant', content: '', toolCalls: [{ id: `call_${number}`, name: tool, arguments: input }] },
      finishReason: 'toolCalls',
      model: 'claude-sonnet-5-6',
      usage: { inputTokens: 1000, outputTokens: 100, cachedInputTokens: 0 }
    });
  }
}

async function expectReport(assistant) {
  await expect(assistant.openReportButton).toBeVisible({ timeout: 20_000 });
  await assistant.readReport();
  await expect(assistant.report).toContainText('The time for the evening Shema');
  await expect(assistant.report).toContainText('מאימתי קורין את שמע בערבין');
}

test('from Start to a finished report, with no turn left', async ({ page }) => {
  const { assistant, wallet } = await startOwn(page);
  await answer(wallet);
  await expectReport(assistant);

  // What the server answered a tool with went to the account with the next turn
  const last = (await wallet.chats()).at(-1).params.messages;
  expect(last.filter((message) => message.role === 'tool' && message.content.startsWith('Error: '))).toEqual([]);
  expect(state()).toEqual({
    turns: 0,
    runs: [expect.objectContaining({ provider: 'wallet', status: 'done', stop_reason: '' })]
  });
});

test('a normal research starts and ends while a wallet run waits for its model', async ({ page }) => {
  const { assistant, wallet } = await startOwn(page);
  await expect.poll(async () => (await wallet.chats()).length, { timeout: 20_000 }).toBe(1);

  await assistant.startNewChat();
  await assistant.askResearch(QUESTION);
  await expect(assistant.heading('plan.title')).toBeVisible();
  await assistant.researchButton('plan.start').click();
  await expectReport(assistant);
  expect(state().runs.slice(1)).toEqual([
    expect.objectContaining({ provider: 'wallet', status: 'running' }),
    expect.objectContaining({ provider: '', status: 'done' })
  ]);

  // And the wallet run, still answered from this page, ends too
  await answer(wallet);
  await expect.poll(() => state().runs[1].status, { timeout: 20_000 }).toBe('done');
  expect(state().turns).toBe(0);
});

test('a closed tab ends the run with a partial report', async ({ page, context }) => {
  test.setTimeout(120_000); // the server waits for the page first
  const { wallet } = await startOwn(page);
  // Search, read and note, and close while the next call waits
  await answer(wallet, 0, 3);
  await expect.poll(async () => (await wallet.chats()).length, { timeout: 20_000 }).toBe(4);
  await page.close();

  await expect
    .poll(() => state().runs.at(-1), { timeout: (PAGE_WAIT_SECONDS + 30) * 1000, intervals: [2000] })
    .toEqual(expect.objectContaining({ provider: 'wallet', status: 'partial', stop_reason: 'page_gone' }));
  expect(state().turns).toBe(0);

  const again = await context.newPage();
  const assistant = await openAssistant(again);
  await expect(assistant.research.getByText(t('assistant.research.partial.page_gone'))).toBeVisible();
  await assistant.readReport();
  await expect(assistant.report).toContainText('more than one view of the latest time');
});
