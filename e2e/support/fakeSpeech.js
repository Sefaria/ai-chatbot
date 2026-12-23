/**
 * Fake browser speech recognition: a recognizer the test speaks into. It behaves like the real
 * one where dictation depends on it: results pile up per recognizer, `stop` ends with `end`,
 * `abort` delivers nothing more, and only one recognizer listens at a time.
 * Installed before the widget loads, so the widget sees a browser that supports speech.
 */

/** @param {import('@playwright/test').Page} page */
export async function installFakeSpeech(page) {
  await page.addInitScript(() => {
    const speech = { recognizers: [], failWith: null, heard: [] };
    window.__fakeSpeech = speech;

    class FakeRecognition {
      constructor() {
        this.active = false;
        this.results = [];
        speech.recognizers.push(this);
      }
      start() {
        for (const other of speech.recognizers) other.active = false;
        this.active = true;
        setTimeout(() => {
          if (!this.active) return;
          if (!speech.failWith) return this.onstart?.();
          this.active = false;
          this.onerror?.({ error: speech.failWith });
          this.onend?.();
        }, 20);
      }
      stop() {
        setTimeout(() => this.end(), 20);
      }
      abort() {
        this.active = false;
      }
      end() {
        if (!this.active) return;
        this.active = false;
        this.onend?.();
      }
    }
    for (const name of ['SpeechRecognition', 'webkitSpeechRecognition']) {
      Object.defineProperty(window, name, { value: FakeRecognition, configurable: true });
    }
  });
}

/** A browser without speech recognition (e.g. Firefox). */
export async function removeSpeech(page) {
  await page.addInitScript(() => {
    for (const name of ['SpeechRecognition', 'webkitSpeechRecognition']) {
      Object.defineProperty(window, name, { value: undefined, configurable: true });
    }
  });
}

/** The listening recognizer hears `text`; unless `final`, the next call revises it. */
export async function say(page, text, { final = true } = {}) {
  await page.waitForFunction(() => window.__fakeSpeech.recognizers.at(-1)?.active);
  await page.evaluate(([words, isFinal]) => {
    const recognizer = window.__fakeSpeech.recognizers.at(-1);
    const result = Object.assign([{ transcript: words }], { isFinal });
    if (recognizer.results.at(-1)?.isFinal === false) recognizer.results.pop();
    recognizer.results.push(result);
    recognizer.onresult?.({ results: recognizer.results });
  }, [text, final]);
}

/** Whether any recognizer is still listening. */
export const microphoneOpen = (page) =>
  page.evaluate(() => window.__fakeSpeech.recognizers.some((r) => r.active));

/** Every start from now on is refused with this error code. */
export const failRecognition = (page, error) =>
  page.evaluate((code) => { window.__fakeSpeech.failWith = code; }, error);

/** The browser ends the recognizer by itself, as Android does after a pause. */
export const endRecognition = (page) =>
  page.evaluate(() => window.__fakeSpeech.recognizers.at(-1).end());
