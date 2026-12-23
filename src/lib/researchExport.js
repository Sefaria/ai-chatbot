/**
 * A report as something to take away: rich text, plain text and Markdown from one list of its
 * blocks, so the three always say the same. All text of the model is escaped.
 */
import { PAGEINDEX_GUIDE, distinct, labelOf, refLink } from './research.js';

/** The direction of the first letter, as dir="auto" reads it; `fallback` when there is none. */
function dirOf(text, fallback) {
  const letter = text.match(/[A-Za-z\u00c0-\u024f\u0591-\u08ff]/)?.[0];
  if (!letter) return fallback;
  return letter >= '\u0591' ? 'rtl' : 'ltr';
}

/** How the sources of `report` are named and where they lead. */
function sourcesOf(report, lang, base) {
  return (ref) => {
    const source = report.sources.find((item) => item.ref === ref) ?? { ref };
    return { name: labelOf(source, lang), href: refLink(ref, report.sources, lang, base).href, version: source.version ?? '' };
  };
}

const listed = (report, lang, base) => {
  const named = sourcesOf(report, lang, base);
  return distinct(report.sources, lang).map((source) => named(source.ref));
};

/**
 * The report's blocks, in the order it is read. A block is { tag, runs }, a run being text or
 * a source to link; `items` are the entries of a list.
 */
function blocks(report, { word, banner, limitMinutes, base, lang }) {
  const named = sourcesOf(report, lang, base);
  const cites = (refs = []) => (refs.length
    ? [' (', ...refs.flatMap((ref, i) => [...(i ? ['; '] : []), named(ref)]), ')']
    : []);
  const block = (tag, ...runs) => ({ tag, runs });
  const entry = (item) => (item.kind === 'quote'
    ? [
        block('quote', item.text),
        block('p', '— ', named(item.ref)),
        ...(item.translation
          ? [block('p', `“${item.translation}” (${item.translated_by === 'assistant'
              ? word('report.translation')
              : item.translated_by || word('report.translation.library')})`)]
          : [])
      ]
    : [block('p', item.text, ...cites(item.refs))]);

  return [
    block('h1', report.title),
    ...(banner ? [block('p', word(`partial.${banner}`, { max: limitMinutes }))] : []),
    ...(report.short_answer.length ? [block('h2', word('report.short')), ...report.short_answer.flatMap(entry)] : []),
    ...(report.findings.length
      ? [block('h2', word('report.findings')),
          ...report.findings.flatMap((finding) => [block('h3', finding.heading), ...finding.items.flatMap(entry)])]
      : []),
    block('h2', word('report.disagreements')),
    ...(report.disagreements.length
      ? report.disagreements.flatMap((dispute) => [
          block('h3', dispute.topic),
          { tag: 'list', items: dispute.positions.map((p) => [`${p.holder}: ${p.text}`, ...cites(p.refs)]) }
        ])
      : [block('p', word('report.nodispute'))]),
    block('h2', word('report.notfound')),
    ...(report.not_found.length
      ? [{ tag: 'list', items: report.not_found.map((line) => [line]) }]
      : [block('p', word('report.notfound.none'))]),
    block('p', word('report.notfound.note')),
    block('h2', word('report.sources.title')),
    { tag: 'list', items: listed(report, lang, base).map(sourceRuns) },
    block('p', word('report.method')),
    ...(report.stats?.pageindex
      ? [block('p', word('report.pageindex'), ' ', { name: word('report.pageindex.link'), href: PAGEINDEX_GUIDE })]
      : [])
  ];
}

const sourceRuns = (source) => [source, ...(source.version ? [`, ${source.version}`] : [])];

const escapeHtml = (text) => String(text)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

const textOf = (runs) => runs.map((run) => (typeof run === 'string' ? run : run.name)).join('');

const htmlRuns = (runs) => runs.map((run) => (typeof run === 'string'
  ? escapeHtml(run)
  : `<a href="${escapeHtml(run.href)}">${escapeHtml(run.name)}</a>`)).join('');

// Word and Docs keep the style where they drop the attribute, so both are written
const directed = (tag, dir, inner) =>
  `<${tag} dir="${dir}" style="direction:${dir};text-align:${dir === 'rtl' ? 'right' : 'left'}">${inner}</${tag}>`;

function toHtml(list, fallback) {
  const element = (tag, runs) => directed(tag, dirOf(textOf(runs), fallback), htmlRuns(runs));
  return list.map((block) => {
    if (block.tag === 'list') return directed('ul', fallback, block.items.map((runs) => element('li', runs)).join(''));
    if (block.tag === 'quote') return directed('blockquote', dirOf(textOf(block.runs), fallback), element('p', block.runs));
    return element(block.tag, block.runs);
  }).join('\n');
}

const toText = (list) => list.map((block) => (block.tag === 'list'
  ? block.items.map((runs) => `• ${textOf(runs)}`).join('\n')
  : textOf(block.runs))).join('\n\n');

// As the server's report.py writes it for chat history
const escapeMarkdown = (text) => String(text).replace(/\s+/g, ' ').trim()
  .replace(/([\\`*_[\]#|~@])/g, '\\$1')
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/^([-+=])/, '\\$1')
  .replace(/^(\d+)([.)])/, '$1\\$2');

const markdownUrl = (url) => url.replace(/\(/g, '%28').replace(/\)/g, '%29').replace(/ /g, '%20');

const markdownRuns = (runs) => runs.map((run) => (typeof run === 'string'
  // Each piece on its own, so that the spaces between them stay
  ? `${/^\s/.test(run) ? ' ' : ''}${escapeMarkdown(run)}${/\s$/.test(run) ? ' ' : ''}`
  : `[${escapeMarkdown(run.name)}](${markdownUrl(run.href)})`)).join('');

const MARKS = { h1: '# ', h2: '## ', h3: '### ', quote: '> ', p: '' };

const toMarkdown = (list) => `${list.map((block) => (block.tag === 'list'
  ? block.items.map((runs) => `- ${markdownRuns(runs)}`).join('\n')
  : `${MARKS[block.tag]}${markdownRuns(block.runs)}`)).join('\n\n')}\n`;

/**
 * { html, text, markdown } of a report, in the report's language. `word(key, values)` words
 * `assistant.research.<key>` in it; `banner` is why it is partial, or null. The text carries
 * the links after the sources' list, where a link can't hide behind a name.
 */
export function exportReport(report, { word, banner = null, limitMinutes = 0, base = undefined }) {
  const lang = report.lang === 'he' ? 'he' : 'en';
  const list = blocks(report, { word, banner, limitMinutes, base, lang });
  const links = listed(report, lang, base).map((s) => `${s.name}: ${s.href}`).join('\n');
  return {
    html: toHtml(list, lang === 'he' ? 'rtl' : 'ltr'),
    text: `${toText(list)}\n\n${links}`,
    markdown: toMarkdown(list)
  };
}

/** { html, text } of the sources alone: name, link and version when known. */
export function exportSources(report, { base = undefined } = {}) {
  const lang = report.lang === 'he' ? 'he' : 'en';
  const sources = listed(report, lang, base);
  return {
    html: toHtml([{ tag: 'list', items: sources.map(sourceRuns) }], lang === 'he' ? 'rtl' : 'ltr'),
    text: sources.map((s) => `${textOf(sourceRuns(s))}\n${s.href}`).join('\n\n')
  };
}

/** The HTML as a page of its own, for printing. */
export const printablePage = (html, { title, lang }) => `<!doctype html>
<html lang="${lang}" dir="${lang === 'he' ? 'rtl' : 'ltr'}"><head><meta charset="utf-8"><title>${escapeHtml(title)}</title>
<style>body{font:12pt/1.5 'Frank Ruhl Libre','Taamey Frank',Georgia,serif;margin:0}h1{font-size:18pt}h2{font-size:14pt}h3{font-size:12pt}
h1,h2,h3{break-after:avoid}blockquote{margin:0;padding-inline:16pt}a{color:inherit}</style></head><body>
${html}
</body></html>`;

/** The title as a file name: letters of any script, without what a file system refuses. */
export function exportFileName(title, extension) {
  const name = String(title)
    // Control and direction marks could disguise the extension
    .replace(/[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g, '')
    .replace(/[\\/:*?"<>|]+/g, ' ')
    .replace(/\s+/g, ' ')
    .replace(/^[\s.]+|[\s.]+$/g, '')
    .slice(0, 80)
    .trim();
  return `${name || 'deep-research'}.${extension}`;
}
