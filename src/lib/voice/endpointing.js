/**
 * Voice mode: when has the user finished asking? Heuristic, no model call (a call would add
 * latency to every turn). Returns how long a silence after the last recognized word sends
 * the question.
 */

export const SILENCE_MS = 1200;
export const QUESTION_MARK_MS = 800;
export const HANGING_MS = 2500;
export const MAX_SPEECH_MS = 30_000;
// Nothing heard: show "Still listening", then close the mic.
export const NUDGE_MS = 8000;
export const IDLE_MS = 16_000;

// Words a question doesn't end on: the speaker is mid-thought.
const HANGING = new Set([
  'and', 'or', 'but', 'the', 'a', 'an', 'of', 'about', 'to', 'with', 'what', 'which', 'like',
  'um', 'uh', 'so', 'in', 'on', 'for', 'from', 'is', 'does', 'how', 'why', 'who', 'my', 'your',
  'ו', 'של', 'על', 'את', 'מה', 'אם', 'או', 'אבל', 'אז', 'אה', 'אמ', 'ב', 'ל', 'מ', 'עם', 'למה', 'איך',
]);

/** Silence (ms) after which `transcript` is sent. */
export function silenceToSend(transcript, isFinal = false) {
  const text = transcript.trim();
  const words = text.toLowerCase().replace(/[^\p{L}\s?']/gu, ' ').split(/\s+/).filter(Boolean);
  if (!words.length) return Infinity;
  const last = words[words.length - 1].replace(/\?$/, '');
  if (words.length < 2 || HANGING.has(last)) return HANGING_MS;
  if (isFinal && text.endsWith('?')) return QUESTION_MARK_MS;
  return SILENCE_MS;
}
