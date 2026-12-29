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
  // Phones: focus moves to the panel shortly after opening, which could swallow the Enter that sends
  if (page.viewportSize().width <= 600) await expect(assistant.panel).toBeFocused();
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

test('is centred on the conversation, leaving out a scrollbar beside it', async ({ page, context }) => {
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.reserveScrollbarWidth(16);
  await assistant.scrollMessagesToTop();
  await expect(assistant.scrollToBottomButton).toBeVisible();

  const list = await box(assistant.messageList);
  await expect.poll(async () => {
    const button = await box(assistant.scrollToBottomButton);
    return button.x + button.width / 2;
  }).toBeCloseTo(list.x + (list.width - 16) / 2, 0);
});

test('is a 44px circle on phones', async ({ page, context }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.wheelMessages(-5000);
  await expect(assistant.scrollToBottomButton).toBeVisible();

  const button = await box(assistant.scrollToBottomButton);
  const footer = await box(assistant.inputFooter);
  expect(button.width).toBe(44);
  expect(button.height).toBe(44);
  expect(footer.y - bottomOf(button)).toBeCloseTo(12, 0);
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

for (const [where, viewport] of [
  ['on desktop', { width: 1280, height: 800 }],
  ['on a phone', { width: 390, height: 800 }],
]) {
  test(`doesn't flash when a question is sent from the end, ${where}`, async ({ page, context }) => {
    await page.setViewportSize(viewport);
    await streamAnswerSlowly(page, { paragraphs: 20, intervalMs: 20, statuses: 100 }); // 2s of thinking
    const assistant = await opened(page, context);
    await assistant.ask('First question');
    await expect(assistant.sendButton).toBeVisible();
    await expect(assistant.textBox).toBeEnabled();
    await assistant.scrollMessagesToDistanceFromEnd(0);
    await expect(assistant.scrollToBottomButton).toBeHidden();

    await assistant.watchForScrollToBottomButton();
    await assistant.send('What does the commentary say about this verse? '.repeat(7).trim());
    await expect(assistant.userMessages).toHaveCount(2);
    await page.waitForTimeout(1500); // past the scroll to the question, still thinking
    expect(await assistant.wasScrollToBottomButtonSeen()).toBe(false);
  });
}

test("holding Enter on it doesn't send the draft in the text box", async ({ page, context }) => {
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.textBox.fill('Half a quest');
  await assistant.scrollMessagesToTop();

  await assistant.scrollToBottomButton.focus();
  await page.keyboard.down('Enter');
  await expect(assistant.textBox).toBeFocused();
  await page.keyboard.down('Enter'); // held down: repeats
  await page.keyboard.up('Enter');
  await page.waitForTimeout(300);
  await expect(assistant.textBox).toHaveValue('Half a quest');
  await expect(assistant.userMessages).toHaveCount(1);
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
  await assistant.wheelMessages(-5000); // as a reader: scrolling by script doesn't stop the scroll to the question just sent

  await assistant.scrollToBottomButton.click();
  await expect.poll(() => assistant.isScrolledToEnd()).toBe(true);
  await expect(assistant.scrollToBottomButton).toBeHidden();
  await expect(assistant.textBox).not.toBeFocused();
});

test('in a narrow window, a key pressed during the glide after a click wins', async ({ page, context }) => {
  await page.setViewportSize({ width: 590, height: 800 });
  const assistant = await opened(page, context);
  await assistant.ask('First question');
  await assistant.ask('Second question');
  await assistant.wheelMessages(-5000);
  await assistant.scrollToBottomButton.click();
  await page.waitForTimeout(300); // into the glide, before its last correction
  await assistant.pressKeyInMessages('PageUp');

  await page.waitForTimeout(1500); // past the glide's own last correction
  await expect(assistant.scrollToBottomButton).toBeVisible();
});

test.describe('on a tablet', () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 1024, height: 768 } });

  test('leaves the text box unfocused, so no keyboard opens', async ({ page, context }) => {
    const assistant = await opened(page, context);
    await assistant.ask('First question');
    await assistant.scrollMessagesToTop();

    await assistant.scrollToBottomButton.tap();
    await expect(assistant.scrollToBottomButton).toBeHidden();
    await expect(assistant.textBox).not.toBeFocused();
  });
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

  /** Follow a streaming answer, do `disturb`, and check the chat still follows it to its end. */
  async function followsThrough(page, context, disturb, click = (assistant) => assistant.scrollToBottomButton.click()) {
    await streamAnswerSlowly(page, { paragraphs: 50 });
    const assistant = await opened(page, context);
    await assistant.send('First question');
    await expect(assistant.scrollToBottomButton).toBeVisible({ timeout: 10_000 });
    await click(assistant);
    await disturb(assistant);
    await expect(assistant.messageList.getByText('End of streamed answer.')).toBeInViewport({ timeout: 15_000 });
    await expect.poll(() => assistant.isScrolledToEnd()).toBe(true);
  }

  test('scrolling down stops following too, and another click resumes it', async ({ page, context }) => {
    await followsThrough(page, context, async (assistant) => {
      await expect(assistant.scrollToBottomButton).toBeHidden();
      await assistant.wheelMessages(30);
      await assistant.scrollToBottomButton.click({ timeout: 3000 });
    });
  });

  test('switching windows with a shortcut keeps following', async ({ page, context }) => {
    await followsThrough(page, context, async (assistant) => {
      await expect(assistant.scrollToBottomButton).toBeHidden();
      await page.keyboard.press('Meta');
    });
  });

  test('on a phone, the keyboard opening and closing keeps following', async ({ page, context }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await followsThrough(page, context, async (assistant) => {
      await expect(assistant.scrollToBottomButton).toBeHidden();
      await page.waitForTimeout(1200); // past the click's own scroll, which ignores resizes
      await page.setViewportSize({ width: 390, height: 520 });
      await page.waitForTimeout(400);
      await page.setViewportSize({ width: 390, height: 800 });
    });
  });

  test('on a phone, an upward glide still running at the tap keeps following', async ({ page, context }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await followsThrough(page, context, async () => {}, async (assistant) => {
      // Somewhere to glide up from
      await expect(assistant.messageList.getByText('Streamed paragraph 25.')).toBeAttached();
      await assistant.scrollMessagesToDistanceFromEnd(150);
      await assistant.clickScrollToBottomMidGlide();
    });
  });

  test('on a phone, following ends at the very end when the login prompt replaces the text box', async ({ page, context }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await streamAnswerSlowly(page, { lastFreeAnswer: true });
    const assistant = await opened(page, context, { loggedIn: false });
    await assistant.send('Last question');
    await assistant.scrollToBottomButton.click({ timeout: 10_000 });

    await expect(assistant.loginPrompt).toBeVisible({ timeout: 15_000 });
    await assistant.waitForLoginPromptSettled();
    await expect.poll(() => assistant.isScrolledToEnd()).toBe(true);
  });

  test('scrolling up while it is still thinking also stops the scrolls to its steps', async ({ page, context }) => {
    await streamAnswerSlowly(page, { statuses: 40 });
    const assistant = await opened(page, context);
    await assistant.ask('First question');
    await assistant.send('Second question');
    await expect(assistant.userMessages).toHaveCount(2);
    await assistant.wheelMessages(-600);
    await assistant.scrollToBottomButton.click();
    await expect(assistant.scrollToBottomButton).toBeHidden();

    const before = await assistant.messagesScrollTop();
    await assistant.dragScrollbarUp();
    await page.waitForTimeout(1000); // more steps arrive meanwhile
    expect(await assistant.messagesScrollTop()).toBeLessThan(before - 200);
  });

  /** Follow a streaming answer, scroll up, and check the chat stays where the reader left it. */
  async function stopsFollowing(page, context, scrollUp) {
    await streamAnswerSlowly(page, { paragraphs: 60 });
    const assistant = await opened(page, context);
    await assistant.send('First question');
    await assistant.scrollToBottomButton.click({ timeout: 10_000 });
    await expect(assistant.scrollToBottomButton).toBeHidden();
    await expect.poll(() => assistant.messagesScrollTop()).toBeGreaterThan(400); // room to scroll up

    const before = await assistant.messagesScrollTop();
    await scrollUp(assistant);
    await expect(assistant.scrollToBottomButton).toBeVisible();
    await page.waitForTimeout(500); // let the reader's own glide finish
    const top = await assistant.messagesScrollTop();
    expect(top).toBeLessThan(before);
    await page.waitForTimeout(800); // the answer keeps growing meanwhile
    expect(await assistant.messagesScrollTop()).toBe(top);
    await expect(assistant.scrollToBottomButton).toBeVisible();
  }

  for (const [how, scrollUp] of [
    ['the wheel', (assistant) => assistant.wheelMessages(-400)],
    ['Page Up', (assistant) => assistant.pressKeyInMessages('PageUp')],
    ['Shift+Space', (assistant) => assistant.pressKeyInMessages('Shift+Space')],
    ['the scrollbar', (assistant) => assistant.dragScrollbarUp()],
  ]) {
    test(`scrolling up with ${how} stops following`, async ({ page, context }) => {
      await stopsFollowing(page, context, scrollUp);
    });
  }

  test.describe('with a finger', () => {
    test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 800 } });

    test('scrolling up stops following, even after first dragging the other way', async ({ page, context, browserName }) => {
      test.skip(browserName !== 'chromium', 'Real touch input needs the Chrome DevTools protocol');
      await stopsFollowing(page, context, (assistant) => assistant.touchUpThenDown());
    });
  });
});
