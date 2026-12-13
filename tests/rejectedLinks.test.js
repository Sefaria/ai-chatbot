import test from 'node:test';
import assert from 'node:assert/strict';
import { isRejectedHref, stripRejectedLinks } from '../src/lib/rejectedLinks.js';

test('a rendered, percent-encoded href matches the raw rejected href', () => {
  assert.equal(isRejectedHref('https://www.sefaria.org/%D7%91%D7%A8%D7%90%D7%A9%D7%99%D7%AA.1', ['https://www.sefaria.org/בראשית.1']), true);
  assert.equal(isRejectedHref('https://www.sefaria.org/Genesis.1', ['https://www.sefaria.org/Genesis.2']), false);
});

test('a rejected entry in url|text form still matches the plain href', () => {
  assert.equal(isRejectedHref('https://www.sefaria.org/Fake.1', ['https://www.sefaria.org/Fake.1|a made-up source']), true);
});

test('stop after a rejection keeps the draft text but not the rejected links', () => {
  const draft = 'See [a made-up source](https://www.sefaria.org/Fake.1), <https://www.sefaria.org/%D7%91|Hebrew> and [Genesis](https://www.sefaria.org/Genesis.1).';
  const rejected = ['https://www.sefaria.org/Fake.1', 'https://www.sefaria.org/ב'];
  assert.equal(
    stripRejectedLinks(draft, rejected),
    'See a made-up source, Hebrew and [Genesis](https://www.sefaria.org/Genesis.1).'
  );
});
