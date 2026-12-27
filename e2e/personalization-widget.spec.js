/**
 * Personalization toast wording and the Settings return address: every link from the widget to
 * the Library Assistant settings carries `from=` (where to come back to). Chat server mocked;
 * fixtures synthetic.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { AssistantPage } from './pages/assistantPage.js';

async function signedIn(page, context, personalization) {
  await mockChatServer(context, { personalization });
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  return assistant;
}

test('the toast reads "Answers are personalized." and its Manage link carries from=', async ({ page, context }) => {
  const assistant = await signedIn(page, context, { noticeOnAnswers: [1] });
  await assistant.ask('What is a mitzvah?');
  const toast = assistant.toast;
  await expect(toast).toContainText('Answers are personalized.');
  const manage = toast.getByRole('link', { name: 'Manage' });
  await expect(manage).toHaveAttribute('href', /^\/settings\/library-assistant\?from=.+#personalization$/);
});
