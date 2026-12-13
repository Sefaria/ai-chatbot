/**
 * Links the server rejected during an answer repair: how to recognise them in
 * rendered HTML and in the draft's markdown.
 */

/** Compare hrefs by meaning, not spelling: marked percent-encodes them, and `url|text` carries the text too. */
export function normalizeHref(href) {
  const url = String(href ?? '').split('|')[0].trim();
  try {
    return decodeURIComponent(url);
  } catch {
    return url;
  }
}

export function isRejectedHref(href, rejectedHrefs) {
  if (!href || !rejectedHrefs?.length) return false;
  const wanted = normalizeHref(href);
  return rejectedHrefs.some((rejected) => normalizeHref(rejected) === wanted);
}

/** Replace each rejected `[text](href)` (and `<href|text>`) with its plain text. */
export function stripRejectedLinks(markdown, rejectedHrefs) {
  if (!markdown || !rejectedHrefs?.length) return markdown;
  return markdown
    .replace(/<([^|>\s]+)\|([^>]+)>/g, '[$2]($1)')
    .replace(/\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (whole, text, href) =>
      isRejectedHref(href, rejectedHrefs) ? text : whole
    );
}
