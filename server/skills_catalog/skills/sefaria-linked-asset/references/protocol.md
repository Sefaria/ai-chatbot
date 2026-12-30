# The linked asset protocol (v1)

A linked asset is an interactive HTML page that opens as a panel beside a text panel in the
Sefaria reader. The two are linked: they share a **place**, a ref in the base text. Scroll the
text and the page follows; move through the page and the text follows.

## 1. The file

One self-contained HTML file. The manifest is inside it:

```html
<script type="application/json" id="sefaria-asset">
{
  "v": 1,
  "title": "The Seven Days",
  "description": "A scrolling story of creation, tied to Genesis 1.",
  "lang": "en",
  "refs": [
    { "ref": "Genesis 1:1-5", "label": "Day one" },
    { "ref": "Genesis 1:6-8", "label": "Day two" }
  ]
}
</script>
```

- Exactly one such block, valid JSON. `v` is `1`. `title` (up to 200 characters) and at least
  one ref are required; `description` (up to 1000) and `lang` are optional. At most 100 refs.
- `refs` is what the page covers. It feeds Sefaria's index and the reader's sidebar: a published
  asset is listed beside every segment its refs cover. Ranges are expanded to segments; a single
  ref may not cover more than 2,000 segments (cite chapters, not whole books).
- Sefaria checks and normalizes every ref when the file is saved. An invalid ref fails the save
  with a message that names the ref. Check refs with `validate_refs` before writing them.
- Sefaria reads the manifest from the file. Nothing outside the file can add refs to it.
- The file is stored as an immutable version. Saving again makes a new version.

## 2. The connection

The page runs in a sandboxed iframe (`sandbox="allow-scripts"`) with an opaque origin, so
origin checks are not available. The page and the reader use a private message channel:

1. The page posts `{type: "sefaria:ready", v: 1}` to `window.parent`.
2. The reader accepts it only if it came from its own iframe (`event.source`), then answers
   `{type: "sefaria:connect", v: 1}` and transfers one end of a `MessageChannel`. The target
   origin has to be `"*"` because the frame's origin is opaque; that is safe because the message
   holds no secret and the port is the capability.
3. Everything after that travels on the port.

The page accepts a connect only from `window.parent`, and only the first one. If no answer
comes (Claude's preview, a plain browser tab) the page works on its own. The shim posts
`ready` up to four times in the first few seconds, in case the reader was not yet listening;
the reader answers the first and ignores the rest.

## 3. Messages

| Direction | Message | Meaning |
|---|---|---|
| Reader to page | `{type: "init", v, theme, interfaceLang, dir, context, place}` | First message on the port. `context` is `shiur`, `sidebar` or `panel`. `place` may be null. |
| Reader to page | `{type: "place", ref, segments, cause}` | The linked text panel settled here. `cause` is `user`, `link` or `replay`. |
| Page to reader | `{type: "place", ref}` | The page is now showing this; move the linked text panel there. |
| Page to reader | `{type: "open", ref}` | Take the linked text panel to a different text. |
| Page to reader | `{type: "highlight", ref, quote, word, occurrence}` | Mark these words of one segment in the linked text panel. `word` and `occurrence` are optional. |
| Page to reader | `{type: "clear-highlight"}` | Remove this page's marks. |

What the reader does with them:

- Every incoming ref is checked and normalized; anything that fails is dropped.
- Messages are rate limited (about 10 a second) and unknown types are dropped.
- The page's `place` is ignored while a recorded shiur is replaying, and for a short time after
  the reader sent the page a `place`.
- A `highlight` is honoured only when its `ref` is written in the manifest exactly as sent, and
  is ignored while a recorded shiur is replaying. Highlights have their own limit (about 12 a
  second). A `clear-highlight` is always honoured.
- The page can only move and mark its linked panel. It gets no reader state, no URL and no data
  about the viewer.

So the page must send `place` only for the viewer's own movement, and a page that floods the
channel is cut off.

## 4. The shim

`references/shim.js`, about 2 kB, does all of the above. Paste it unchanged in a `<script>`
before your own code. It exposes `window.SefariaLink`:

```js
SefariaLink.onPlace(function (place) {   // place: {ref, segments, cause}
  // scroll or change my scene to place.ref
});
SefariaLink.setPlace("Genesis 1:6");     // only on the viewer's own scroll or click
SefariaLink.open("Rashi on Genesis 1:6:1");
SefariaLink.highlight("Genesis 1:3", "יהי אור", 1);  // segment ref, phrase, optional word, optional occurrence
SefariaLink.clearHighlight();            // remove this page's marks
SefariaLink.connected();                 // true once the reader answered
SefariaLink.info;                        // the init message (theme, dir, context...), or null
```

- `setPlace` calls made while an `onPlace` handler runs, and for half a second after (long
  enough for a smooth scroll the handler starts), are dropped, and so is a repeat of the last
  place. A page can therefore scroll itself from `onPlace` with the same code that reports the
  viewer's scrolling.
- Outside the reader every call does nothing.

## 5. Highlighting words in the text

`SefariaLink.highlight(ref, quote, word, occurrence)` marks a phrase in the linked text panel,
and optionally one word inside it more strongly. Use it to follow a sung or read text word by
word, or to point at the words a scene is about. The page sends words, never HTML or selectors.

- `ref` is **one segment** (one verse, one mishnah, one line), and it must appear in the
  manifest's `refs` written exactly the same way. A range in the manifest does not cover the
  segments inside it: with only `Genesis 1:1-5` declared, a highlight on `Genesis 1:3` is
  dropped. List every segment you highlight as its own ref, in the `normalized` form
  `validate_refs` returns. A page may declare both the range (for its scene) and the segments.
- `quote` is one or more whole words copied from that segment's **source text**, the text the
  reader shows as primary (the Hebrew or Aramaic for most of the library), in order, up to 700
  characters. Copy it from what `get_text` returned. Vowel points, cantillation marks, letter
  case and punctuation are ignored, so `יהי אור` matches `יְהִ֣י א֑וֹר`; part of a word does
  not match, and neither do words from a translation or a footnote.
- `word` (optional, from 0) is the word inside `quote` to mark more strongly. Leave it out to
  mark the phrase alone.
- `occurrence` (optional, from 0) picks which match to use when `quote` appears in the segment
  more than once. The default is the first.
- A new highlight replaces the page's last one, and the reader scrolls the linked panel to it
  if it is out of view. `highlight` does not change the page's place: call `setPlace(ref)` too
  when the text panel may be somewhere else, since a segment that is not loaded cannot be marked.
- Call `SefariaLink.clearHighlight()` when the scene ends, playback stops, or the viewer moves
  on. The reader also clears the marks when the page reloads or its text panel changes.
- A highlight that does not match (wrong segment, undeclared ref, words not found) is dropped
  silently, and clears the earlier mark when its ref is undeclared. There is no reply to check.

## 6. Where it runs

| Context | Network | Notes |
|---|---|---|
| A shiur (a class recording) | Allowed | Still sandboxed. On replay the reader moves and the link drives the page. |
| The sidebar and public pages | None | Inline everything. Sefaria may later allow a short list of trusted CDNs. |

In every context: no cookies, no storage, no pop-ups, no forms, no top navigation.
