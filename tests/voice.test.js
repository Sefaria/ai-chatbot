import test from 'node:test';
import assert from 'node:assert/strict';
import {
  cleanHebrew, detectLang, isCancel, isExit, normalizeForSpeech, refFromHref, replaceDivineName,
  replyToOffer, splitSentences, withoutUnfinishedMarkup,
} from '../src/lib/voice/speechText.js';
import { HANGING_MS, QUESTION_MARK_MS, SILENCE_MS, silenceToSend } from '../src/lib/voice/endpointing.js';
import { capSegments, fetchSource, speakableSegments } from '../src/lib/voice/sourceText.js';

test('endpointing: complete question sends after a short silence, a hanging one waits', () => {
  assert.equal(silenceToSend('what does Rashi say about creation'), SILENCE_MS);
  assert.equal(silenceToSend('what does Rashi say about'), HANGING_MS);
  assert.equal(silenceToSend('מה אומר רש״י על'), HANGING_MS);
  assert.equal(silenceToSend('Shabbat'), HANGING_MS);
  assert.equal(silenceToSend('who was Hillel?', true), QUESTION_MARK_MS);
  assert.equal(silenceToSend('who was Hillel?', false), SILENCE_MS);
  assert.equal(silenceToSend('   '), Infinity);
});

test('refs from links: texts only', () => {
  assert.equal(refFromHref('https://www.sefaria.org/Genesis.12.1'), 'Genesis.12.1');
  assert.equal(refFromHref('https://www.sefaria.org/Mishneh_Torah%2C_Human_Dispositions.4.1'), 'Mishneh_Torah,_Human_Dispositions.4.1');
  assert.equal(refFromHref('https://www.sefaria.org/Sanhedrin.72b?lang=bi'), 'Sanhedrin.72b');
  assert.equal(refFromHref('/Pirkei_Avot.5.3'), 'Pirkei_Avot.5.3');
  assert.equal(refFromHref('https://www.sefaria.org/topics/shabbat'), null);
  assert.equal(refFromHref('https://www.sefaria.org/sheets/12345'), null);
  assert.equal(refFromHref('https://www.sefaria.org/Genesis'), null);
  assert.equal(refFromHref('https://example.com/Genesis.1.1'), null);
});

test('speech text: refs, ranges and dashes read naturally', () => {
  assert.equal(normalizeForSpeech('Genesis 12:3 — The Call'), 'Genesis 12, 3, The Call');
  assert.equal(normalizeForSpeech('Genesis 1:1-3'), 'Genesis 1, 1 to 3');
  assert.equal(normalizeForSpeech('Rashi on Genesis 1:1:1'), 'Rashi on Genesis 1, 1, 1');
  assert.equal(normalizeForSpeech('Sanhedrin 72b:4'), 'Sanhedrin 72b, 4');
  assert.equal(normalizeForSpeech('See https://www.sefaria.org/Genesis.1 here'), 'See here');
});

test('the Divine Name is never passed through as written', () => {
  assert.equal(replaceDivineName('וַיֹּ֤אמֶר יְהֹוָה֙ אֶל־אַבְרָ֔ם'), 'וַיֹּ֤אמֶר השם אֶל־אַבְרָ֔ם');
  assert.equal(replaceDivineName('יהוה אלהינו'), 'השם אלהינו');
  assert.equal(replaceDivineName('GOD said to Abram'), 'God said to Abram');
  assert.equal(replaceDivineName('the LORD is my shepherd'), 'the Lord is my shepherd');
});

test('Hebrew source: cantillation out, vowels kept, maqaf and sof pasuk handled', () => {
  assert.equal(cleanHebrew('אֶל־הָאָ֖רֶץ אֲשֶׁ֥ר אַרְאֶֽךָּ׃'), 'אֶל הָאָרֶץ אֲשֶׁר אַרְאֶךָּ.');
});

test('language of an answer', () => {
  assert.equal(detectLang('Rashi asks why the Torah begins with בראשית'), 'en');
  assert.equal(detectLang('רש״י שואל למה התורה מתחילה ב-Genesis'), 'he');
});

test('sentences keep their offsets', () => {
  const text = 'Rashi asks why. Ramban disagrees! What now?';
  const sentences = splitSentences(text);
  assert.deepEqual(sentences.map((s) => s.text), ['Rashi asks why.', 'Ramban disagrees!', 'What now?']);
  assert.equal(text.slice(sentences[1].start).trim().startsWith('Ramban'), true);
  assert.deepEqual(splitSentences('No end mark').map((s) => s.text), ['No end mark']);
});

test('spoken replies to "Want me to read it?"', () => {
  for (const yes of ['yes', 'Yeah sure', 'okay', 'read it', 'go ahead', 'כן', 'בטח']) assert.equal(replyToOffer(yes), true, yes);
  for (const no of ['no', 'no thanks', 'skip', 'next', 'לא']) assert.equal(replyToOffer(no), false, no);
  assert.equal(replyToOffer('hmm'), null);
  assert.equal(isCancel('never mind'), true);
  assert.equal(isCancel('never mind the commentary, what does Rashi say'), false);
  assert.equal(isExit('exit voice mode'), true);
});

test('source text is capped at whole segments', () => {
  const verse = (n) => Array(n).fill('word').join(' ');
  assert.deepEqual(capSegments([verse(30), verse(30), verse(30)], 80), { segments: [verse(30), verse(30)], truncated: true });
  assert.deepEqual(capSegments([verse(30)], 80), { segments: [verse(30)], truncated: false });
  assert.deepEqual(capSegments([verse(100)], 80), { segments: [verse(80)], truncated: true });
});

test('source text: nested arrays flattened, footnotes and tags dropped', () => {
  assert.deepEqual(
    speakableSegments([['<b>GOD</b> said<sup>1</sup><i class="footnote">note</i>'], 'Go forth'], 'en'),
    ['God said', 'Go forth']
  );
});

test('fetchSource asks the texts API for the right version and titles it', async () => {
  let requested;
  const fakeFetch = async (url) => {
    requested = url;
    return { ok: true, json: async () => ({ ref: 'Genesis 12:1', heRef: 'בראשית י״ב:א׳', versions: [{ text: 'GOD said to Abram.' }] }) };
  };
  const source = await fetchSource('Genesis.12.1', 'en', fakeFetch);
  assert.match(requested, /\/api\/v3\/texts\/Genesis\.12\.1\?version=english&return_format=text_only$/);
  assert.deepEqual(source, { title: 'Genesis 12, 1', segments: ['God said to Abram.'], truncated: false });
  await assert.rejects(fetchSource('Nothing.1', 'he', async () => ({ ok: true, json: async () => ({ versions: [] }) })));
});

test('streamed text: a tag or link still being written is left out', () => {
  assert.equal(withoutUnfinishedMarkup('See <a href="https://www.sef'), 'See ');
  assert.equal(withoutUnfinishedMarkup('See <a href="x">Genesis 1:1</a'), 'See <a href="x">Genesis 1:1');
  assert.equal(withoutUnfinishedMarkup('See [Genesis 1:1](https://www.sefaria.org/Gen'), 'See ');
  assert.equal(withoutUnfinishedMarkup('See [Genesis 1'), 'See ');
  assert.equal(withoutUnfinishedMarkup('See [Genesis 1:1](https://x/Genesis.1.1). Next'), 'See [Genesis 1:1](https://x/Genesis.1.1). Next');
});
