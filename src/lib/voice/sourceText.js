/**
 * Voice mode: the text of a source the user asked to hear, from Sefaria's texts API,
 * cleaned for speech and capped in length.
 */
import { cleanHebrew, normalizeForSpeech, replaceDivineName } from './speechText.js';

const SEFARIA_API = 'https://www.sefaria.org/api/v3/texts/';
// About one to three verses. Longer refs (a chapter, a daf) are read up to here.
export const MAX_WORDS = 80;

function flatten(text) {
  return Array.isArray(text) ? text.flatMap(flatten) : [text];
}

function stripTags(html) {
  return String(html ?? '')
    .replace(/<sup[^>]*>.*?<\/sup>|<i class="footnote">.*?<\/i>/gs, '')
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/g, ' ')
    .replace(/&[a-z]+;/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * Whole segments up to `maxWords`; the first segment is always kept, cut at `maxWords`.
 * Returns { segments, truncated }.
 */
export function capSegments(segments, maxWords = MAX_WORDS) {
  const kept = [];
  let count = 0;
  for (const segment of segments) {
    const n = segment.split(/\s+/).filter(Boolean).length;
    if (count + n > maxWords) {
      if (!kept.length) kept.push(segment.split(/\s+/).slice(0, maxWords).join(' '));
      return { segments: kept, truncated: true };
    }
    kept.push(segment);
    count += n;
  }
  return { segments: kept, truncated: false };
}

/** Speakable segments from an API `versions[0].text` value. */
export function speakableSegments(text, lang) {
  return flatten(text)
    .map(stripTags)
    .filter(Boolean)
    .map((segment) => replaceDivineName(lang === 'he' ? cleanHebrew(segment) : segment));
}

/**
 * Fetch `ref` in `lang` ('en' → the default English translation, 'he' → the Hebrew text).
 * Resolves to { title, segments, truncated }; rejects when there's no text.
 */
export async function fetchSource(ref, lang, fetchImpl = fetch) {
  const version = lang === 'he' ? 'hebrew' : 'english';
  const url = `${SEFARIA_API}${encodeURIComponent(ref)}?version=${version}&return_format=text_only`;
  const response = await fetchImpl(url);
  if (!response.ok) throw new Error(`texts API ${response.status}`);
  const data = await response.json();
  const segments = speakableSegments(data.versions?.[0]?.text ?? [], lang);
  if (!segments.length) throw new Error(`no ${version} text for ${ref}`);
  const title = normalizeForSpeech((lang === 'he' ? data.heRef : data.ref) || ref.replace(/_/g, ' '));
  return { title, ...capSegments(segments) };
}
