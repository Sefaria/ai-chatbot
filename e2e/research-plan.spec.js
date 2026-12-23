/**
 * The plan of a deep research: reading it, opening its steps, changing it, waiting for it, and
 * the choice of the model that leads it. The plans are the two examples of the design.
 */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import { AssistantPage, t } from './pages/assistantPage.js';

const json = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf-8'));
const PLANS = json('./support/depthPlans.json');
const he = json('../src/i18n/locales/he.json');
const MODELS = ['claude-opus-5-6', 'claude-sonnet-5-6'];
const WITH_MODELS = { models: MODELS, model: MODELS[0] };

const titleOf = (step) => step.split('\n')[0];
const pointsOf = (step) => step.split('\n').slice(1).map((line) => line.slice(2));

async function setUp(page, context, { lang = 'en', changes = PLANS[lang], capability } = {}) {
  await mockChatServer(context);
  const server = await mockResearchServer(context, { capability });
  if (changes) server.after.create = ['plan_ready', changes];
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  await assistant.askResearch('What is radical in the Guide for the Perplexed?');
  return { server, assistant };
}

const stepButton = (assistant, step) => assistant.research.getByRole('button', { name: titleOf(step), exact: true });
const reportBox = (assistant) => assistant.research.getByRole('textbox', { name: t('assistant.research.plan.report') });
const sideways = (locator) => locator.evaluate((el) => {
  const scroller = el.closest('.lc-chatbot-messages') ?? el;
  return Math.max(el.scrollWidth - el.clientWidth, scroller.scrollWidth - scroller.clientWidth);
});

test('the plan is read as numbered steps, the first one open, and what the report will hold', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  const [first, second] = PLANS.en.plan;
  await expect(assistant.researchHeading).toContainText(PLANS.en.title);
  for (const step of PLANS.en.plan) await expect(stepButton(assistant, step)).toBeVisible();
  await expect(stepButton(assistant, first)).toHaveAttribute('aria-expanded', 'true');
  await expect(stepButton(assistant, second)).toHaveAttribute('aria-expanded', 'false');
  await expect(assistant.research.getByText(pointsOf(first)[0])).toBeVisible();
  await expect(assistant.research.getByText(pointsOf(second)[0])).toHaveCount(0);
  await expect(assistant.research.getByRole('heading', { name: t('assistant.research.plan.report') })).toBeVisible();
  await expect(assistant.research.getByText(PLANS.en.planReport.split('\n')[0])).toBeVisible();
  await expect(assistant.research).toContainText('About 3 to 8 minutes');
  // Start is the main thing: the one filled button, on a row of its own above the others
  // Tried again while the chat is still scrolling: the two boxes are not measured at once
  await expect(async () => {
    const [start, edit] = await Promise.all(['plan.start', 'plan.edit'].map((key) => assistant.researchButton(key).boundingBox()));
    expect(start.width).toBeGreaterThan(edit.width * 2);
    expect(start.y + start.height).toBeLessThanOrEqual(edit.y);
  }).toPass();
});

test('a step opens on a press, and one control opens or closes all', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  const [first, second] = PLANS.en.plan;
  await stepButton(assistant, second).click();
  await expect(assistant.research.getByText(pointsOf(second)[0])).toBeVisible();
  await expect(assistant.research.getByText(pointsOf(first)[0])).toBeVisible();

  await assistant.researchButton('plan.open_all').click();
  for (const step of PLANS.en.plan) await expect(stepButton(assistant, step)).toHaveAttribute('aria-expanded', 'true');
  await assistant.researchButton('plan.close_all').click();
  for (const step of PLANS.en.plan) await expect(stepButton(assistant, step)).toHaveAttribute('aria-expanded', 'false');
  await expect(assistant.researchButton('plan.open_all')).toBeFocused();
});

test('an old plan of short lines reads as before, with nothing to open', async ({ page, context }) => {
  // A run from before plans had questions or a line on the report
  const old = { plan: ['The Mishnah', 'The Talmud', 'The codes'], planReport: undefined };
  const { assistant } = await setUp(page, context, { changes: old });
  await expect(assistant.research.getByRole('listitem')).toHaveCount(3);
  await expect(assistant.research.locator('.steps [aria-expanded]')).toHaveCount(0);
  await expect(assistant.researchButton('plan.open_all')).toHaveCount(0);
  await expect(assistant.research.getByRole('heading', { name: t('assistant.research.plan.report') })).toHaveCount(0);
  // A server that has no plan_report is not sent one
  await assistant.researchButton('plan.edit').click();
  await expect(reportBox(assistant)).toHaveCount(0);
});

test('steps and questions are edited as lines, and sent as one string a step', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  await assistant.researchButton('plan.edit').click();
  await expect(assistant.planEditor).toHaveValue(PLANS.en.plan.join('\n\n'));
  await expect(assistant.planEditor).toHaveAccessibleDescription(t('assistant.research.edit.help'));
  await expect(reportBox(assistant)).toHaveValue(PLANS.en.planReport);

  await assistant.planEditor.fill('The letter\n- Whom is it for?\n-  What is hidden?\n\nThe commentators');
  await reportBox(assistant).fill('a comparison of views');
  await assistant.researchButton('edit.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
  expect(server.bodies('start')[0]).toMatchObject({
    plan: ['The letter\n- Whom is it for?\n- What is hidden?', 'The commentators'], plan_report: 'a comparison of views'
  });
  // Wherever a plan line is shown, it is the title alone
  await assistant.research.getByRole('button', { name: t('assistant.research.plan.show'), exact: true }).click();
});

test('a plan that was opened for editing and left as it was starts without it', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  await assistant.researchButton('plan.edit').click();
  await assistant.researchButton('edit.start').click();
  await expect(assistant.heading('running.title')).toBeVisible();
  expect(Object.keys(server.bodies('start')[0])).toEqual(['userId']);
});

test('a running research words its plan by the titles alone', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  server.after.start = ['running', PLANS.en];
  await assistant.researchButton('plan.start').click();
  await assistant.research.getByRole('button', { name: t('assistant.research.plan.show'), exact: true }).click();
  await expect(assistant.research.locator('.plan-lines li')).toHaveText(PLANS.en.plan.map(titleOf));
});

test('the limits are said before sending, and nothing typed is lost on an error', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context);
  await assistant.researchButton('plan.edit').click();
  const long = `Title\n- ${'x'.repeat(760)}`;
  await assistant.planEditor.fill(`A\n${long}`);
  await expect(assistant.planEditor).toHaveAccessibleDescription(/Step 2 has 768 characters\. The most is 760\./);
  await expect(assistant.planEditor).toHaveAttribute('aria-invalid', 'true');
  await assistant.planEditor.fill('A');
  await reportBox(assistant).fill('y'.repeat(601));
  await expect(reportBox(assistant)).toHaveAccessibleDescription(/has 601 characters\. The most is 600\./);
  await assistant.researchButton('edit.start').click();
  expect(server.bodies('start')).toEqual([]);

  await reportBox(assistant).fill('kept report');
  for (const failure of [{ status: 500 }, { status: 400, json: { error: 'Invalid request' } }, { status: 429, json: { error: 'busy' } }]) {
    server.errors.start = failure;
    await assistant.researchButton('edit.start').click();
    await expect(assistant.research.locator('.research-info')).toBeVisible();
    await expect(assistant.planEditor).toHaveValue('A');
    await expect(reportBox(assistant)).toHaveValue('kept report');
  }
});

test('while the plan is made, the card says what happens', async ({ page, context }) => {
  await mockChatServer(context);
  const server = await mockResearchServer(context);
  server.after.create = 'planning';
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  await assistant.askResearch('A large question?');
  await expect(assistant.heading('planning.title')).toBeVisible();
  await expect(assistant.researchText('planning.body')).toBeVisible();
  await expect(assistant.researchText('planning.after')).toBeVisible();
});

test('by keyboard: the steps open, and focus is seen', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  // The plan's heading, not the one of the wait before it
  await expect(assistant.researchButton('plan.start')).toBeVisible();
  await expect(assistant.researchHeading).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(assistant.researchButton('plan.open_all')).toBeFocused();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Tab');
  const second = stepButton(assistant, PLANS.en.plan[1]);
  await expect(second).toBeFocused();
  await expect(second).toHaveCSS('outline-style', 'solid');
  await page.keyboard.press('Enter');
  await expect(second).toHaveAttribute('aria-expanded', 'true');
});

test('in Hebrew at 300px the plan runs right to left, with no sideways scroll, open or edited', async ({ page, context }) => {
  const { assistant } = await setUp(page, context, { lang: 'he', capability: WITH_MODELS });
  // The panel as it opens on a desktop, the narrowest it gets
  expect((await assistant.panel.boundingBox()).width).toBeLessThanOrEqual(302);
  await assistant.setInterfaceLanguage('he');
  const word = (key) => he[`assistant.research.${key}`];
  const button = (key) => assistant.research.getByRole('button', { name: word(key), exact: true });
  await expect(assistant.research.locator('.steps')).toHaveCSS('direction', 'rtl');
  await button('plan.open_all').click();
  await assistant.research.getByRole('button', { name: /Opus 5\.6/ }).click();
  expect(await sideways(assistant.research)).toBeLessThanOrEqual(0);
  await button('plan.edit').click();
  await expect(assistant.research.getByRole('textbox', { name: word('edit.label') })).toHaveCSS('direction', 'rtl');
  expect(await sideways(assistant.research)).toBeLessThanOrEqual(0);
});

test('on a phone every control of the plan is at least 44px high', async ({ page, context }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  const { assistant } = await setUp(page, context, { capability: WITH_MODELS });
  const choice = assistant.research.getByRole('button', { name: /^Where to search/ });
  await choice.click();
  const controls = assistant.research.locator('.research-plan :is(button, label)');
  for (const box of await Promise.all((await controls.all()).map((control) => control.boundingBox()))) {
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
});

test('the lead model is chosen under where to search, and kept', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context, { capability: { ...WITH_MODELS } });
  const choice = assistant.research.getByRole('button', { name: 'Where to search (4 of 4) · Opus 5.6' });
  await choice.click();
  const opus = assistant.research.getByRole('radio', { name: /^Opus 5\.6/ });
  const sonnet = assistant.research.getByRole('radio', { name: /^Sonnet 5\.6/ });
  await expect(opus).toBeChecked();
  await expect(assistant.researchText('choice.model.opus')).toBeVisible();
  await sonnet.check();
  await expect.poll(() => server.bodies('preferences').at(-1)).toMatchObject({ model: MODELS[1] });
  expect(server.bodies('preferences').at(-1).sources).toBeUndefined();

  server.errors.preferences = { status: 500 };
  await opus.click();
  await expect(assistant.researchText('choice.error')).toBeVisible();
  await expect(sonnet).toBeChecked();
});

test('a model chosen while the plan waits is the one named for this research', async ({ page, context }) => {
  const changes = { ...PLANS.en, model: MODELS[0], modelFallbackFrom: null };
  const { assistant } = await setUp(page, context, { changes, capability: { ...WITH_MODELS } });
  await assistant.research.getByRole('button', { name: 'Where to search (4 of 4) · Opus 5.6' }).click();
  await assistant.research.getByRole('radio', { name: /^Sonnet 5\.6/ }).check();
  await expect(assistant.research.getByRole('button', { name: 'Where to search (4 of 4) · Sonnet 5.6' })).toBeVisible();
  await expect(assistant.researchText('choice.model.help')).toBeVisible();
});

test('a model refused while planning is chosen but not named as the lead', async ({ page, context }) => {
  const changes = { ...PLANS.en, model: MODELS[1], modelFallbackFrom: MODELS[0] };
  const { assistant } = await setUp(page, context, { changes, capability: { ...WITH_MODELS } });
  await assistant.research.getByRole('button', { name: 'Where to search (4 of 4) · Sonnet 5.6' }).click();
  await expect(assistant.research.getByRole('radio', { name: /^Opus 5\.6/ })).toBeChecked();
  // The choice will not be used here, so the card says so instead of saying it is for this research
  await expect(assistant.research.getByText('Opus 5.6 was not available for this research.')).toBeVisible();
  await expect(assistant.researchText('choice.model.help')).toHaveCount(0);
  await assistant.research.getByRole('radio', { name: /^Sonnet 5\.6/ }).check();
  await expect(assistant.researchText('choice.model.help')).toBeVisible();
  await expect(assistant.research.getByText('was not available')).toHaveCount(0);
});

test('Start waits for a model choice still being saved', async ({ page, context }) => {
  const { server, assistant } = await setUp(page, context, { capability: { ...WITH_MODELS } });
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  let sent = 0;
  await context.route('**/api/v2/research/preferences', async (route) => {
    sent += 1;
    await held;
    return route.fulfill({ json: { model: route.request().postDataJSON().model } });
  });
  await assistant.research.getByRole('button', { name: /^Where to search/ }).click();
  await assistant.research.getByRole('radio', { name: /^Sonnet 5\.6/ }).check();
  await assistant.researchButton('plan.start').click();
  await expect.poll(() => sent).toBe(1);
  expect(server.bodies('start')).toEqual([]);
  release();
  await expect.poll(() => server.bodies('start').length).toBe(1);
});

test('with no list of models there is no choice of one', async ({ page, context }) => {
  const { assistant } = await setUp(page, context);
  await assistant.research.getByRole('button', { name: 'Where to search (4 of 4)', exact: true }).click();
  await expect(assistant.research.getByRole('radio')).toHaveCount(0);
});

for (const [run, text] of [
  [{ model: MODELS[1] }, 'Researched with Sonnet 5.6.'],
  [{ model: MODELS[1], modelFallbackFrom: MODELS[0] }, 'Opus 5.6 was not available, so Sonnet 5.6 did the research.'],
  [{}, null]
]) {
  test(`the finished card ${text ? `says: ${text}` : 'names no model when the run does not'}`, async ({ page, context }) => {
    const { server, assistant } = await setUp(page, context);
    server.after.start = ['done', run];
    await assistant.researchButton('plan.start').click();
    await expect(assistant.openReportButton).toBeVisible();
    if (text) await expect(assistant.research.getByText(text)).toBeVisible();
    else await expect(assistant.research).not.toContainText('Researched with');
  });
}
