/**
 * Voice mode: turning answer and source text into something a speech engine reads well,
 * and recognizing short spoken replies. Pure functions, no DOM.
 */

const HEBREW_LETTER = /[א-ת]/g;
const LATIN_LETTER = /[A-Za-z]/g;

/** 'he' when most letters are Hebrew, else 'en'. */
export function detectLang(text) {
  const he = (text.match(HEBREW_LETTER) || []).length;
  const en = (text.match(LATIN_LETTER) || []).length;
  return he > en ? 'he' : 'en';
}

// The Tetragrammaton, pointed or not (letters with any vowels/cantillation between them).
const MARKS = '[\\u0591-\\u05C7]*';
const TETRAGRAMMATON = new RegExp(`י${MARKS}ה${MARKS}ו${MARKS}ה${MARKS}`, 'g');

/**
 * The Divine Name is never handed to the speech engine as written: it would be spelled out
 * or pronounced. Hebrew → "השם"; all-caps English renderings → lowercase so they aren't
 * spelled letter by letter.
 */
export function replaceDivineName(text) {
  return text
    .replace(TETRAGRAMMATON, 'השם')
    .replace(/\bYHWH\b/g, 'Hashem')
    .replace(/\b(GOD|LORD)\b/g, (word) => word[0] + word.slice(1).toLowerCase());
}

/**
 * Hebrew source text: drop cantillation (U+0591–U+05AF), meteg and paseq; maqaf → space;
 * sof pasuk → period. Vowels stay.
 */
export function cleanHebrew(text) {
  return text
    .replace(/[֑-ֽ֯]/g, '')
    .replace(/־/g, ' ')
    .replace(/׃/g, '.')
    .replace(/\s*\|\s*/g, ' ')
    .replace(/[{}]/g, '');
}

/** Text in an answer or ref, made speakable: refs, ranges, dashes, URLs. */
export function normalizeForSpeech(text) {
  return replaceDivineName(text)
    .replace(/https?:\/\/\S+/g, '')
    .replace(/(\d[ab]?):(?=\d)/g, '$1, ')
    .replace(/(\d)\s*[-–]\s*(\d)/g, '$1 to $2')
    .replace(/\s[—–]\s|—/g, ', ')
    .replace(/[*_#>`]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * Sentences with their start offsets in `text`, so a link can be placed in the sentence
 * that contains it.
 */
export function splitSentences(text) {
  const sentences = [];
  const re = /[^.!?׃]+(?:[.!?׃]+["”’)\]]*|$)/g;
  let match;
  while ((match = re.exec(text))) {
    const raw = match[0];
    if (!raw.trim()) {
      if (re.lastIndex === match.index) re.lastIndex++;
      continue;
    }
    sentences.push({ text: raw.trim(), start: match.index, end: match.index + raw.length });
  }
  return sentences;
}

const SEFARIA_HOST = /(^|\.)sefaria\.org(\.il)?$/;
const NOT_A_TEXT = /^(topics|sheets|search|static|profile|texts|collections|calendars|api|login|register|settings|community|updates)$/i;

/**
 * The Sefaria ref a link points at ("Genesis.12.1"), or null for anything that isn't a text
 * (topics, sheets, other sites).
 */
export function refFromHref(href) {
  let url;
  try {
    url = new URL(href, 'https://www.sefaria.org');
  } catch {
    return null;
  }
  if (!SEFARIA_HOST.test(url.hostname)) return null;
  const segment = url.pathname.split('/').filter(Boolean)[0];
  if (!segment || NOT_A_TEXT.test(segment)) return null;
  let ref;
  try {
    ref = decodeURIComponent(segment);
  } catch {
    return null;
  }
  // A text ref has a section: "Genesis.12", "Sanhedrin.72b", "Pirkei_Avot.5.3".
  return /\.\d/.test(ref) ? ref : null;
}

function words(text) {
  return text.toLowerCase().replace(/[^\p{L}\s']/gu, ' ').split(/\s+/).filter(Boolean);
}

const YES = new Set(['yes', 'yeah', 'yep', 'yup', 'sure', 'ok', 'okay', 'please', 'read', 'go', 'uh-huh', 'mhm',
  'כן', 'בטח', 'סבבה', 'יאללה', 'תקרא', 'קרא', 'בבקשה', 'אוקיי']);
const NO = new Set(['no', 'nope', 'skip', 'next', 'nah', 'לא', 'דלג', 'הבא', 'תמשיך']);

/** A spoken reply to "Want me to read it?": true (yes), false (no), or null (not yet clear). */
export function replyToOffer(transcript) {
  const first = words(transcript).slice(0, 2);
  if (first.some((w) => YES.has(w))) return true;
  if (first.some((w) => NO.has(w))) return false;
  return null;
}

/**
 * Streamed text without a tag or markdown link that's still being written: half a tag or
 * link would read as text, and its URL's dots as sentence ends.
 */
export function withoutUnfinishedMarkup(text) {
  return text.replace(/<[^>]*$/, '').replace(/\[[^\]]*(\]\([^)]*)?$/, '');
}

/** "cancel" / "never mind" / "בטל" on its own: throw away what was heard. */
export function isCancel(transcript) {
  return /^(cancel|never ?mind|בטל|עזוב)\.?$/i.test(transcript.trim());
}

/** "exit voice mode" / "stop voice mode". */
export function isExit(transcript) {
  return /\b(exit|stop|end|close) voice( mode)?\b|צא ממצב קולי/i.test(transcript);
}
