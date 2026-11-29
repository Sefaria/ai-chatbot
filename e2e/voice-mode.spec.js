/**
 * Voice mode on phones: ask out loud, hear the answer, and have a source read on request.
 * Speech is faked (support/fakeSpeech.js): the test speaks into a fake recognizer and reads
 * what the assistant said from a fake synthesizer. The chat server and Sefaria's texts API
 * are mocked.
 */
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { failRecognition, installFakeSpeech, say, spoken, waitToHear } from './support/fakeSpeech.js';
import { AssistantPage, t } from './pages/assistantPage.js';

const PHONE = { width: 375, height: 740 };
const ANSWER = [
  '<p class="response-generic">Rashi asks why the Torah starts with creation. ',
  'See <a class="response-link" href="https://www.sefaria.org/Rashi_on_Genesis.1.1.1">Rashi on Genesis 1:1</a>.</p>',
  '<ul class="response-list"><li><a class="response-link" href="https://www.sefaria.org/Genesis.12.1">Genesis 12:1 — The Call to Avraham</a></li></ul>',
  '<p class="response-signoff">Want to explore more?</p>',
].join('');

test.describe('Voice mode', () => {
  test.beforeEach(async ({ page, context }) => {
    await installFakeSpeech(page);
    await mockChatServer(context, { answer: () => ANSWER, streamed: true });
    await context.route('https://www.sefaria.org/api/v3/texts/**', (route) => {
      const ref = decodeURIComponent(new URL(route.request().url()).pathname.split('/').pop());
      const texts = {
        'Rashi_on_Genesis.1.1.1': { ref: 'Rashi on Genesis 1:1:1', text: ['Rabbi Isaac said the Torah should have begun with the first commandment.'] },
        'Genesis.12.1': { ref: 'Genesis 12:1', text: ['GOD said to Abram, “Go forth from your native land.”'] },
      };
      const found = texts[ref];
      return route.fulfill({ json: { ref: found?.ref, versions: found ? [{ text: found.text }] : [] } });
    });
    await page.setViewportSize(PHONE);
  });

  test('ask out loud, hear the answer, accept one source, skip the next, and listen again', async ({ page }) => {
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();

    await assistant.voiceButton.click();
    await expect(assistant.voiceBar).toBeVisible();
    await expect(assistant.input).toBeHidden();
    await expect(assistant.voiceCaption).toHaveText(t('assistant.voice.listening'));

    // Sent on its own once the user stops talking
    await say(page, 'what does Rashi say about the first verse');
    await expect(assistant.userMessages.last()).toContainText('what does Rashi say about the first verse');
    await expect(assistant.answers).toHaveCount(1);

    // The answer is read sentence by sentence; after the sentence with a link, an offer
    await waitToHear(page, t('assistant.voice.offer'));
    const beforeOffer = await spoken(page);
    expect(beforeOffer).toContain('Rashi asks why the Torah starts with creation.');
    expect(beforeOffer).toContain('See Rashi on Genesis 1, 1.');

    // Yes within 3 seconds: the source is read, then the answer goes on
    await say(page, 'yes');
    await waitToHear(page, 'Rabbi Isaac said the Torah should have begun with the first commandment.');
    expect(await spoken(page)).toContain('Rashi on Genesis 1, 1, 1.');

    // The list item, then its offer; silence for 3 seconds moves on without reading it
    await waitToHear(page, 'Genesis 12, 1, The Call to Avraham');
    await waitToHear(page, 'Want to explore more?');
    expect((await spoken(page)).filter((s) => s === t('assistant.voice.offer'))).toHaveLength(2);
    expect(await spoken(page)).not.toContain('God said to Abram, “Go forth from your native land.”');

    // Then it listens for the next question
    await expect(assistant.voiceCaption).toHaveText(t('assistant.voice.listening'));
  });

  test('tapping "Read it" reads the source; the Divine Name is not read as written', async ({ page }) => {
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();
    await assistant.voiceButton.click();
    await say(page, 'tell me about Lech Lecha please');

    // Decline the first offer out loud, accept the second with a tap
    await waitToHear(page, t('assistant.voice.offer'));
    await say(page, 'no');
    await expect(assistant.readItButton).toBeVisible();
    await page.waitForFunction((offer) => window.__fakeSpeech.spoken.filter((s) => s === offer).length === 2, t('assistant.voice.offer'));
    await assistant.readItButton.click();

    await waitToHear(page, 'God said to Abram, “Go forth from your native land.”');
    expect(await spoken(page)).not.toContain('Rabbi Isaac said the Torah should have begun with the first commandment.');
  });

  test('leaving voice mode puts the chat back as it was, with unsent words as the draft', async ({ page }) => {
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();
    await assistant.voiceButton.click();

    // "about" leaves the question hanging, so it isn't sent yet
    await say(page, 'what does Rashi say about');
    await assistant.voiceExitButton.click();

    await expect(assistant.voiceBar).toBeHidden();
    await expect(assistant.input).toBeVisible();
    await expect(assistant.input).toHaveValue('what does Rashi say about');
    await expect(assistant.userMessages).toHaveCount(0);
  });

  test('when the speech service is off, it says so (not "microphone blocked") with the browser\'s code', async ({ page }) => {
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();
    await failRecognition(page, 'service-not-allowed', 'Speech recognition service is not available');

    await assistant.voiceButton.click();

    await expect(assistant.voiceCaption).toContainText(t('assistant.voice.speech_off'));
    await expect(assistant.voiceCaption).toContainText('(service-not-allowed: Speech recognition service is not available)');
  });

  test('a streaming answer is said once, in order, each sentence as soon as it is complete', async ({ page }) => {
    const assistant = new AssistantPage(page);
    await assistant.goto();
    const answers = [
      ANSWER,
      'Rashi asks why the Torah starts with creation. See [Rashi on Genesis 1:1](https://www.sefaria.org/Rashi_on_Genesis.1.1.1). He answers with the land.',
      'Rashi asks why. See <a class="response-link" href="https://www.sefaria.org/Genesis.12.1">Genesis 12:1</a> for the call. Then more.',
    ];
    const results = await page.evaluate(async (texts) => {
      const { speechScript } = await import('/src/lib/voice/speechScript.js');
      const { renderMarkdown } = await import('/src/lib/markdown.js');
      const { withoutUnfinishedMarkup } = await import('/src/lib/voice/speechText.js');
      const script = (text, complete) => {
        const root = document.createElement('div');
        root.innerHTML = renderMarkdown(complete ? text : withoutUnfinishedMarkup(text));
        return speechScript(root, { complete }).map((i) => (i.kind === 'say' ? i.text : `offer ${i.ref}`));
      };
      return texts.map((text) => {
        const whole = script(text, true);
        let firstSaidAt = null;
        for (let n = 1; n < text.length; n++) {
          const sofar = script(text.slice(0, n), false);
          // What's been said so far is always the start of the whole answer's script
          if (sofar.some((item, i) => item !== whole[i])) return { brokeAt: n, sofar, whole };
          if (firstSaidAt === null && sofar.length) firstSaidAt = n;
        }
        return { stable: true, firstSaidAt, length: text.length };
      });
    }, answers);
    for (const result of results) {
      expect(result).toMatchObject({ stable: true });
      // The first sentence is said long before the answer is finished
      expect(result.firstSaidAt).toBeLessThan(result.length * 0.6);
    }
  });

  test('closing the assistant ends voice mode', async ({ page }) => {
    const assistant = new AssistantPage(page);
    await assistant.logIn();
    await assistant.open();
    await assistant.voiceButton.click();
    await expect(assistant.voiceBar).toBeVisible();

    await assistant.close();
    await assistant.open();

    await expect(assistant.voiceBar).toBeHidden();
    await expect(assistant.voiceButton).toBeVisible();
  });
});
