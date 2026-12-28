# Frontend (Svelte)

Web component widget for embedding the chatbot.

## Key Files

```
src/
├── main.js                      # Entry point, registers web component
├── components/
│   ├── LCChatbot.svelte         # Main widget: state, panel, conversations
│   ├── Research*.svelte         # Deep research: mode chip, run, plan, report
│   └── AskLauncher.svelte       # The closed "✦ Ask" pill
├── i18n/
│   ├── index.js                 # svelte-i18n setup and locale store wiring
│   └── locales/
│       ├── en.json              # source-of-truth strings (translated via Weblate)
│       └── he.json              # Hebrew translations
└── lib/
    ├── api.js                   # HTTP client, SSE streaming
    ├── session.js               # Session management
    ├── storage.js               # localStorage persistence
    ├── markdown.js              # Markdown rendering
    ├── research.js              # Deep research: API calls, poller, view logic
    ├── researchSession.svelte.js # Deep research: the widget's state
    ├── hostEvents.js            # chatbot:open / chatbot:launcher listeners
    ├── sheetHistory.js          # Phones: the sheet's Back-button history entry
    ├── sheetDrag.js             # Phones: drag the header down to close (action)
    ├── keyboardViewport.svelte.js # Phones: keep the sheet above the keyboard, lock page scroll
    └── chatScroll.js            # Phones: keep your place on resize, scroll to the end
```

## Commands

```bash
npm run dev      # Dev server at :5173
npm run build    # Build bundle to dist/
```

## Patterns

- **Svelte 5** with runes (`$state`, `$derived`, `$effect`)
- **One main component** - LCChatbot.svelte holds the widget's state and wires the pieces in `lib/` and `AskLauncher.svelte` together; each piece takes only the few values it needs
- **Web Component** - registered as `<lc-chatbot>` custom element
- **SSE streaming** - real-time responses via Server-Sent Events

## Analytics (GA4)

Events (`assistant_click`, `assistant_element_shown`, `assistant_message_sent`) go
through the `track()` helper in `LCChatbot.svelte`. **Never call `window.gtag`
directly** — `track()` is the only place `is_staff` and `la_version` are attached,
and analysts filter on `is_staff` to exclude internal traffic, so a bypassing event
silently skews their reports.

Label a click or impression by adding `data-feature-name` / `data-element-shown-name`
to the element; host-level listeners pick it up across the shadow-DOM boundary.

## Widget Attributes

| Attribute | Type | Required | Description |
|-----------|------|----------|-------------|
| `user-id` | string | No | Encrypted user token. Absent = logged-out visitor: requests carry `anonId` instead (`identityFields()` in `lib/api.js`), and a chat left by a logged-in user is deleted on load (`clearLoggedInChatWhenLoggedOut()` in `lib/session.js`) |
| `api-base-url` | string | Yes | Backend API URL |
| `placement` | `"left"` \| `"right"` | No | Corner placement |
| `default-open` | boolean | No | Open on load |
| `max-input-chars` | number | No | Max characters allowed in the textarea (default: 10000) |
| `max-prompts` | number | No | Max prompts per conversation before blocking (default: 100) |
| `mode` | `"floating"` \| `"panel"` | No | Display mode |
| `origin` | string | No | Origin identifier for Braintrust trace tagging |
| `is-moderator` | boolean | No | Staff flag (host sets it from `request.user.is_staff`) — shows settings gear, tags Braintrust, and emits `is_staff` on every GA4 event |
| `interface-lang` | `"en"` \| `"he"` | No | Interface language |
| `start-closed` | boolean | No | Start closed whatever the saved open state, without changing it (Sefaria's Settings page, where the panel would cover the controls); the pill still opens it |
| `hide-launcher` | `"true"` \| `"false"` | No | A logged-in user's saved "Hide Ask button" choice, from their account. Present, it wins over this browser's choice; absent (logged out), this browser's choice is used |

Bot version and prompt slugs configured via settings panel (gear icon).

## Host Events

- Dispatches `chatbot:launcher_visibility` (`detail = { hidden }`) on `document` whenever the visitor flips the "Show the Ask button" switch; Sefaria saves it to a logged-in user's profile (`settings.library_assistant_floating_button_hidden`) and passes it back as `hide-launcher`.
- Dispatches `chatbot:opened` / `chatbot:closed` on `document`, and `sefaria:bootstrap-url` for in-page navigation (always via `navigateHost()`).
- Dispatches `chatbot:message_sent` (`detail = { messageId, sessionId, toolCalls, stats }`, the user message's id, its chat, and the turn's tool calls and stats) on `document` once per answered turn, only on the success path of a send. It does not fire on Stop (`stream_cancelled`), on a failed send (that fires `chatbot:error` instead), or for the Labs plain comparison stream. Sefaria's Library Assistant Settings page listens to it to refresh the Profile.
- Listens for `chatbot:open` on `document` to open from host UI (Sefaria's mobile menu, no-results button). `detail.source` becomes the GA4 `feature_name`; an optional `detail.question` is asked in a new chat, never added to the open conversation. Without a question, when the assistant is already open (e.g. Sefaria's header pill clicked again), the panel hops twice to say "I'm here" (`lib/nudge.js`): floating hops up, docked hops toward the page; not on phones or with reduced motion.
- Listens for `chatbot:launcher` on `document`: `detail = { source, question }` relabels the closed pill with the widget's own label for that source (`search_no_results` → `assistant.floating_button.search_label`, "✦ Search with Library Assistant") and makes a click ask `question` as `chatbot:open` would (in a new chat). It asks once: later clicks with the same source and question (e.g. after closing the assistant, or on another empty tab of the same search) just reopen the assistant; `detail = null` puts the "✦ Ask" pill back. A `chatbot:open` with that same source and question (e.g. the link in Sefaria's no-results text) counts as a click on the relabelled pill, so the question is asked once whichever is clicked first.
- On phones the open sheet has its own history entry (Back closes it; `src/lib/sheetHistory.js`), marked `history.state.lcSheet === true`. A host may navigate from its own control inside the open sheet (Sefaria's Email sign-up option) by pushing its page and removing the widget: once removed, the widget leaves the next Back to the host. When Back returns to the sheet's entry and the host puts the widget back, the widget reopens the sheet and takes the entry back, so the visitor is where they left off and the next Back closes the sheet.

## Launcher

The closed widget is a "✦ Ask" pill in the corner, on phones and desktop. It is purple (`--lc-entry-bg*`, set on `.lc-chatbot-ask` in `AskLauncher.svelte`); once open, the assistant keeps the Sefaria blue theme. A reply that lands while the assistant is closed puts a badge on the pill and is announced to screen readers until the assistant is opened. The chat is rebuilt on every open, so opening lands on the start of an answer that arrived while closed, otherwise where the reader left that chat (recorded on close, so not after a reload), otherwise at the bottom (its latest message). A host can lift the closed widget above its own bottom bar by setting `--lc-launcher-bottom-offset` (a length) on `:root`; Sefaria sets it to its cookie banner's height at its mobile widths (up to 842px, where the banner is full width) until the banner is dismissed. The move always slides (0.2s), reduced motion included.

The visitor can turn the pill off from the kebab menu ("Hide Ask button" / "Show Ask button", with an eye-off / eye icon, opens a switch in a modal that reuses the feedback modal's card). It's remembered in this browser (`lc_chatbot:hide_launcher`) and, for a logged-in user, in their account (see `hide-launcher` and `chatbot:launcher_visibility`), so it follows them across devices; logging out clears this browser's copy (with the logged-in chat), so the pill shows again. The host's own entry points (Sefaria's header item and mobile menu, `chatbot:open`) still open the assistant, so the visitor can turn it back on there. A hidden pill also means no reply badge and no relabelled no-results pill (Sefaria's no-results text link still asks the search). Below the switch, one sentence with link placeholders says how to remove the assistant from Sefaria's main menu: logged out, {log_in} / {sign_up} (`/login`, `/register`, each with `?next=<this page>`); logged in, {account_settings} (`/settings/library-assistant#libraryAssistantSetting`, the on/off setting).

## Deep research

Offered only when the server says so (`POST /v2/research/capability`, asked once for a
signed-in user after the panel opens); otherwise nothing is rendered or requested beyond that.
A conversation holds a `research` item per run; the run object is the server's (see
`server/research/tests/fixtures/contract/`) and is polled until it ends. History messages with
`researchRunId` get the same item, so reopening shows the report from the run; when the run is
gone, the saved answer shows instead. Text from the model is rendered as text, never as HTML,
and a report's direction follows its own language.

## Phones

Under `FULLSCREEN_QUERY` (≤600px wide, or ≤500px tall) the widget is a full-screen sheet, not a floating/docked panel:

- Never opens on load, whatever `default-open` or saved state says. The closed launcher stays put while the page scrolls (hiding it on scroll was tried and dropped: the flicker distracted more than the button covered).
- Owns one history entry (`lib/sheetHistory.js`), so Back closes it. Its popstate listener is registered at bundle load so it runs before the host's; Sefaria loads the bundle in `<head>`. It hides a pop from the host only when the pop returns to the URL the sheet opened over; a jump further back (Back's long-press menu) closes the sheet and reaches the host. In-page links close the sheet and navigate after the pop.
- Locks page scroll. The open container is a full-screen backdrop in the panel's colour, and only the panel follows `visualViewport`, so the input stays above the keyboard and the page never flashes through while the keyboard closes. Tapping the text box makes room for the keyboard before it opens (half the screen the first time, then the keyboard height last seen in that orientation, at most 60% of the screen) and focuses it without scrolling; otherwise iOS scrolls the page to reveal the box and animates that scroll after reporting the final viewport, so the sheet dropped and climbed back. If no on-screen keyboard appears within 0.6s, the room is given back. When the text box loses focus the sheet takes the full height at once (after the tap that blurred it lands), since iOS reports the keyboard closing only ~0.5s later. Every text field is 16px (smaller makes iOS zoom).
- When the chat area changes height (keyboard opening or closing, the text box growing), the chat scrolls by the same amount, so what was just above the text box stays there; at the bottom it stays at the bottom.
- After Stop, the chat scrolls to the bottom so the stop notice shows above the restored question.
- One step up the type scale (`--lc-font-size*` redefined on `.mode-fullscreen`). Buttons are at least 44×44px, with 24px icons (22px in menus and feedback); inline links get block padding for a taller tap area.
- The header is a drag handle (grabber bar on top, buttons excluded): dragging down more than 120px, or a quick flick, closes the sheet; a shorter drag, or one the system interrupts, springs back.
- No dock mode. History covers the chat; picking a chat returns to it.
- Focus: opening moves focus to the sheet itself (`aria-modal`), not the text box, so no keyboard opens; closing returns it to the pill, or to the host button that opened it.

## i18n

User-facing strings live in `src/i18n/locales/{en,he}.json` and are looked up via `$_('key')` (svelte-i18n). Production translations are managed in Weblate at:

- `https://weblate.sefaria.org/projects/ai-chatbot/`

Adding a new string:

1. Add the key to `en.json` (source of truth).
2. Use `$_('your.key')` in templates or `get(_)('your.key')` in JS contexts.
3. Don't translate dev-facing logs/errors (e.g. anything in `lib/api.js` that the user never sees).
4. Merge to `main`; Weblate will pick up the new key and surface it for translation (target SLA: within ~5 minutes after sync).

Translation delivery convention:

- Translators edit in Weblate.
- Weblate opens PRs against `main` (no direct pushes to `main`).
- Engineers review and merge translation PRs in GitHub.

Conventions for Weblate compatibility:
- Flat dotted keys (`section.subsection.name`), grouped by UI area.
- Pass full sentences as a single key — never concatenate translated fragments. Use ICU placeholders (`{count}`, plurals) when interpolating.
- Don't reuse a key with a changed meaning. If meaning shifts, create a new key so Weblate flags it for re-translation.
- `he.json` may be empty or partial; missing keys fall back to `en.json` via `fallbackLocale: 'en'`.

The `interface-lang` attribute accepts `en` or `he` and is piped directly into the svelte-i18n locale store via `setLocale` in `src/i18n/index.js`.
