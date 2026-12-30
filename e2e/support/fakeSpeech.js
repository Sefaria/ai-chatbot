/**
 * Fake browser speech for the voice-mode tests: SpeechRecognition the test speaks into, and
 * speechSynthesis that records what the assistant said and finishes each utterance at once.
 * Installed before the widget loads, so the widget sees a browser that supports voice.
 */

/** @param {import('@playwright/test').Page} page */
export async function installFakeSpeech(page) {
  await page.addInitScript(() => {
    const voice = { spoken: [], recognizers: [] };
    window.__fakeSpeech = voice;

    class FakeRecognition {
      constructor() {
        this.active = false;
        voice.recognizers.push(this);
      }
      start() {
        if (voice.failWith) {
          const { error, message } = voice.failWith;
          setTimeout(() => {
            this.onerror?.({ error, message });
            this.onend?.();
          }, 30);
          return;
        }
        this.active = true;
        setTimeout(() => this.active && this.onaudiostart?.(), 30);
      }
      stop() {
        this.active = false;
        this.onend?.();
      }
      abort() {
        this.active = false;
      }
    }
    for (const name of ['SpeechRecognition', 'webkitSpeechRecognition']) {
      Object.defineProperty(window, name, { value: FakeRecognition, configurable: true, writable: true });
    }

    class FakeUtterance {
      constructor(text) {
        this.text = text;
      }
    }
    const synthesis = {
      speak(utterance) {
        if (utterance.text.trim()) voice.spoken.push(utterance.text);
        setTimeout(() => utterance.onend?.(), 20);
      },
      cancel() {},
      pause() {},
      resume() {},
      getVoices: () => [],
    };
    Object.defineProperty(window, 'SpeechSynthesisUtterance', { value: FakeUtterance, configurable: true, writable: true });
    Object.defineProperty(window, 'speechSynthesis', { value: synthesis, configurable: true, writable: true });

    // The user speaks: the listening recognizer hears `text`.
    window.__say = (text, isFinal = true) => {
      const recognizer = voice.recognizers.filter((r) => r.active).at(-1);
      if (!recognizer) return false;
      recognizer.onspeechstart?.();
      const result = Object.assign([{ transcript: text }], { isFinal });
      recognizer.onresult?.({ results: [result] });
      return true;
    };
  });
}

/** Make every recognizer fail to start with this browser error, as a phone with speech off does. */
export async function failRecognition(page, error, message = '') {
  await page.evaluate(([e, m]) => { window.__fakeSpeech.failWith = { error: e, message: m }; }, [error, message]);
}

/** Say `text` into the mic, waiting until the assistant is listening. */
export async function say(page, text) {
  await page.waitForFunction((t) => window.__say(t), text);
}

/** Everything the assistant has said aloud so far. */
export function spoken(page) {
  return page.evaluate(() => window.__fakeSpeech.spoken);
}

/** Wait until the assistant has said `text` (exactly, as one utterance). */
export async function waitToHear(page, text) {
  await page.waitForFunction((t) => window.__fakeSpeech.spoken.includes(t), text);
}
