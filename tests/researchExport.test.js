import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { exportFileName, exportReport, exportSources } from '../src/lib/researchExport.js';
import { PAGEINDEX_GUIDE } from '../src/lib/research.js';

const json = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf-8'));
const report = () => json('../server/research/tests/fixtures/contract/done.json').report;
// The strings as the widget words them, without the plural rules
const words = (lang) => {
  const strings = json(`../src/i18n/locales/${lang}.json`);
  return (key) => strings[`assistant.research.${key}`];
};
const en = words('en');
const hebrew = () => ({ ...report(), lang: 'he', title: 'זמן קריאת שמע של ערבית' });

test('the copy names each source and links it, and keeps the quotes, disputes and what was not found', () => {
  const { html, text, markdown } = exportReport(report(), { word: en });
  const link = '<a href="https://www.sefaria.org/Mishnah_Berakhot.1.1">Mishnah Berakhot 1:1</a>';
  assert.ok(html.includes(link));
  for (const out of [html, text, markdown]) {
    for (const part of ['The time for the evening Shema', 'מאימתי קורין את שמע בערבין', 'From when may one recite',
      en('report.translation'), 'The latest time', 'The Sages', 'Until midnight.', en('report.notfound'),
      'A source on this question before the Mishnah.', en('report.method'), 'Mishnah Berakhot 1:1', 'Torat Emet 357']) {
      assert.ok(out.includes(part), part);
    }
    assert.ok(!out.includes(en('partial.stopped')));
  }
  assert.ok(markdown.includes('[Mishnah Berakhot 1:1](https://www.sefaria.org/Mishnah_Berakhot.1.1)'));
  assert.ok(text.includes('https://www.sefaria.org/Mishnah_Berakhot.1.1'));
});

test('every block of a Hebrew report says its direction and alignment', () => {
  const { html } = exportReport(hebrew(), { word: words('he') });
  const blocks = html.match(/<(h[1-4]|p|li|ul|blockquote|div)\b[^>]*>/g);
  assert.ok(blocks.length > 8);
  for (const block of blocks) {
    assert.match(block, /dir="(rtl|ltr)"/, block);
    assert.match(block, /direction:(rtl|ltr);text-align:(right|left)/, block);
  }
  assert.match(html, /<h1 dir="rtl"[^>]*>זמן קריאת שמע של ערבית</);
  // An English translation inside it reads left to right
  assert.match(html, /<p dir="ltr"[^>]*>“From when/);
  assert.ok(html.includes('>משנה ברכות א׳:א׳</a>'));
});

test('text from the model stays text', () => {
  const evil = '<img src=x onerror=alert(1)> [a](javascript:alert(1)) *b* "q"';
  const { html, markdown } = exportReport({ ...report(), title: evil, not_found: [evil] }, { word: en });
  assert.ok(!html.includes('<img'));
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'));
  assert.ok(!markdown.includes('<img'));
  assert.ok(!/(?<!\\)\]\(javascript/.test(markdown));
  assert.ok(markdown.includes('\\*b\\*'));
});

test('a partial report says so, and a source without a version names none', () => {
  const partial = { ...report(), partial: true, partial_reason: 'stopped' };
  partial.sources = partial.sources.map((source) => ({ ...source, version: '' }));
  for (const out of Object.values(exportReport(partial, { word: en, banner: 'stopped' }))) {
    assert.ok(out.includes(en('partial.stopped')));
    assert.ok(!out.includes('Torat Emet'));
  }
});

test('the sources alone are name, link and version', () => {
  const { html, text } = exportSources(report(), { word: en });
  assert.equal(text, 'Mishnah Berakhot 1:1, Torat Emet 357\nhttps://www.sefaria.org/Mishnah_Berakhot.1.1');
  assert.match(html, /<li dir="ltr"[^>]*><a href="https:[^"]+">Mishnah Berakhot 1:1<\/a>, Torat Emet 357<\/li>/);
});

test('a file name is safe and keeps Hebrew', () => {
  assert.equal(exportFileName('זמן קריאת שמע: מתי? "ערבית"/לילה', 'md'), 'זמן קריאת שמע מתי ערבית לילה.md');
  assert.equal(exportFileName('\u200f..\u202e<|>', 'md'), 'deep-research.md');
  assert.equal(exportFileName('a'.repeat(300), 'md').length, 83);
});

test('a report searched with PageIndex says so in every form, with its guide', () => {
  const searched = { ...report(), stats: { ...report().stats, pageindex: true } };
  const out = exportReport(searched, { word: en });
  for (const form of Object.values(out)) assert.ok(form.includes(en('report.pageindex')));
  assert.ok(out.html.includes(`<a href="${PAGEINDEX_GUIDE}">${en('report.pageindex.link')}</a>`));
  assert.ok(out.markdown.includes(`[${en('report.pageindex.link')}](${PAGEINDEX_GUIDE})`));
  assert.ok(!exportReport(report(), { word: en }).text.includes(en('report.pageindex')));
});

test('a report that reached the time limit says so without naming a number', () => {
  const partial = { ...report(), partial: true, partial_reason: 'limit' };
  for (const [lang, word] of [['en', en], ['he', words('he')]]) {
    for (const out of Object.values(exportReport(partial, { word, banner: 'time_limit' }))) {
      assert.ok(out.includes(word('partial.time_limit')), lang);
      assert.doesNotMatch(word('partial.time_limit'), /[{}\d]/, lang);
    }
  }
});
