/**
 * Speaking a question: the words appear in the text box, and the person sends them.
 * Speech recognition is faked (support/fakeSpeech.js); the chat server is mocked.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import {
  endRecognition, failRecognition, installFakeMic, installFakeSpeech, micAsked, micOpen, microphoneOpen,
  recognizerHears, removeSpeech, say, speakAt,
} from './support/fakeSpeech.js';
import { AssistantPage, t } from './pages/assistantPage.js';

/** Someone the server offers deep research to, unless `capability` is false. */
async function setUp(page, context, { capability = true } = {}) {
  await installFakeSpeech(page);
  await mockChatServer(context);
  const server = await mockResearchServer(context);
  if (!capability) server.errors.capability = { status: 404, json: { error: 'research_unavailable' } };
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  return assistant;
}

test('speech appears in the empty box as it is heard, and is not sent', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'false');
  await assistant.micButton.click();
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'true');
  await expect(assistant.listening).toBeVisible();

  await say(page, 'what is', { final: false });
  await expect(assistant.input).toHaveValue('what is');
  await say(page, 'what is Shabbat?');
  await expect(assistant.input).toHaveValue('what is Shabbat?');

  // A pause: the browser ends the recognizer, another takes over
  await endRecognition(page);
  await page.waitForFunction(() => window.__fakeSpeech.recognizers.length === 2);
  await say(page, 'and why?');
  await expect(assistant.input).toHaveValue('what is Shabbat? and why?');

  await assistant.micButton.click();
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'false');
  await expect(assistant.listening).toBeHidden();
  await expect.poll(() => microphoneOpen(page)).toBe(false);
  await expect(assistant.userMessages).toHaveCount(0);
  await expect(assistant.sendButton).toBeEnabled();
});

test('speech goes in at the cursor of typed text', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await assistant.input.fill('Why is said twice?');
  await assistant.input.evaluate((el) => el.setSelectionRange(6, 6));
  await assistant.micButton.click();
  await say(page, 'the Shema');
  await expect(assistant.input).toHaveValue('Why is the Shema said twice?');
});

test('what is edited while listening stays as edited', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await assistant.micButton.click();
  await say(page, 'evening shma', { final: false });
  await assistant.input.fill('The evening Shema');
  await say(page, 'evening shma');
  await expect(assistant.input).toHaveValue('The evening Shema');
  await say(page, 'today');
  await expect(assistant.input).toHaveValue('The evening Shema today');
});

test('Escape stops listening and leaves deep research on', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await assistant.researchChip.click();
  const box = await assistant.input.boundingBox();
  await assistant.micButton.click();
  await expect(assistant.listening).toBeVisible();
  // Nothing moves when listening starts, but for the one-time line above the box
  expect((await assistant.input.boundingBox()).width).toBe(box.width);
  await say(page, 'the evening Shema');
  await assistant.input.press('Escape');

  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'false');
  await expect(assistant.researchChip).toHaveAttribute('aria-pressed', 'true');
  await expect(assistant.input).toHaveValue('the evening Shema');
});

test('sending stops listening, and nothing arrives afterwards', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await assistant.micButton.click();
  await say(page, 'what is Shabbat');
  await assistant.sendButton.click();
  await expect(assistant.userMessages).toHaveCount(1);
  await expect(assistant.input).toHaveValue('');
  await expect.poll(() => microphoneOpen(page)).toBe(false);
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'false');
});

test('closing the assistant, leaving the page or starting a new chat closes the microphone', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await assistant.ask('What is Shabbat?');

  await assistant.micButton.click();
  await say(page, 'half a question');
  await assistant.close();
  await expect.poll(() => microphoneOpen(page)).toBe(false);
  await assistant.open();
  await expect(assistant.input).toHaveValue('half a question');
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'false');

  await assistant.micButton.click();
  await expect.poll(() => microphoneOpen(page)).toBe(true);
  // A locked phone or another tab
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', { value: true, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
    delete document.hidden;
  });
  await expect.poll(() => microphoneOpen(page)).toBe(false);

  await assistant.micButton.click();
  await expect.poll(() => microphoneOpen(page)).toBe(true);
  await assistant.startNewChat();
  await expect.poll(() => microphoneOpen(page)).toBe(false);
  await expect(assistant.input).toHaveValue('');

  await assistant.micButton.click();
  await expect.poll(() => microphoneOpen(page)).toBe(true);
  await page.evaluate(() => document.querySelector('lc-chatbot').remove());
  await expect.poll(() => microphoneOpen(page)).toBe(false);
});

test('a refused microphone says how to allow it, until the next action', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await failRecognition(page, 'not-allowed');
  await assistant.micButton.click();
  await expect(assistant.dictationProblem).toHaveText(t('assistant.dictation.refused'));
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'false');
  await expect(assistant.dictationStatus).toHaveText(t('assistant.dictation.refused'));

  await assistant.input.fill('typed instead');
  await expect(assistant.dictationProblem).toHaveCount(0);
});

test('the first time, a line says where the sound may go', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await assistant.micButton.click();
  await expect(assistant.dictationNotice).toBeVisible();
  await assistant.micButton.click();
  await expect(assistant.dictationNotice).toHaveCount(0);
  await assistant.micButton.click();
  await expect(assistant.listening).toBeVisible();
  await expect(assistant.dictationNotice).toHaveCount(0);
});

test('someone without deep research has no button, unless the host switches it on', async ({ page, context }) => {
  const asked = page.waitForResponse('**/api/v2/research/capability');
  const assistant = await setUp(page, context, { capability: false });
  await asked;
  await expect(assistant.sendButton).toBeVisible();
  await expect(assistant.micButton).toHaveCount(0);

  await assistant.host.evaluate((el) => el.setAttribute('dictation', 'true'));
  await assistant.micButton.click();
  await say(page, 'what is Shabbat');
  await expect(assistant.input).toHaveValue('what is Shabbat');
});

test('a logged-out visitor has no button', async ({ page, context }) => {
  await installFakeSpeech(page);
  await mockChatServer(context);
  await mockResearchServer(context);
  const assistant = new AssistantPage(page);
  await assistant.goto();
  await assistant.open();
  await expect(assistant.sendButton).toBeVisible();
  await expect(assistant.micButton).toHaveCount(0);
});

for (const [name, next] of [['signs out', ''], ['is replaced by another', 'another-user-token']]) {
  test(`the microphone closes when the user ${name} without a reload`, async ({ page, context }) => {
    const assistant = await setUp(page, context);
    await assistant.micButton.click();
    await expect.poll(() => microphoneOpen(page)).toBe(true);
    await assistant.setUserId(next);
    await expect.poll(() => microphoneOpen(page)).toBe(false);
  });
}

test('a browser without speech recognition has no button', async ({ page, context }) => {
  await removeSpeech(page);
  await mockChatServer(context);
  await mockResearchServer(context);
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  await expect(assistant.sendButton).toBeVisible();
  await expect(assistant.micButton).toHaveCount(0);
});

test('the host can switch dictation off', async ({ page, context }) => {
  const assistant = await setUp(page, context);
  await assistant.host.evaluate((el) => el.setAttribute('dictation', 'false'));
  await expect(assistant.micButton).toHaveCount(0);
});

test('in Hebrew it listens in Hebrew, right to left, with 44px targets on a phone', async ({ page, context }) => {
  await page.setViewportSize({ width: 375, height: 740 });
  const assistant = await setUp(page, context);
  await assistant.setInterfaceLanguage('he');
  const mic = assistant.host.locator('.dictation-btn');
  await mic.click();
  await say(page, 'מה זה שבת');
  await expect(assistant.host.locator('footer textarea')).toHaveValue('מה זה שבת');
  expect(await page.evaluate(() => window.__fakeSpeech.recognizers.at(-1).lang)).toBe('he-IL');
  await expect(mic).toHaveAttribute('aria-label', 'להכתיב בקול');
  const micBox = await mic.boundingBox();
  const sendBox = await assistant.host.locator('.send-btn').boundingBox();
  expect(micBox.width).toBeGreaterThanOrEqual(44);
  expect(micBox.height).toBeGreaterThanOrEqual(44);
  // Send is at the end of the line: to the left, 8px from the microphone
  expect(Math.round(micBox.x - (sendBox.x + sendBox.width))).toBe(8);
});

test('the wave follows the loudness of the voice, and the box stays where it is', async ({ page, context }) => {
  await installFakeMic(page);
  const assistant = await setUp(page, context);
  const box = await assistant.input.boundingBox();
  await assistant.micButton.click();
  await expect(assistant.wave).toHaveAttribute('aria-hidden', 'true');
  await expect.poll(() => micOpen(page)).toBe(2);
  const flat = await assistant.waveHeight();

  await speakAt(page, 0.05);
  await expect.poll(() => assistant.waveHeight()).toBeGreaterThan(flat + 2);
  const soft = await assistant.waveHeight();
  await speakAt(page, 0.5);
  await expect.poll(() => assistant.waveHeight()).toBeGreaterThan(soft + 2);
  await speakAt(page, 0);
  await expect.poll(() => assistant.waveHeight()).toBe(flat);
  expect((await assistant.input.boundingBox()).width).toBe(box.width);
});

test('every way of ending listening closes the stream and the audio context', async ({ page, context }) => {
  await installFakeMic(page);
  const assistant = await setUp(page, context);
  await assistant.ask('What is Shabbat?');
  const listen = async () => {
    await assistant.micButton.click();
    await expect.poll(() => micOpen(page)).toBe(2);
  };
  const closed = () => expect.poll(() => micOpen(page)).toBe(0);

  await listen();
  await assistant.micButton.click();
  await closed();
  await listen();
  await assistant.input.press('Escape');
  await closed();
  await listen();
  await say(page, 'and why');
  await assistant.sendButton.click();
  await closed();
  await listen();
  await assistant.close();
  await closed();
  await assistant.open();
  await listen();
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', { value: true, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
    delete document.hidden;
  });
  await closed();
  await listen();
  await assistant.startNewChat();
  await closed();
  await listen();
  // The browser ends the recognizer twice at once: it gives up
  await endRecognition(page);
  await page.waitForFunction(() => window.__fakeSpeech.recognizers.at(-1).active);
  await endRecognition(page);
  await closed();
  await listen();
  await assistant.setUserId('another-user-token');
  await closed();
  await listen();
  await page.evaluate(() => document.querySelector('lc-chatbot').remove());
  await closed();
});

test('on a phone no second stream is opened: the wave moves with what the recognizer hears', async ({ page, context }) => {
  await installFakeMic(page, { mobile: true });
  const assistant = await setUp(page, context);
  await assistant.micButton.click();
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'false');
  const flat = await assistant.waveHeight();

  await recognizerHears(page, 'speechstart');
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'true');
  await expect.poll(() => assistant.waveHeight()).toBeGreaterThan(flat + 2);
  // Words arriving in the middle of speech do not end it
  await say(page, 'and', { final: false });
  await page.waitForTimeout(900);
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'true');
  await recognizerHears(page, 'speechend');
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'false');

  // Words arriving count as hearing too, for a moment
  await say(page, 'hello', { final: false });
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'true');
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'false');
  expect(await micAsked(page)).toBe(0);
});

test('a stream that fails leaves dictation working', async ({ page, context }) => {
  await installFakeMic(page, { fail: true });
  const assistant = await setUp(page, context);
  await assistant.micButton.click();
  await expect.poll(() => micAsked(page)).toBe(1);
  await recognizerHears(page, 'speechstart');
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'true');
  await say(page, 'what is Shabbat');
  await expect(assistant.input).toHaveValue('what is Shabbat');
  await expect(assistant.micButton).toHaveAttribute('aria-pressed', 'true');
});

test('with reduced motion the bars stand still, changing only between hearing and silence', async ({ page, context }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await installFakeMic(page);
  const assistant = await setUp(page, context);
  await assistant.micButton.click();
  await expect.poll(() => micOpen(page)).toBe(2);
  const flat = await assistant.waveHeight();
  await speakAt(page, 0.05);
  await expect(assistant.wave).toHaveAttribute('data-hearing', 'true');
  const raised = await assistant.waveHeight();
  expect(raised).toBeGreaterThan(flat + 2);
  await speakAt(page, 0.5);
  await page.waitForTimeout(300);
  expect(await assistant.waveHeight()).toBe(raised);
  expect(await assistant.wave.evaluate((el) => el.getAnimations({ subtree: true }).length)).toBe(0);
});
