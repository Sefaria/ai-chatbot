/**
 * A streamed answer whose link the server rejects (R13, widget half).
 *
 * The visitor keeps reading the draft under a "Fixing it" banner, the rejected
 * link is no longer clickable, and the repaired text replaces the draft. The
 * mock streams `validation_failed` and holds the final message back until the
 * test releases it, so the banner is checked while the repair is still running.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { AssistantPage, t } from './pages/assistantPage.js';

async function setUp(page, context, options) {
  const server = await mockChatServer(context, options);
  const assistant = new AssistantPage(page);
  await assistant.goto();
  await assistant.open();
  return { assistant, server };
}

test('a rejected link shows a banner, keeps the draft, and the repaired answer replaces it', async ({ page, context }) => {
  const { assistant, server } = await setUp(page, context, { repairAnswers: true });
  await assistant.send('Question 1');

  await expect(assistant.repairBanner).toBeVisible();
  await expect(assistant.streamingAnswer).toContainText('Draft 1');
  const rejectedLink = assistant.streamingAnswer.locator('a[aria-disabled="true"]');
  await expect(rejectedLink).toContainText('a made-up source');
  await expect(rejectedLink).not.toHaveAttribute('href');

  server.finishRepair();

  await expect(assistant.answers).toHaveCount(1, { timeout: 10_000 });
  await expect(assistant.lastAnswer).toContainText('Answer 1.');
  await expect(assistant.lastAnswer).not.toContainText('Draft 1');
  await expect(assistant.repairBanner).toBeHidden();
});

test('a rejection before any text shows the banner, and leaves one answer, not an empty one', async ({ page, context }) => {
  const { assistant, server } = await setUp(page, context, { repairWithoutDraft: true });
  await assistant.send('Question 1');

  await expect(assistant.repairBanner).toBeVisible();
  await expect(assistant.streamingAnswer).toHaveCount(0);
  await expect(assistant.answers).toHaveCount(0);

  server.finishRepair();

  await expect(assistant.answers).toHaveCount(1, { timeout: 10_000 });
  await expect(assistant.lastAnswer).toContainText('Answer 1.');
  await expect(assistant.repairBanner).toBeHidden();
});

test('stopping during a repair keeps the draft text, without the rejected link', async ({ page, context }) => {
  const { assistant } = await setUp(page, context, { repairAnswers: true });
  await assistant.send('Question 1');
  await expect(assistant.repairBanner).toBeVisible();

  await assistant.host.getByRole('button', { name: t('assistant.stop.aria') }).click();

  await expect(assistant.lastAnswer).toContainText('Draft 1');
  await expect(assistant.lastAnswer).toContainText('a made-up source');
  await expect(assistant.lastAnswer.locator('a[href]')).toHaveCount(0);
});
