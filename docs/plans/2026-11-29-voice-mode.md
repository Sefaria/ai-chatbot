# Voice mode for the Library Assistant on mobile web

Status: POC on branch `la-voice` (cauldron `la-voice`). Not for merge as is; see [POC](#poc) for what it does differently from the design.

## Goal

A phone user taps a mic, asks a question out loud, and hears the answer. When the answer cites a source, the assistant offers to read it, and does if the user says yes. Leaving voice mode leaves an ordinary chat: every question and answer is in the conversation, as if typed.

## The experience

1. **Enter.** A mic button sits in the input bar in place of Send while the text box is empty (phones only, supported browsers only). The first time, the browser asks for the microphone and one line says speech is handled by the browser's speech service.
2. **Listen.** A short tone; the input bar becomes the voice bar. A live caption shows the words as they're heard.
3. **Submit when it feels right.** The user stops talking; a ring around the orb fills over about a second, and the question is sent with a tone. It appears in the chat like a typed message.
4. **Think.** The orb pulses. If no answer has started after 3s, it says "Looking in the library" once, then a soft tick every 6s, so an eyes-free user knows it's still working.
5. **Speak.** Reading starts at the first complete paragraph of the streaming answer, not at the end. The paragraph being read is highlighted in the chat.
6. **Offer.** After a sentence or list item that contains a source link, it asks **"Want me to read it?"** and listens for 3 seconds, with a ring counting down and a large "Read it" button. "Yes" (or a tap) reads the source, then the answer continues where it stopped. Silence or "no" continues at once.
7. **Loop.** After the answer (its follow-up suggestions included), a tone, and it listens for the next question.
8. **Exit.** X, closing the sheet, or locking the phone. Audio stops, the mic closes, the input bar is back. Nothing else changes.

## States

```
          tap mic
 idle ───────────────► listening ──(endpoint)──► thinking ──(first block)──► speaking
  ▲                      ▲   │                                               │   ▲
  │ 16s silence          │   └─ tap orb = send now                           │   │
  └──────────────────────┤                                       link sentence│   │ no / silence / done
                         │                                                    ▼   │
                         │                                                 offering ──yes──► reading source
                         │                                                                        │
                         └───────────────────── answer finished ◄─────────────────────────────────┘
 any state ──(X, sheet closed, page hidden, error)──► exit
```

Tap the orb while speaking: stop and listen (barge-in by touch).

## Decisions

### Engines: the browser's Web Speech API, both ways (v1)

`SpeechRecognition` (`webkitSpeechRecognition`) to listen, `speechSynthesis` to speak.

- **Why:** no backend work, no per-use cost, no audio through our servers. It ships in the widget alone.
- **Cost:** quality varies by device; Hebrew voices are mediocre; Android beeps whenever the mic opens; audio goes to Google (Chrome) or Apple (Safari) for recognition.
- **Show the mic only when** both APIs exist and a voice for the language is installed (voices load asynchronously; wait for `voiceschanged`). That hides it in Firefox Android and in-app browsers that lack the APIs, rather than failing after the tap.
- Server-side speech is Phase 2 (below), if usage justifies it.

### Listening: when to submit

Heuristic endpointing, no model call (a model call would add latency to every turn):

| Rule | Value |
|---|---|
| Silence after the last recognized word, sentence looks complete | 1.2s |
| Recognizer marks the result final and it ends in "?" | 0.8s |
| Last word is a hanging word (`and, or, but, the, a, of, about, to, with, what, which, like, um, uh, so`; `ו, של, על, את, מה, אם, או, אבל, אז`) | 2.5s |
| Minimum to send | 2 words |
| Hard cap | 30s of speech or `max-input-chars` |
| Nothing heard | at 8s say "Still listening" once; at 16s close the mic and show "Tap to talk" (no hot mic, less battery) |

- Silence timers reset on every interim result. The ring shows the countdown, so the user sees it's about to send.
- Tap the orb to send immediately. "Cancel" / "never mind" / "בטל" alone clears the caption and keeps listening. "Exit voice mode" exits.
- Android's recognizer ends by itself after silence; while still listening, restart it.
- The endpointing rules are a pure function (`endpointing.js`), so tuning them is a one-file change with tests.

### Thinking

A tone on send; "Looking in the library" once at 3s; a soft tick every 6s. No narration of tool calls: it would be chatty and repeat what the answer says.

### Speaking the answer

- **Source:** the raw streamed text (`request.streamingMarkdown`), not the paced on-screen word-fade playback, which lags. Parse it with `renderMarkdown` + `DOMParser` into blocks (`h3`, `h4`, `p`, `li`). A block is ready once a later block has started or the turn has ended. When the final message arrives, the rest of the queue comes from it.
- One utterance per sentence. Chrome cuts long utterances (~15s), and sentences give clean points for offers, pause and skip.
- **Normalize for speech:** `Genesis 12:3` → "Genesis 12, 3"; ranges `1:1-3` → "1, 1 to 3"; `—` → a pause; drop URLs, emoji, markup. All headings, paragraphs, quotes and the sign-off are read.
- Highlight the block being read; keep it in view unless the user has scrolled away (same rule as `chatScroll.js`).

### Offers: "Want me to read it?"

- One offer per Sefaria text link (`a.response-link`, or any link to a Sefaria text), placed **after** the sentence or list item that holds it, never mid-sentence.
- One link in the sentence: "Want me to read it?" Several: one offer each, naming it: "Want me to read Rashi on Genesis 1, 1?"
- **The 3 seconds start when the mic is live** (`audiostart`), not when the question finishes: opening the recognizer takes 0.3–1s on phones. If speech began before the deadline, wait up to 1.5s more for the words.
- **Yes:** yes, yeah, yep, sure, ok, okay, please, go ahead, read it, uh huh; כן, בטח, סבבה, יאללה, תקרא. Matched on interim results, so it reacts in a few hundred ms. **No:** no, skip, next, לא, דלג, הבא, or silence: continue at once.
- The "Read it" button covers noisy rooms and people who'd rather tap.
- A ref already read in this answer is not offered again.
- **Prefetch** the source text when its link first appears in the stream, so "yes" reads without a wait.

### Reading the source

- Ref: the link's path (`https://www.sefaria.org/Genesis.12.1` → `Genesis.12.1`), decoded.
- Text: `GET https://www.sefaria.org/api/v3/texts/{ref}?version=english|hebrew&return_format=text_only` (returns `Access-Control-Allow-Origin: *`, so it works from cauldrons and local dev too). Flatten nested arrays (ranges, Talmud).
- Language: the answer's language. English → the default English translation; Hebrew → the Hebrew text.
- Hebrew clean-up: strip cantillation (U+0591–U+05AF) and meteg; maqaf → space; sof pasuk → period. Keep vowels unless testing shows a voice reads worse with them.
- **The Divine Name:** never sent to the speech engine as written. יהוה (any pointing) → "השם"; English "GOD" / "LORD" → lowercase so it isn't spelled out. See open question 1.
- **Length cap:** the whole ref if it's 80 words or fewer (one to three verses). Otherwise whole segments up to 80 words, then "That's the beginning; the rest is in the chat." Chapter and daf links (`Genesis 12`, `Sanhedrin 72b`) hit this cap.
- Spoken as: the ref ("Genesis 12, 1"), the text, a tone, then the answer resumes.
- On failure: "I couldn't load that one," and continue.

### Language

- Listening language: the interface language at first, then the language of the user's last question. A small "EN | עב" switch in the voice bar overrides it (one recognizer can't hear both).
- Spoken prompts ("Want me to read it?") use the language of the answer being read, not the interface language. All prompts are i18n keys in `en.json` / `he.json`.

### Phone constraints

- **Unlock on the tap.** iOS allows audio and speech only from a user gesture. The mic tap, synchronously: starts recognition, speaks an empty utterance (unlocks `speechSynthesis`), resumes the `AudioContext` used for tones. Everything after runs without gestures.
- **Never listen while speaking.** Stop recognition before every utterance: on iOS an open mic routes speech to the earpiece at low volume, and the mic would hear the assistant. Barge-in is by tap.
- **Screen Wake Lock** while in voice mode, released on exit (where supported).
- **Page hidden** (lock, app switch, call): exit. iOS stops speech in the background anyway; a clean exit beats resuming mid-sentence.
- Voice mode never focuses the text box, so no keyboard.

### UI

- The **voice bar replaces the input bar**, not the whole sheet: the chat stays visible above it, rendered exactly as in text mode.
- Bar: state orb (centre, 72px, the countdown ring lives on it), caption line under it, Pause/Resume on the left while speaking, X on the right. During an offer the orb reads "Read it" and the whole orb is the button. 44px minimum targets, as elsewhere on phones.
- Orb tap: listening → send now; speaking → stop and listen; idle → listen.
- `prefers-reduced-motion`: static orb states, no pulse.
- Accessibility: the bar is a labelled region; state changes ("Listening", "Thinking") go to the existing polite live region, but answer text does not (a screen reader would talk over the speech).

### Exit: back to normal

- Triggers: X; "exit voice mode"; the sheet closing (X, drag, Back); page hidden; a link tapped; new chat or chat switched; mic permission denied or revoked.
- Effects: `speechSynthesis.cancel()`, recognition aborted, wake lock released, tones suspended, timers cleared, highlight removed, input bar restored without focus.
- An answer still streaming is **not** cancelled; it finishes silently in the chat.
- Words heard but not yet sent become the text box draft, so nothing is lost.
- Nothing about voice mode survives a reload.

### Analytics

Through `track()` only (it adds `is_staff` and `la_version`):

- `assistant_voice` with `action`: `enter`, `exit` (`reason`, `duration_s`, `questions`), `offer_shown`, `offer_accepted` (`method: voice|tap`), `source_failed`.
- `assistant_message_sent` gains `input_method: voice` and `submit: auto|tap`.
- Braintrust: `inputMethod: 'voice'` in the request context, for filtering traces. This is the only server-side change in v1; the prompt is unchanged, so the transcript reads the same as text mode.
- GA4 exports to BigQuery `sefaria-analytics-442219`; the key numbers are offer acceptance rate and questions per voice session.

## Code

```
src/lib/voice/
  speechIO.js          Web Speech wrapper: listen(), speak() → Promise, cancel(), unlock(), isSupported(lang).
                       The one seam tests replace.
  endpointing.js       pure: (transcript, msSinceChange, isFinal, lang) → 'wait' | 'submit'
  speechScript.js      pure: answer HTML → [{ kind: 'text', text, block } | { kind: 'offer', ref, label }];
                       normalizeForSpeech(text, lang)
  sourceText.js        fetch, clean, Divine Name, cap → speakable string
  voiceMode.svelte.js  the state machine, timers, wake lock, analytics calls
src/components/VoiceBar.svelte
```

`LCChatbot.svelte` adds the mic button, swaps `VoiceBar` in for the input bar, and gives it three things: `ask(text)` (calls `handleSend({ source: 'voice' })` with the text), the current turn's raw stream text plus a done signal, and an exit call on sheet close and page hide. Following the mobile-web split, the logic stays out of `LCChatbot.svelte`.

## Testing

- **Pure modules** (endpointing, speech script, source clean-up and cap): `node --test`, built in, no new dependency.
- **e2e** (Playwright): `addInitScript` installs fake `SpeechRecognition` and `speechSynthesis` the test drives. The mocked chat server (`e2e/support/mockChatServer.js`, still a stub, so this builds it out) answers with two source links; the texts API is a mocked route. Scenarios: auto-submit after silence; hanging word waits; offer spoken after the link's sentence; "yes" inside 3s reads the source, then the answer resumes; silence continues; tap "Read it"; exit mid-answer restores the input bar and keeps the answer streaming; unsent words become the draft. Selectors only in `e2e/pages/assistantPage.js`.
- **Devices, by hand:** iPhone Safari (iOS 17, 18), Chrome Android (Pixel), Samsung Internet; English and Hebrew; ringer switch off; Bluetooth headphones; a noisy room; locking the phone mid-answer.

## Build order

1. `speechIO` + endpointing: listen and submit, no speech out. Dogfood on phones to tune the timings.
2. Speech script, speaking, highlight, pause, exit.
3. Offers, prefetch, source reading.
4. Tones, wake lock, language switch, analytics, i18n, e2e.

## POC

Built on `la-voice`, against this design, with these differences (decided while building):

- **Speaks the stream, sentence by sentence** (changed 2026-11-29 after the first phone test, at Michael's request; the first version waited for the whole answer). Each pass parses the raw `partial` text so far and says the next sentence once a later one has begun, so what's been said never changes as the text grows. An unfinished tag or link at the end is ignored (its URL's dots would read as sentence ends). The stream also carries any narration the model writes before a tool call, and nothing marks where the final answer starts, so narration would be spoken too; the voice prompt asks for none.
- **Short answers for voice questions** (Michael, 2026-11-29: get to a link quickly). When the request's `source` is `voice`, the server adds a "Voice mode" section to the prompt (`VOICE_MODE_SECTION` in `prompt_fragments.py`): at most two short sentences, about 40 words, with one link to the single most relevant verse or short passage in the first sentence, and no narration.
- **No logged-out limit on the la-voice cauldron** (Michael, 2026-11-29). The limit comes from Sefaria's remote config, which feature cauldrons share, so the server exempts requests from `la-voice.cauldron.sefaria.org` instead (`NO_LIMIT_HOSTS` in `anon_access.py`). A browser that already hit the limit there keeps the login prompt until its site data is cleared.
- **No Pause button.** `speechSynthesis.pause()` is unreliable on Android. Tapping the orb stops the speech and listens.
- **"Still listening" is shown, not spoken**: speaking it would mean closing the mic.
- **Recognition errors that retrying won't fix get their own message, with the browser's code and message shown** (POC, to diagnose phones we can't reach). First phone test (iPhone, Safari, microphone allowed for the site) got "microphone blocked" because `not-allowed` and `service-not-allowed` shared one message. `service-not-allowed` means the speech service itself is unavailable; on iPhone, Safari's recognition runs on Siri/Dictation.
- **If the browser won't reopen the mic without a tap** (to check on iOS), voice mode falls back to "Tap to talk" rather than failing; an offer can still be accepted with the button.
- **Hebrew strings are in `he.json` directly**, so Hebrew users hear Hebrew prompts in the POC. Weblate owns them if this ships.
- The Divine Name: "השם" / "Hashem" (open question 1's default). No first-use privacy line yet (open question 4).
- The question is sent with `source: 'voice'` (Braintrust context), and `assistant_message_sent` gains `input_method`.
- Tests: `tests/voice.test.js` (pure modules) and `e2e/voice-mode.spec.js` with fake speech (`e2e/support/fakeSpeech.js`). The e2e passes in Chromium, locally and in CI. The Safari engine is untested: CI runs Playwright in Chrome only, and WebKit couldn't be downloaded in the build session.

## Phase 2 (only if usage earns it)

- Server speech, streamed: better Hebrew and pointed-text pronunciation, and an open mic with echo cancellation (`getUserMedia`), so the user can interrupt by voice. Note: Text-to-Speech is disabled in GCP project `development-205018`.
- Semantic endpointing (a fast model judges whether the question is complete) for long, hesitant questions.
- Answers shaped for listening (shorter, fewer lists) when `inputMethod` is voice.
- Speaking-rate control; desktop.

## Open questions

1. **The Divine Name** when reading sources: "Hashem" (default here) or "Adonai"? Product and content call.
2. **Offer fatigue:** an answer with five sources asks five times. Keep the full phrase each time, or shorten to "Read it?" after the first?
3. **Hebrew for English conversations:** read the Hebrew verse before the translation? Default: translation only.
4. **Privacy copy:** browser recognition sends audio to Google or Apple. The first-use line needs a legal read.
5. **Logged-out users:** same limits as text; when the limit is reached, speak the limit message and exit. Confirm.
