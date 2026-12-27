/**
 * The floating "Scroll to latest message" button: shown over the end of the chat while the
 * reader is more than 100px away from the latest message.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { getFreeAnswerLimit } from './support/freeAnswerLimit.js';
import { streamAnswerSlowly } from './support/streamAnswer.js';
import { AssistantPage } from './pages/assistantPage.js';

async function opened(page, context, { loggedIn = true, ...options } = {}) {
  await mockChatServer(context, { longAnswers: true, ...options });
  const assistant = new AssistantPage(page);
  await (loggedIn ? assistant.logIn() : assistant.goto());
  await assistant.open();
  return assistant;
}

const box = (locator) => locator.boundingBox();
const bottomOf = ({ y, height }) => y + height;

test('shows only while more than 100px from the end', async ({ page, context }) => {
  const assistant = await opened(page, context);
  await assistant.ask('First question');

  await assistant.scrollMessagesToDistanceFromEnd(140);
  await expect(assistant.scrollToBottomButton).toBeVisible();
  await assistant.scrollMessagesToDistanceFromEnd(60);
  await expect(assistant.scrollToBottomButton).toBeHidden();
});

test('is a 36px circle centred 12px above the text box', async ({ page, context }) => {
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.scrollMessagesToTop();
  await expect(assistant.scrollToBottomButton).toBeVisible();

  const button = await box(assistant.scrollToBottomButton);
  const footer = await box(assistant.inputFooter);
  expect(button.width).toBe(36);
  expect(button.height).toBe(36);
  expect(footer.y - bottomOf(button)).toBeCloseTo(12, 0);
  expect(button.x + button.width / 2).toBeCloseTo(footer.x + footer.width / 2, 0);
});

test('click goes to the latest message, hides the button and keeps keyboard focus', async ({ page, context }) => {
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.scrollMessagesToTop();

  await assistant.scrollToBottomButton.click();
  await expect.poll(() => assistant.isScrolledToEnd()).toBe(true);
  await expect(assistant.scrollToBottomButton).toBeHidden();
  await expect(assistant.textBox).toBeFocused();
});

test('sending a question from further up hides it', async ({ page, context }) => {
  const assistant = await opened(page, context);
  await streamAnswerSlowly(page, { paragraphs: 1, intervalMs: 3000 });
  await assistant.ask('First question');
  await page.reload(); // from here answers come slowly, so the end is the new question
  await assistant.open();
  await assistant.scrollMessagesToTop();
  await expect(assistant.scrollToBottomButton).toBeVisible();

  await assistant.send('Second question');
  await expect(assistant.scrollToBottomButton).toBeHidden();
  await expect(assistant.userMessages.last()).toBeInViewport();
});

test('goes away when a new chat empties the list', async ({ page, context }) => {
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.scrollMessagesToTop();
  await expect(assistant.scrollToBottomButton).toBeVisible();

  await assistant.startNewChat();
  await expect(assistant.userMessages).toHaveCount(0);
  await expect(assistant.scrollToBottomButton).toBeHidden();
});

test('sits above the personalization toast', async ({ page, context }) => {
  const assistant = await opened(page, context, { personalization: { noticeOnAnswers: [1] } });
  await assistant.ask('First question');
  await expect(assistant.toast).toBeVisible();
  await assistant.scrollMessagesToTop();
  await expect(assistant.scrollToBottomButton).toBeVisible();

  await expect.poll(async () =>
    Math.round((await box(assistant.toast)).y - bottomOf(await box(assistant.scrollToBottomButton)))
  ).toBe(12);
});

test('works above the login prompt that replaces the text box', async ({ page, context }) => {
  const assistant = await opened(page, context, { loggedIn: false });
  for (let i = 1; i <= getFreeAnswerLimit(); i += 1) await assistant.ask(`Question ${i}`);
  await expect(assistant.loginPrompt).toBeVisible();
  await assistant.waitForLoginPromptSettled();
  await assistant.scrollMessagesToTop();

  const button = await box(assistant.scrollToBottomButton);
  expect((await box(assistant.loginPrompt)).y - bottomOf(button)).toBeCloseTo(12, 0);
  await assistant.scrollToBottomButton.click();
  await expect.poll(() => assistant.isScrolledToEnd()).toBe(true);
});

test('works on a phone without moving focus to the text box', async ({ page, context }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.scrollMessagesToTop();

  await assistant.scrollToBottomButton.click();
  await expect.poll(() => assistant.isScrolledToEnd()).toBe(true);
  await expect(assistant.scrollToBottomButton).toBeHidden();
  await expect(assistant.textBox).not.toBeFocused();
});

test.describe('while an answer streams', () => {
  test('appears as the answer grows past the visible part, with no scrolling', async ({ page, context }) => {
    await streamAnswerSlowly(page);
    const assistant = await opened(page, context);
    await assistant.send('First question');
    await expect(assistant.scrollToBottomButton).toBeVisible({ timeout: 10_000 });
  });

  test('after a click the chat follows the answer to its end', async ({ page, context }) => {
    await streamAnswerSlowly(page);
    const assistant = await opened(page, context);
    await assistant.send('First question');
    await assistant.scrollToBottomButton.click({ timeout: 10_000 });

    const end = assistant.messageList.getByText('End of streamed answer.');
    await expect(end).toBeInViewport({ timeout: 15_000 });
    await expect(assistant.sendButton).toBeVisible();
    await expect.poll(() => assistant.isScrolledToEnd()).toBe(true);
    await expect(assistant.scrollToBottomButton).toBeHidden();
  });

  for (const [how, scrollUp] of [
    ['the wheel', (assistant) => assistant.wheelMessages(-400)],
    ['the scrollbar or keyboard', (assistant) => assistant.scrollMessagesToTop()],
  ]) {
    test(`scrolling up with ${how} stops following`, async ({ page, context }) => {
      await streamAnswerSlowly(page, { paragraphs: 60 });
      const assistant = await opened(page, context);
      await assistant.send('First question');
      await assistant.scrollToBottomButton.click({ timeout: 10_000 });
      await expect(assistant.scrollToBottomButton).toBeHidden();

      await scrollUp(assistant);
      await expect(assistant.scrollToBottomButton).toBeVisible();
      await page.waitForTimeout(300); // let the wheel's own glide finish
      const top = await assistant.messagesScrollTop();
      await page.waitForTimeout(800); // the answer keeps growing meanwhile
      expect(await assistant.messagesScrollTop()).toBe(top);
      await expect(assistant.scrollToBottomButton).toBeVisible();
    });
  }
});
