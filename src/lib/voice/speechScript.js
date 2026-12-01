/**
 * Voice mode: what to say for an answer. Walks the answer's blocks in order and yields one
 * item per sentence, plus an offer to read each source after the sentence that links to it.
 *
 *   { kind: 'say', text, blockIndex }    blockIndex: which block to highlight on screen
 *   { kind: 'offer', ref, title, named } named: the sentence links to more than one source
 *
 * While an answer is still streaming (`complete: false`), the last sentence of the last
 * block may be unfinished, so it's left out until more text arrives. Earlier items don't
 * change as the answer grows, so a reader can consume them by index.
 */
import { normalizeForSpeech, refFromHref, splitSentences } from './speechText.js';

export const BLOCKS = 'h1, h2, h3, h4, h5, h6, p, li, blockquote';

/** The answer's leaf blocks, in reading order (or the root itself when it has none). */
export function leafBlocks(root) {
  const leaves = [...root.querySelectorAll(BLOCKS)].filter((el) => !el.querySelector(BLOCKS));
  return leaves.length ? leaves : [root];
}

function textOffset(block, node) {
  const range = document.createRange();
  range.setStart(block, 0);
  range.setEndBefore(node);
  return range.toString().length;
}

/** "Genesis 12 — The Call to Avraham" → "Genesis 12" */
function sourceTitle(label) {
  return normalizeForSpeech(label.split(/\s[—–-]\s/)[0]);
}

export function speechScript(root, { complete = true } = {}) {
  const blocks = leafBlocks(root);
  const items = [];
  blocks.forEach((block, blockIndex) => {
    const text = block.textContent;
    const links = [...block.querySelectorAll('a[href]')]
      .map((a) => ({ ref: refFromHref(a.getAttribute('href')), title: sourceTitle(a.textContent), at: textOffset(block, a) }))
      .filter((link) => link.ref);
    let sentences = splitSentences(text);
    const growing = !complete && blockIndex === blocks.length - 1;
    if (growing) sentences = sentences.slice(0, -1);
    sentences.forEach((sentence, i) => {
      const spoken = normalizeForSpeech(sentence.text);
      if (spoken) items.push({ kind: 'say', text: spoken, blockIndex });
      const isLast = !growing && i === sentences.length - 1;
      const inSentence = links.filter((l) => l.at >= sentence.start && (isLast || l.at < sentence.end));
      for (const link of inSentence) {
        items.push({ kind: 'offer', ref: link.ref, title: link.title, named: inSentence.length > 1 });
      }
    });
  });
  return items;
}
