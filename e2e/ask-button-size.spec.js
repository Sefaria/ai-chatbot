/**
 * The floating "✦ Ask" button covers page text, so it's small where space is
 * tight, and can be hidden from the button itself.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { AssistantPage } from './pages/assistantPage.js';

async function setUp(page, context, viewport) {
  await page.setViewportSize(viewport);
  await mockChatServer(context);
  const assistant = new AssistantPage(page);
  await assistant.goto();
  if (await assistant.panel.isVisible()) await assistant.close();
  return assistant;
}

const DESKTOP = { width: 1280, height: 800 };

for (const [name, viewport] of [
  ['a phone', { width: 375, height: 740 }],
  ['a small, zoomed-in window', { width: 578, height: 329 }],
]) {
  test(`on ${name} the button is a 44px circle that still opens the assistant`, async ({ page, context }) => {
    const assistant = await setUp(page, context, viewport);
    const box = await assistant.trigger.boundingBox();
    expect(box.width).toBeCloseTo(44, 0);
    expect(box.height).toBeCloseTo(44, 0);
    await assistant.open();
  });
}

test('on desktop the button keeps its label', async ({ page, context }) => {
  const assistant = await setUp(page, context, DESKTOP);
  await expect(assistant.trigger.getByText('Ask', { exact: true })).toBeVisible();
});

test("a host's label still shows in full on a phone", async ({ page, context }) => {
  const assistant = await setUp(page, context, { width: 375, height: 740 });
  await page.evaluate(() => document.dispatchEvent(new CustomEvent('chatbot:launcher', {
    detail: { source: 'search_no_results', question: 'Where is this?' }
  })));
  await expect(assistant.host.getByText('Search with Library Assistant')).toBeVisible();
});

for (const [name, viewport] of [['desktop', DESKTOP], ['a small window', { width: 578, height: 329 }]]) {
  test(`the ✕ hides the button at once, and the dialog can undo it (${name})`, async ({ page, context }) => {
    const assistant = await setUp(page, context, viewport);
    await assistant.listenForLauncherVisibility();
    await expect(assistant.launcherHideButton).toHaveCSS('opacity', '0');
    await assistant.trigger.hover();
    await expect(assistant.launcherHideButton).toHaveCSS('opacity', '1');

    await assistant.launcherHideButton.click();
    await expect(assistant.trigger).toHaveCount(0);
    await expect(assistant.panel).toBeHidden();
    await expect(assistant.floatingButtonSwitch).not.toBeChecked();
    await expect(assistant.floatingButtonSwitch).toBeFocused();

    await assistant.floatingButtonSwitch.click();
    await assistant.closeFloatingButtonSetting();
    await expect(assistant.trigger).toBeVisible();
    expect(await assistant.launcherVisibilityEvents()).toEqual([true, false]);
  });
}

test('hidden with the ✕, the button stays hidden after a reload', async ({ page, context }) => {
  const assistant = await setUp(page, context, DESKTOP);
  await assistant.trigger.hover();
  await assistant.launcherHideButton.click();
  await page.keyboard.press('Escape');
  await expect(assistant.floatingButtonModal).toBeHidden();
  await page.reload();
  await expect(assistant.host).toHaveCount(1);
  if (await assistant.panel.isVisible()) await assistant.close();
  await expect(assistant.trigger).toHaveCount(0);
});
