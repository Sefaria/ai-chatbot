/**
 * Dictation with the browser's own speech recognition: what is heard goes into the text box
 * as it arrives, and nothing is ever sent from here. The audio is the browser's business
 * (it may send it to its maker); the words are kept nowhere but the box.
 */

const LOCALES = { en: 'en-US', he: 'he-IL' };
// Long enough to answer the browser's permission question.
const START_MS = 15000;
// No new words for this long: close the microphone rather than leave it open.
const QUIET_MS = 15000;
// A recognizer that ends this soon after starting, twice in a row, is not going to work.
const QUICK_END_MS = 1000;
// Errors that retrying will not fix. Others ('no-speech', 'aborted') are followed by 'end'.
const PROBLEMS = {
  'not-allowed': 'refused',
  'service-not-allowed': 'service',
  'audio-capture': 'no_mic',
  'language-not-supported': 'language',
  network: 'network',
};

export const speechRecognition = () =>
  globalThis.SpeechRecognition || globalThis.webkitSpeechRecognition || null;

/**
 * The words of a recognizer's results, from result `from` on. Chrome on Android can report
 * each result with everything before it repeated, so such a result replaces what it repeats.
 */
export function spokenText(results, from = 0) {
  let all = '';
  for (const result of Array.from(results).slice(from)) {
    const part = result[0].transcript.trim();
    if (!part) continue;
    all = !all || `${part} `.startsWith(`${all} `) ? part : `${all} ${part}`;
  }
  return all;
}

const join = (a, b) => (a && b && !/\s$/.test(a) && !/^\s/.test(b) ? `${a} ${b}` : a + b);

/** `spoken` between `before` and `after`. Only the speech is cut to fit `max` characters. */
export function merge(before, spoken, after, max) {
  const room = Math.max(0, max - join(join(before, 'x'), after).length + 1);
  // Not even spaces are added when no speech fits: a word under the cursor stays whole
  if (!room) return { text: before + after, caret: before.length, full: !!spoken };
  const head = join(before, spoken.slice(0, room));
  return { text: join(head, after), caret: head.length, full: spoken.length > room };
}

// Browsers allow one recognizer to a page: starting another stops the first.
let live = null;

/**
 * States: idle, starting, listening, stopped, refused, error (with the problem's name).
 * `read` returns the box as it is now ({ text, caret }); `write` puts text in it. `onVoice`
 * hears when the recognizer does: 'start', 'end' or 'words'.
 */
export function createDictation({ Recognition, lang, read, write, onChange, max, onVoice = () => {} }) {
  let state = 'idle';
  let recognizer = null;
  let timer = null;
  let startedAt = 0;
  let quickEnds = 0;
  // What we last put in the box, and where the next words go in it
  let written = '';
  let at = 0;

  const active = () => state === 'starting' || state === 'listening';

  function set(next, problem = '') {
    state = next;
    onChange(next, problem);
  }

  function release() {
    clearTimeout(timer);
    const old = recognizer;
    recognizer = null;
    if (!old) return;
    old.onstart = old.onresult = old.onerror = old.onend = null;
    old.onsoundstart = old.onspeechstart = old.onspeechend = old.onsoundend = null;
    try { old.abort(); } catch { /* already over */ }
  }

  function finish(next, problem) {
    release();
    set(next, problem);
  }

  function wait(ms, fn) {
    clearTimeout(timer);
    timer = setTimeout(fn, ms);
  }

  const closeWhenQuiet = () => wait(QUIET_MS, () => finish('stopped'));

  function listen(restart) {
    const next = new Recognition();
    recognizer = next;
    next.lang = LOCALES[lang()] || LOCALES.en;
    next.continuous = true;
    next.interimResults = true;
    let before = written.slice(0, at);
    let after = written.slice(at);
    // Results already in the box when the person edited it, and results seen so far
    let done = 0;
    let seen = 0;
    next.onstart = () => {
      if (state !== 'starting') return;
      set('listening');
      closeWhenQuiet();
    };
    next.onsoundstart = next.onspeechstart = () => onVoice('start');
    next.onspeechend = next.onsoundend = () => onVoice('end');
    next.onresult = ({ results }) => {
      next.onstart?.();
      onVoice('words');
      const box = read();
      // The person changed the text: it is theirs now, and only later speech is added.
      if (box.text !== written) {
        before = box.text.slice(0, box.caret);
        after = box.text.slice(box.caret);
        written = box.text;
        done = seen;
      }
      seen = results.length;
      const spoken = spokenText(results, done);
      if (!spoken) return;
      const merged = merge(before, spoken, after, max());
      if (merged.text !== written) {
        written = merged.text;
        at = merged.caret;
        write(merged.text, merged.caret);
        if (state === 'listening') closeWhenQuiet();
      }
      if (merged.full) finish('stopped');
    };
    next.onerror = ({ error }) => {
      if (state === 'stopped' || !PROBLEMS[error]) return;
      // Refused only on reopening: the browser wants a tap for that, the person refused nothing.
      if (restart && error === 'not-allowed') finish('stopped');
      else finish(error === 'not-allowed' ? 'refused' : 'error', PROBLEMS[error]);
    };
    next.onend = () => {
      onVoice('end');
      if (!active()) {
        release();
        return;
      }
      // Android ends a recognizer by itself after a pause: open another.
      quickEnds = Date.now() - startedAt < QUICK_END_MS ? quickEnds + 1 : 0;
      if (quickEnds >= 2) return finish('error', 'start');
      recognizer = null;
      listen(state === 'listening');
    };
    startedAt = Date.now();
    try {
      next.start();
    } catch {
      finish(restart ? 'stopped' : 'error', restart ? '' : 'start');
    }
  }

  const dictation = {
    start() {
      if (active()) return;
      if (live !== dictation) live?.abort();
      live = dictation;
      release();
      const box = read();
      written = box.text;
      at = box.caret;
      quickEnds = 0;
      set('starting');
      wait(START_MS, () => finish('error', 'start'));
      listen(false);
    },
    /** The person's stop: words already spoken may still arrive. True if it was listening. */
    stop() {
      if (!active()) return false;
      if (state === 'starting') dictation.abort();
      else {
        clearTimeout(timer);
        set('stopped');
        recognizer?.stop();
      }
      return true;
    },
    /** Sent or left: nothing more goes into the box. */
    abort() {
      const was = active();
      release();
      if (was) set('stopped');
    },
    /** A message about a refusal or an error has been seen. */
    dismiss() {
      if (state === 'refused' || state === 'error') set('idle');
    },
  };
  return dictation;
}
