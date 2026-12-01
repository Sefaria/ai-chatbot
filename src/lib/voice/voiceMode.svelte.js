/**
 * Voice mode: listen for a question, send it when the user stops, read the answer aloud as
 * it streams in (each sentence once it's complete), offer to read each source it links to,
 * and listen again. Half-duplex: the mic is never
 * open while speech is playing (on iOS an open mic sends speech to the earpiece, and the mic
 * would hear the assistant). See docs/plans/2026-11-29-voice-mode.md.
 *
 * Phases: idle | listening | thinking | speaking | offering | reading
 */
import { IDLE_MS, MAX_SPEECH_MS, NUDGE_MS, silenceToSend } from './endpointing.js';
import { fetchSource } from './sourceText.js';
import { leafBlocks, speechScript } from './speechScript.js';
import { renderMarkdown } from '../markdown.js';
import { detectLang, isCancel, isExit, replyToOffer, splitSentences, withoutUnfinishedMarkup } from './speechText.js';
import { keepScreenOn, speak, startRecognition, stopSpeaking, tone, unlockAudio } from './speechIO.js';

export const OFFER_MS = 3000;
// Speech that began before the offer's deadline gets this long to finish its words.
const OFFER_GRACE_MS = 1500;
// If the browser never reports the mic as live, start the offer's 3 seconds anyway.
const MIC_START_FALLBACK_MS = 1200;
const LOOKING_MS = 3000;
const TICK_MS = 6000;
// A recognizer that ends this soon after starting, twice in a row, isn't going to work.
const QUICK_END_MS = 400;
// Recognition errors that won't go away by retrying, and what to tell the user.
// service-not-allowed: the speech service itself is unavailable; on iPhone, Safari's recognition
// runs on Siri/Dictation, so it's off when Dictation is.
const RECOGNITION_ERRORS = {
  'not-allowed': 'assistant.voice.mic_blocked',
  'service-not-allowed': 'assistant.voice.speech_off',
  'audio-capture': 'assistant.voice.no_mic',
  'language-not-supported': 'assistant.voice.language_unsupported',
};

export class VoiceMode {
  active = $state(false);
  phase = $state('idle');
  /** What the voice bar shows under the orb. */
  caption = $state('');
  /** The question as heard so far. */
  heard = $state('');
  /** Listening language: 'en' | 'he'. */
  lang = $state('en');
  /** Bumped at the start of each offer's countdown, to restart the ring animation. */
  offerCount = $state(0);
  offerCounting = $state(false);

  #ask; #t; #track; #setDraft; #answerElement;
  // The answer to the question voice mode last sent: { run, text, html, done, started, wake }
  #stream = null;
  // Bumped whenever the current flow is abandoned (exit, interrupt); async steps check it.
  #run = 0;
  #recognizer = null;
  #timers = new Map();
  #wakeLock = null;
  #sources = new Map();
  #highlighted = null;
  #resolveOffer = null;
  #acceptedEarly = false;
  #enteredAt = 0;
  #questions = 0;
  #onVisibility = () => { if (document.hidden) this.exit('hidden'); };

  /**
   * @param {{
   *   ask: (text: string) => boolean,   send a question; false if it can't be sent now
   *   t: (key: string, lang?: string, values?: object) => string,
   *   track: (action: string, params?: object) => void,
   *   setDraft: (text: string) => void,  words heard but not sent, on exit
   *   answerElement: () => Element|null, the answer on screen, for highlighting what's read
   * }} deps
   */
  constructor({ ask, t, track, setDraft, answerElement }) {
    this.#ask = ask;
    this.#t = t;
    this.#track = track;
    this.#setDraft = setDraft;
    this.#answerElement = answerElement;
  }

  /** Call from the mic button's click handler: iOS needs the gesture. */
  enter({ lang = 'en', source = 'mic_button' } = {}) {
    if (this.active) return;
    unlockAudio();
    this.active = true;
    this.lang = lang;
    this.#run++;
    this.#enteredAt = performance.now();
    this.#questions = 0;
    document.addEventListener('visibilitychange', this.#onVisibility);
    keepScreenOn().then((lock) => {
      if (this.active) this.#wakeLock = lock;
      else lock?.release();
    });
    this.#track('enter', { source });
    this.#listen();
    tone('listen');
  }

  exit(reason = 'button') {
    if (!this.active) return;
    const draft = this.phase === 'listening' ? this.heard : '';
    this.#run++;
    this.#dropStream();
    this.#stopListening();
    stopSpeaking();
    this.#clearTimers();
    this.#highlight(null);
    this.#resolveOffer?.(false);
    this.#wakeLock?.release?.();
    this.#wakeLock = null;
    document.removeEventListener('visibilitychange', this.#onVisibility);
    this.active = false;
    this.phase = 'idle';
    this.caption = '';
    this.heard = '';
    this.offerCounting = false;
    if (draft) this.#setDraft(draft);
    this.#track('exit', {
      reason,
      duration_s: Math.round((performance.now() - this.#enteredAt) / 1000),
      questions: this.#questions,
    });
  }

  /** The orb: listening → send now; speaking → stop and listen; offering → yes; idle → listen. */
  tapOrb() {
    if (!this.active) return;
    if (this.phase === 'offering') return this.acceptOffer();
    if (this.phase === 'listening') {
      if (this.heard.trim()) this.#submit(this.heard, 'tap');
      else this.#goIdle();
      return;
    }
    if (this.phase === 'speaking' || this.phase === 'reading' || this.phase === 'idle') {
      this.#run++;
      this.#dropStream();
      stopSpeaking();
      this.#highlight(null);
      this.#listen();
    }
  }

  acceptOffer() {
    if (this.phase !== 'offering') return;
    this.#track('offer_accepted', { method: 'tap' });
    if (this.#resolveOffer) this.#resolveOffer(true);
    else {
      // Still asking the question: stop asking.
      this.#acceptedEarly = true;
      stopSpeaking();
    }
  }

  toggleLang() {
    this.lang = this.lang === 'he' ? 'en' : 'he';
    if (this.phase === 'listening') {
      this.#run++;
      this.#listen();
    }
  }

  /** More of the answer's raw text has streamed in. Speaking starts with its first sentence. */
  answerDelta(text) {
    const stream = this.#stream;
    if (!stream || stream.run !== this.#run || !text) return;
    stream.text += text;
    stream.wake?.();
    if (!stream.started) this.#speakAnswer(stream);
  }

  /** The whole answer is in, and on screen in `root`. */
  answerReady(root) {
    const stream = this.#stream;
    if (!stream || stream.run !== this.#run) return;
    // Nothing streamed (e.g. a recovered answer): read what's on screen.
    if (!stream.text && root) stream.html = root.innerHTML;
    stream.done = true;
    stream.wake?.();
    if (!stream.started) this.#speakAnswer(stream);
  }

  /** The question couldn't be answered (error, stop, limit). */
  async answerFailed() {
    const stream = this.#stream;
    if (!stream || stream.run !== this.#run) return;
    if (stream.started) {
      // Part of it came: finish saying that.
      stream.done = true;
      stream.wake?.();
      return;
    }
    const run = this.#run;
    this.#stream = null;
    this.#clearTimers();
    stopSpeaking();
    await speak(this.#t('assistant.voice.answer_failed', this.lang), this.lang);
    if (run === this.#run) this.#listen();
  }

  /**
   * Say the answer item by item as it streams in: each pass re-reads the text so far, says
   * the next item, and waits for more text when it has caught up. Items already said never
   * change as the text grows (see speechScript), so they're taken by index.
   */
  async #speakAnswer(stream) {
    stream.started = true;
    const run = this.#run;
    this.#clearTimers();
    stopSpeaking();
    this.phase = 'speaking';
    const offered = new Set();
    let next = 0;
    let lang = null;
    while (run === this.#run) {
      const root = document.createElement('div');
      root.innerHTML = stream.html ?? renderMarkdown(stream.done ? stream.text : withoutUnfinishedMarkup(stream.text));
      const items = speechScript(root, { complete: stream.done });
      if (next >= items.length) {
        if (stream.done) break;
        await new Promise((resolve) => { stream.wake = resolve; });
        stream.wake = null;
        continue;
      }
      lang ??= detectLang(root.textContent);
      for (const item of items) if (item.kind === 'offer') this.#source(item.ref, lang);
      const item = items[next++];
      if (item.kind === 'say') {
        this.phase = 'speaking';
        this.caption = item.text;
        this.#highlightBlock(item.blockIndex);
        await speak(item.text, lang);
      } else if (!offered.has(item.ref)) {
        offered.add(item.ref);
        if (await this.#offer(item, lang)) await this.#read(item.ref, lang);
      }
    }
    if (run !== this.#run) return;
    this.#stream = null;
    this.#highlight(null);
    await tone('done');
    if (run === this.#run) this.#listen();
  }

  #dropStream() {
    const stream = this.#stream;
    this.#stream = null;
    stream?.wake?.();
  }

  // Listening for a question

  #listen() {
    const run = this.#run;
    this.#stopListening();
    this.#clearTimers();
    this.phase = 'listening';
    this.heard = '';
    this.caption = this.#t('assistant.voice.listening');
    let committed = '';
    let current = '';
    let isFinal = false;
    let quickEnds = 0;
    const transcript = () => [committed, current].filter(Boolean).join(' ').trim();

    this.#after('nudge', NUDGE_MS, () => {
      if (!transcript()) this.caption = this.#t('assistant.voice.still_listening');
    });
    this.#after('idle', IDLE_MS, () => {
      if (!transcript()) this.#goIdle();
    });
    this.#after('max', MAX_SPEECH_MS, () => {
      if (transcript()) this.#submit(transcript(), 'max_length');
    });

    const start = () => {
      const startedAt = performance.now();
      this.#recognizer = startRecognition({
        lang: this.lang,
        onText: (text, final) => {
          if (run !== this.#run) return;
          current = text;
          isFinal = final;
          const all = transcript();
          if (isExit(all)) return this.exit('voice_command');
          if (isCancel(all)) {
            committed = current = '';
            this.heard = '';
            this.#stopListening();
            return start();
          }
          this.heard = all;
          this.caption = '';
          this.#after('silence', silenceToSend(all, isFinal), () => this.#submit(transcript(), 'auto'));
        },
        onEnd: () => {
          if (run !== this.#run || this.phase !== 'listening') return;
          quickEnds = performance.now() - startedAt < QUICK_END_MS ? quickEnds + 1 : 0;
          if (quickEnds >= 2) return this.#goIdle();
          committed = transcript();
          current = '';
          start();
        },
        onError: (error, message) => {
          if (run !== this.#run) return;
          // no-speech, aborted, network: onEnd follows and restarts (or gives up).
          const key = RECOGNITION_ERRORS[error];
          if (!key) return;
          console.warn('[lc-chatbot] voice: speech recognition error', error, message);
          this.#track('mic_error', { error });
          // POC: the browser's code and message are shown, to diagnose devices we can't reach.
          this.#goIdle(`${this.#t(key)} (${error}${message ? `: ${message}` : ''})`);
        },
      });
    };
    start();
  }

  #submit(text, how) {
    text = text.trim();
    if (!text) return;
    const run = this.#run;
    this.#stopListening();
    this.#clearTimers();
    this.heard = '';
    this.phase = 'thinking';
    this.caption = this.#t('assistant.voice.thinking');
    this.#stream = { run, text: '', html: null, done: false, started: false, wake: null };
    if (!this.#ask(text)) {
      this.answerFailed();
      return;
    }
    this.#questions++;
    this.#track('question', { submit: how, words: text.split(/\s+/).length });
    tone('send');
    this.#after('looking', LOOKING_MS, async () => {
      if (run !== this.#run || this.phase !== 'thinking') return;
      await speak(this.#t('assistant.voice.looking', this.lang), this.lang);
      const tick = () => this.#after('looking', TICK_MS, () => {
        if (run !== this.#run || this.phase !== 'thinking') return;
        tone('tick');
        tick();
      });
      if (run === this.#run && this.phase === 'thinking') tick();
    });
  }

  #goIdle(caption) {
    this.#stopListening();
    this.#clearTimers();
    this.phase = 'idle';
    this.caption = caption || this.#t('assistant.voice.tap_to_talk');
  }

  // Offering and reading a source

  /** Ask "Want me to read it?" and listen 3 seconds for a yes. Resolves true/false. */
  async #offer(item, lang) {
    const run = this.#run;
    this.phase = 'offering';
    this.offerCounting = false;
    this.#acceptedEarly = false;
    const question = item.named
      ? this.#t('assistant.voice.offer_named', lang, { title: item.title })
      : this.#t('assistant.voice.offer', lang);
    this.caption = question;
    this.#track('offer_shown', {});
    await speak(question, lang);
    if (run !== this.#run) return false;
    if (this.#acceptedEarly) return true;

    return new Promise((resolve) => {
      let speechStarted = false;
      let windowStarted = false;
      const finish = (accepted) => {
        if (!this.#resolveOffer) return;
        this.#resolveOffer = null;
        this.#stopListening();
        this.#clearTimers();
        this.offerCounting = false;
        resolve(accepted);
      };
      this.#resolveOffer = finish;
      const startWindow = () => {
        if (windowStarted || run !== this.#run) return;
        windowStarted = true;
        this.offerCount++;
        this.offerCounting = true;
        this.#after('offer', OFFER_MS, () => {
          if (speechStarted) this.#after('offer', OFFER_GRACE_MS, () => finish(false));
          else finish(false);
        });
      };
      tone('offer');
      this.#recognizer = startRecognition({
        lang: this.lang,
        onAudioStart: startWindow,
        onSpeechStart: () => { speechStarted = true; },
        onText: (text) => {
          const reply = replyToOffer(text);
          if (reply === true) this.#track('offer_accepted', { method: 'voice' });
          if (reply !== null) finish(reply);
        },
        onError: startWindow,
      });
      this.#after('mic_fallback', MIC_START_FALLBACK_MS, startWindow);
    });
  }

  async #read(ref, lang) {
    const run = this.#run;
    this.phase = 'reading';
    try {
      const source = await this.#source(ref, lang);
      if (run !== this.#run) return;
      this.caption = source.title;
      await speak(`${source.title}.`, lang);
      for (const segment of source.segments) {
        for (const sentence of splitSentences(segment)) {
          if (run !== this.#run) return;
          this.caption = sentence.text;
          await speak(sentence.text, lang);
        }
      }
      if (source.truncated && run === this.#run) {
        await speak(this.#t('assistant.voice.source_continues', lang), lang);
      }
    } catch (error) {
      console.warn('[lc-chatbot] voice: could not load source', ref, error);
      this.#track('source_failed', {});
      if (run === this.#run) await speak(this.#t('assistant.voice.source_failed', lang), lang);
    }
    if (run === this.#run) await tone('done');
  }

  /** Fetched once per ref and language, starting as soon as the answer links to it. */
  #source(ref, lang) {
    const key = `${lang}:${ref}`;
    if (!this.#sources.has(key)) {
      const pending = fetchSource(ref, lang);
      pending.catch(() => this.#sources.delete(key));
      this.#sources.set(key, pending);
    }
    return this.#sources.get(key);
  }

  // Plumbing

  /** Highlight the answer's block on screen, if it's there yet (the screen lags the stream). */
  #highlightBlock(index) {
    const element = this.#answerElement?.();
    this.#highlight(element ? leafBlocks(element)[index] || null : null);
  }

  #highlight(block) {
    this.#highlighted?.classList.remove('lc-voice-reading');
    this.#highlighted = block;
    if (!block) return;
    block.classList.add('lc-voice-reading');
    block.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  #stopListening() {
    this.#recognizer?.abort();
    this.#recognizer = null;
  }

  #after(name, ms, fn) {
    clearTimeout(this.#timers.get(name));
    this.#timers.set(name, setTimeout(() => {
      this.#timers.delete(name);
      fn();
    }, ms));
  }

  #clearTimers() {
    for (const id of this.#timers.values()) clearTimeout(id);
    this.#timers.clear();
  }
}
