import test, { mock } from 'node:test';
import assert from 'node:assert/strict';
import { createDictation, merge, spokenText } from '../src/lib/dictation.js';

const results = (...texts) => texts.map((transcript) => [{ transcript }]);

test('results join with one space, and a repeat of everything so far replaces it (Android)', () => {
  assert.equal(spokenText(results('what is shabbat', ' and why')), 'what is shabbat and why');
  assert.equal(spokenText(results('what', 'what is', 'what is shabbat')), 'what is shabbat');
  assert.equal(spokenText(results('מה זה', 'מה זה שבת')), 'מה זה שבת');
  assert.equal(spokenText(results('one', 'two'), 1), 'two');
});

test('speech goes where the cursor was, with a space, and never cuts typed text', () => {
  assert.deepEqual(merge('Explain', 'the Shema', '', 100), { text: 'Explain the Shema', caret: 17, full: false });
  assert.deepEqual(merge('Why is said?', 'the Shema', '', 100).text, 'Why is said? the Shema');
  assert.deepEqual(merge('Why is', 'the Shema', ' said?', 100), { text: 'Why is the Shema said?', caret: 16, full: false });
  assert.deepEqual(merge('', 'שמע', '', 100).text, 'שמע');
  assert.deepEqual(merge('12345', 'abcdef', '', 9), { text: '12345 abc', caret: 9, full: true });
});

class Recognizer {
  static all = [];
  static throws = false;
  constructor() { Recognizer.all.push(this); this.calls = []; }
  start() { if (Recognizer.throws) throw Object.assign(new Error('no'), { name: 'NotAllowedError' }); this.calls.push('start'); }
  stop() { this.calls.push('stop'); }
  abort() { this.calls.push('abort'); }
  hear(...texts) { this.onresult?.({ results: results(...texts) }); }
}

let previous = null;

function setUp(text = '') {
  // The last test's timers are cleared while its mock clock is still the one in use.
  previous?.abort();
  Recognizer.all = [];
  Recognizer.throws = false;
  mock.timers.reset();
  mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const box = { text, caret: text.length, state: 'idle', problem: '' };
  const dictation = createDictation({
    Recognition: Recognizer,
    lang: () => 'he',
    read: () => ({ text: box.text, caret: box.caret }),
    write: (next, caret) => { box.text = next; box.caret = caret; },
    onChange: (state, problem) => Object.assign(box, { state, problem }),
    max: () => 1000,
  });
  previous = dictation;
  const last = () => Recognizer.all.at(-1);
  const begin = () => { dictation.start(); last().onstart(); };
  return { box, dictation, last, begin };
}

test('starting, then listening, in the given language, with interim results', () => {
  const { box, dictation, last } = setUp();
  dictation.start();
  assert.equal(box.state, 'starting');
  assert.equal(last().lang, 'he-IL');
  assert.equal(last().interimResults, true);
  last().onstart();
  assert.equal(box.state, 'listening');
});

test('a recognizer that ends by itself is restarted, and nothing is said twice', () => {
  const { box, last, begin } = setUp('typed');
  begin();
  last().hear('first');
  mock.timers.tick(3000);
  last().onend();
  assert.equal(Recognizer.all.length, 2);
  assert.equal(box.state, 'listening');
  last().hear('second');
  assert.equal(box.text, 'typed first second');
});

test('two ends at once in a row mean it will not work: no loop', () => {
  const { box, last, begin } = setUp();
  begin();
  last().onend();
  last().onend();
  assert.equal(Recognizer.all.length, 2);
  assert.deepEqual([box.state, box.problem], ['error', 'start']);
});

test('silence closes the microphone, across restarts', () => {
  const { box, last, begin } = setUp();
  begin();
  mock.timers.tick(8000);
  last().onerror({ error: 'no-speech' });
  last().onend();
  mock.timers.tick(7000);
  assert.equal(box.state, 'stopped');
  assert.ok(last().calls.includes('abort'));
});

test('a start that never fires an event gives up', () => {
  const { box, dictation } = setUp();
  dictation.start();
  mock.timers.tick(15000);
  assert.deepEqual([box.state, box.problem], ['error', 'start']);
});

test('each error that retrying will not fix stops, and says which', () => {
  for (const [code, state, problem] of [
    ['not-allowed', 'refused', 'refused'],
    ['service-not-allowed', 'error', 'service'],
    ['audio-capture', 'error', 'no_mic'],
    ['language-not-supported', 'error', 'language'],
    ['network', 'error', 'network'],
  ]) {
    const { box, last, begin } = setUp();
    begin();
    last().onerror({ error: code });
    assert.deepEqual([box.state, box.problem], [state, problem], code);
    assert.equal(Recognizer.all.length, 1, code);
  }
});

test('a browser that will not reopen the mic without a tap just stops', () => {
  const { box, last, begin } = setUp();
  begin();
  mock.timers.tick(3000);
  Recognizer.throws = true;
  last().onend();
  assert.deepEqual([box.state, box.problem], ['stopped', '']);
});

test('editing while listening is kept: what was heard before is not written again', () => {
  const { box, last, begin } = setUp();
  begin();
  last().hear('evening shma');
  box.text = 'evening Shema';
  box.caret = box.text.length;
  last().hear('evening shma please');
  assert.equal(box.text, 'evening Shema');
  last().hear('evening shma please', ' today');
  assert.equal(box.text, 'evening Shema today');
});

test('stop lets the last words arrive; abort takes nothing more', () => {
  const stopped = setUp();
  stopped.begin();
  stopped.dictation.stop();
  assert.equal(stopped.box.state, 'stopped');
  assert.ok(stopped.last().calls.includes('stop'));
  stopped.last().hear('last words');
  assert.equal(stopped.box.text, 'last words');
  stopped.last().onend();
  assert.equal(Recognizer.all.length, 1);

  const sent = setUp();
  sent.begin();
  sent.dictation.abort();
  sent.last().hear('too late');
  assert.equal(sent.box.text, '');
  assert.ok(sent.last().calls.includes('abort'));
});

test('only one recognizer listens at a time on a page', () => {
  const first = setUp();
  first.begin();
  const other = createDictation({
    Recognition: Recognizer, lang: () => 'en', read: () => ({ text: '', caret: 0 }),
    write() {}, onChange() {}, max: () => 10,
  });
  other.start();
  assert.equal(first.box.state, 'stopped');
  other.abort();
});

test('when none of the speech fits, the box is left as it was', () => {
  assert.deepEqual(merge('He', 'x', 'llo', 5), { text: 'Hello', caret: 2, full: true });
});
