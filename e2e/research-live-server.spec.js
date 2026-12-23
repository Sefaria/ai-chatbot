/**
 * Deep research against the real Django server and worker, on Postgres, with a scripted
 * model and no outside service (server/research/tests/live_server.py).
 *
 * Postgres comes from DB_HOST, DB_PORT, DB_USER and DB_PASSWORD (default 127.0.0.1:55442,
 * test/test); the test makes and drops a database of its own. Without Postgres or the
 * server's Python packages it is skipped, unless RESEARCH_LIVE=required (CI).
 */
import { test, expect } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { fileURLToPath } from 'node:url';
import { AssistantPage, t } from './pages/assistantPage.js';

const SERVER_DIR = fileURLToPath(new URL('../server/', import.meta.url));
const PYTHON = existsSync(`${SERVER_DIR}venv/bin/python`) ? `${SERVER_DIR}venv/bin/python` : 'python3';
const ENV = {
  ...process.env,
  DB_HOST: process.env.DB_HOST ?? '127.0.0.1',
  DB_PORT: process.env.DB_PORT ?? '55442',
  DB_USER: process.env.DB_USER ?? 'test',
  DB_PASSWORD: process.env.DB_PASSWORD ?? 'test',
  DB_NAME: `research_live_${process.pid}`,
  PYTHONUNBUFFERED: '1'
};
const NO_POSTGRES = 3;
const QUESTION = 'How do the sources describe the evening Shema?';

const python = (...args) =>
  spawnSync(PYTHON, ['-m', 'research.tests.live_server', ...args], { cwd: SERVER_DIR, env: ENV, encoding: 'utf-8' });

const freePort = () => new Promise((resolve) => {
  const probe = createServer().listen(0, '127.0.0.1', () => {
    const { port } = probe.address();
    probe.close(() => resolve(port));
  });
});

test.describe.configure({ mode: 'serial' });

let token;
let port;
let missing = '';
let processes = [];
let log = '';

test.beforeAll(async () => {
  test.setTimeout(120_000); // migrations, then two processes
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
  if (created.status !== 0) throw new Error(`Live server setup failed:\n${created.stderr}`);
  token = created.stdout.trim().split('\n').at(-1);
  port = await freePort();
  processes = [['serve', String(port)], ['worker']].map((args) => {
    const child = spawn(PYTHON, ['-m', 'research.tests.live_server', ...args], { cwd: SERVER_DIR, env: ENV });
    for (const stream of [child.stdout, child.stderr]) stream.on('data', (chunk) => (log += chunk));
    return child;
  });
  // Both are up once the server says a worker is there
  await expect.poll(async () => {
    try {
      const response = await fetch(`http://127.0.0.1:${port}/api/v2/research/capability`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ userId: token })
      });
      return (await response.json()).available;
    } catch {
      return false;
    }
  }, { timeout: 60_000, message: 'live server and worker' }).toBe(true);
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

async function planAndStart(assistant) {
  await assistant.askResearch(QUESTION);
  await expect(assistant.heading('plan.title')).toBeVisible();
  await expect(assistant.research).toContainText('How late it may be said');
  await assistant.researchButton('plan.start').click();
}

test('ask, plan, start, steps, report, reload and history', async ({ page }) => {
  const assistant = await openAssistant(page);
  await planAndStart(assistant);

  await expect(assistant.heading('running.title')).toBeVisible();
  await expect(assistant.research).toContainText('Reading Berakhot 2a');
  await expect(assistant.research.getByRole('link', { name: 'Berakhot 2a' }).first()).toBeVisible();

  await expect(assistant.openReportButton).toBeVisible({ timeout: 20_000 });
  await assistant.readReport();
  await expect(assistant.report).toContainText('The time for the evening Shema');
  await expect(assistant.report).toContainText('מאימתי קורין את שמע בערבין');

  await page.reload();
  await assistant.open();
  await assistant.readReport();
  await expect(assistant.report).toContainText('The time for the evening Shema');

  // A browser that kept nothing: the conversation comes from the server
  await page.evaluate(() => localStorage.clear());
  await page.reload();
  await assistant.open();
  await expect(assistant.report).toHaveCount(0);
  await assistant.openHistory();
  const row = assistant.historyConversations.filter({ hasText: QUESTION });
  await expect(row).toContainText(t('assistant.research.history.ready'));
  await row.click();
  await assistant.readReport();
  await expect(assistant.report).toContainText('The time for the evening Shema');
});

test('a running research is picked up again, and stops with what was found', async ({ page }) => {
  const assistant = await openAssistant(page);
  await planAndStart(assistant);
  await expect(assistant.research).toContainText('Reading Berakhot 2a');

  await page.evaluate(() => localStorage.clear());
  await page.reload();
  await assistant.open();
  await assistant.openHistory();
  const row = assistant.historyConversations.filter({ hasText: t('assistant.research.history.running') });
  await row.click();
  await expect(assistant.heading('running.title')).toBeVisible();

  await assistant.researchButton('stop').click();
  await expect(assistant.heading('stopped.title')).toBeVisible();
  await assistant.researchButton('partial.show').click();
  await expect(assistant.report).toContainText('more than one view of the latest time');
});
