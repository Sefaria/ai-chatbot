/**
 * Analytics of the personalization toast and the More options menu
 * (spec: "Personalized LA Responses: Analytics Events", Dec 2026).
 *
 * Every click is labelled with a fixed English feature_name, whatever the interface language, and the links to the
 * Library Assistant settings say which link they were (?source=) for the settings page's flow_started.
 * Chat server mocked; analytics recorded through a stub window.gtag.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { recordAnalytics, analyticsEvents } from './support/analytics.js';
import { AssistantPage } from './pages/assistantPage.js';

async function signedIn(page, context, personalization = { noticeOnAnswers: [1] }) {
  await mockChatServer(context, { personalization });
  await recordAnalytics(context);
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  return assistant;
}

const clicks = async (page) => (await analyticsEvents(page, 'assistant_click')).map((e) => e.feature_name);
const shown = async (page) => (await analyticsEvents(page, 'assistant_element_shown')).map((e) => e.feature_name);

// Links are only clicked for their event: keep the page where it is.
async function stopNavigation(page) {
  await page.evaluate(() => document.addEventListener('click', (e) => e.preventDefault(), true));
}

test('the toast sends personalization_toast_shown once, and its Close sends personalization_toast_dismiss', async ({
  page,
  context,
}) => {
  const assistant = await signedIn(page, context);
  await assistant.ask('What is a mitzvah?');
  await expect(assistant.toast).toBeVisible();
  await expect.poll(() => shown(page)).toContain('personalization_toast_shown');

  // Closing and reopening the panel in the same chat doesn't send it again
  await assistant.close();
  await assistant.open();
  await expect(assistant.toast).toBeVisible();
  expect((await shown(page)).filter((n) => n === 'personalization_toast_shown')).toHaveLength(1);

  await assistant.toast.getByRole('button').click();
  await expect(assistant.toast).toBeHidden();
  expect(await clicks(page)).toContain('personalization_toast_dismiss');
});

test("the toast's Manage sends personalization_toast_manage and links with source=personalization_toast", async ({
  page,
  context,
}) => {
  const assistant = await signedIn(page, context);
  await assistant.ask('What is a mitzvah?');
  const manage = assistant.toast.getByRole('link');
  await expect(manage).toHaveAttribute('href', /[?&]source=personalization_toast#personalization$/);
  await stopNavigation(page);
  await manage.click();
  expect(await clicks(page)).toContain('personalization_toast_manage');
});

test('the menu button and every menu item send their own English feature_name', async ({ page, context }) => {
  const assistant = await signedIn(page, context);
  await stopNavigation(page);
  const items = [
    ['personalization_menu_item', 'source=personalization_menu_item'],
    ['disable_assistant_menu_item', 'source=disable_assistant_menu_item'],
    ['feedback_menu_item', null],
    ['help_menu_item', null],
    ['hide_ask_button_menu_item', null], // last: it opens a dialog over the panel
  ];
  for (const [name, source] of items) {
    await assistant.openMenu();
    const item = assistant.host.locator(`[data-feature-name="${name}"]`);
    if (source) await expect(item).toHaveAttribute('href', new RegExp(source));
    await item.click();
  }
  const sent = await clicks(page);
  expect(sent.filter((n) => n === 'menu_button').length).toBeGreaterThanOrEqual(items.length);
  for (const [name] of items) expect(sent).toContain(name);
  // Nothing from the menu falls back to a link's or a button's own words
  expect(sent).not.toContain('Response link');
  expect(sent).not.toContain('More options');
});
