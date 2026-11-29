/**
 * Voice mode: the browser's speech, microphone and audio, behind a few small functions.
 * The one seam the e2e tests replace (they install fake SpeechRecognition / speechSynthesis).
 */

export const LOCALES = { en: 'en-US', he: 'he-IL' };

const Recognition = () => window.SpeechRecognition || window.webkitSpeechRecognition;

export function isVoiceSupported() {
  return typeof window !== 'undefined' && !!Recognition()
    && 'speechSynthesis' in window && typeof window.SpeechSynthesisUtterance === 'function';
}

/**
 * Listen until stopped. onText(transcript, isFinal) gets everything heard by this recognizer.
 * Android ends a recognizer by itself after a silence; the caller restarts it from onEnd.
 * onError(code, message) gets the browser's error code and message.
 * Returns { abort } or null if the browser refused to start (e.g. not in a user gesture).
 */
export function startRecognition({ lang, onText, onAudioStart, onSpeechStart, onEnd, onError }) {
  const recognition = new (Recognition())();
  recognition.lang = LOCALES[lang] || lang;
  recognition.continuous = true;
  recognition.interimResults = true;
  recognition.onresult = (event) => {
    let text = '';
    let isFinal = true;
    for (const result of event.results) {
      text += result[0].transcript;
      if (!result.isFinal) isFinal = false;
    }
    onText?.(text.trim(), isFinal);
  };
  recognition.onaudiostart = () => onAudioStart?.();
  recognition.onspeechstart = () => onSpeechStart?.();
  recognition.onerror = (event) => onError?.(event.error, event.message);
  recognition.onend = () => onEnd?.();
  try {
    recognition.start();
  } catch (error) {
    onError?.(error.name || 'start-failed', error.message);
    return null;
  }
  return {
    abort() {
      recognition.onresult = recognition.onend = recognition.onerror = null;
      recognition.onaudiostart = recognition.onspeechstart = null;
      try { recognition.abort(); } catch { /* already ended */ }
    },
  };
}

function pickVoice(lang) {
  const voices = window.speechSynthesis.getVoices();
  // Older Android reports Hebrew as "iw".
  const codes = lang === 'he' ? ['he', 'iw'] : [lang];
  const matching = voices.filter((v) => codes.some((c) => v.lang.toLowerCase().replace('_', '-').startsWith(c)));
  return matching.find((v) => v.lang.replace('_', '-') === LOCALES[lang] && v.localService)
    || matching.find((v) => v.lang.replace('_', '-') === LOCALES[lang])
    || matching[0] || null;
}

// Held so Chrome doesn't garbage-collect a speaking utterance (its 'end' would never fire).
let current = null;

/** Speak `text`; resolves when it ends, is cancelled, or fails. Never rejects. */
export function speak(text, lang) {
  const synth = window.speechSynthesis;
  return new Promise((resolve) => {
    if (!text?.trim()) return resolve();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = LOCALES[lang] || lang;
    const voice = pickVoice(lang);
    if (voice) utterance.voice = voice;
    // Some engines never fire 'end' (a known Chrome bug); don't hang the conversation on it.
    const watchdog = setTimeout(finish, 4000 + text.length * 90);
    function finish() {
      clearTimeout(watchdog);
      if (current?.utterance === utterance) current = null;
      resolve();
    }
    utterance.onend = finish;
    utterance.onerror = finish;
    current = { utterance, finish };
    synth.resume();
    synth.speak(utterance);
  });
}

export function stopSpeaking() {
  const speaking = current;
  current = null;
  window.speechSynthesis?.cancel();
  speaking?.finish();
}

let audio = null;

/**
 * Must run synchronously inside the tap that starts voice mode: iOS allows audio and speech
 * only from a user gesture, and stays unlocked afterwards.
 */
export function unlockAudio() {
  const Context = window.AudioContext || window.webkitAudioContext;
  if (Context && !audio) audio = new Context();
  audio?.resume?.();
  const silent = new SpeechSynthesisUtterance(' ');
  silent.volume = 0;
  window.speechSynthesis.speak(silent);
}

const TONES = {
  listen: [[660, 0.07], [880, 0.09]],
  send: [[880, 0.07], [660, 0.09]],
  offer: [[988, 0.06]],
  tick: [[523, 0.04]],
  done: [[740, 0.1]],
};

/** A short earcon; resolves when it has played. */
export function tone(name) {
  if (!audio || audio.state !== 'running') return Promise.resolve();
  let at = audio.currentTime;
  for (const [frequency, seconds] of TONES[name]) {
    const oscillator = audio.createOscillator();
    const gain = audio.createGain();
    oscillator.frequency.value = frequency;
    gain.gain.setValueAtTime(0.0001, at);
    gain.gain.exponentialRampToValueAtTime(0.12, at + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, at + seconds);
    oscillator.connect(gain).connect(audio.destination);
    oscillator.start(at);
    oscillator.stop(at + seconds + 0.02);
    at += seconds + 0.03;
  }
  return new Promise((resolve) => setTimeout(resolve, (at - audio.currentTime) * 1000));
}

/** Keep the screen on while in voice mode, where supported. Resolves to a lock or null. */
export async function keepScreenOn() {
  try {
    return await navigator.wakeLock?.request('screen') ?? null;
  } catch {
    return null;
  }
}
