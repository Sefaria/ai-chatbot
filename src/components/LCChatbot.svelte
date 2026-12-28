<svelte:options customElement="lc-chatbot" />

<script>
  import { designSystemCss, fetchPreviewCss } from '../lib/designSystem.js';
  import { waitForTurn } from '../lib/turnOutcome.js';
  import { settingsHref } from '../lib/settingsLink.js';
  import { withStoppedTurns } from '../lib/stoppedTurns.js';
  import stopIcon from '../assets/stop-square.svg';
  import { getStorage, setStorage, removeStorage, STORAGE_KEYS } from '../lib/storage.js';
  import { getOrCreateSession, updateSessionActivity, generateMessageId, plainSessionIdFor, getOrCreateAnonId, clearLoggedInChatWhenLoggedOut } from '../lib/session.js';
  import {
    sendMessageStream,
    cancelStream,
    loadHistory,
    fetchPromptDefaults,
    sendFeedback,
    loadConversationList,
    loadConversation,
    renameConversation,
    deleteConversation,
    identityFields,
    claimAnonChats,
    fetchPersonalizationState
  } from '../lib/api.js';
  import { flushSync, tick, untrack } from 'svelte';
  import { fade, fly } from 'svelte/transition';
  import { renderMarkdown } from '../lib/markdown.js';
  import { pushSheetEntry, popSheetEntry, hasSheetEntry, forgetSheetEntry, isOnSheetEntry, adoptSheetEntry } from '../lib/sheetHistory.js';
  import { keyboardViewport } from '../lib/keyboardViewport.svelte.js';
  import { sheetDrag } from '../lib/sheetDrag.js';
  import { keepAnchorOnResize, pinChatToBottom } from '../lib/chatScroll.js';
  import { listenToHost, LAUNCHER_LABELS } from '../lib/hostEvents.js';
  import { nudge } from '../lib/nudge.js';
  import AskLauncher from './AskLauncher.svelte';
  import HeaderButton from './HeaderButton.svelte';
  import Tooltip from './Tooltip.svelte';
  import { tooltip } from '../lib/tooltip.js';
  import TopicAppetizer from './TopicAppetizer.svelte';
  import LocationTag from './LocationTag.svelte';
  import Accordion from './Accordion.svelte';
  import ResearchChip from './ResearchChip.svelte';
  import ResearchIcon from './ResearchIcon.svelte';
  import ResearchMap from './ResearchMap.svelte';
  import ResearchReport from './ResearchReport.svelte';
  import ResearchRun from './ResearchRun.svelte';
  import DictationButton from './DictationButton.svelte';
  import { createResearch } from '../lib/researchSession.svelte.js';
  import { historyStatusKey, viewOf } from '../lib/research.js';
  import { rememberedRuns } from '../lib/researchWallet.js';
  import { hasMap } from '../lib/researchMap.js';
  import { setLocale, _, getThinkingMessageKeys, getThinkingLabelKey } from '../i18n/index.js';
  import { get } from 'svelte/store';

  const DEFAULT_MAX_PROMPTS = 100;
  const DEFAULT_MAX_INPUT_CHARS = 10000;
  const HISTORY_PANEL_WIDTH = 220;
  const HISTORY_PAGE_SIZE = 20;
  const HISTORY_TITLE_MAX_LENGTH = 64;
  const THINKING_MESSAGE_MIN_MS = 4500;
  const THINKING_MESSAGE_MAX_MS = 6500;
  const THINKING_MESSAGE_FADE_MS = 600;
  // Hanukkah: the dreidel replaces the ✦ and the thinking lines switch to the Hanukkah set.
  // Set to false after Hanukkah 2026.
  const HANUKKAH_ON = false;
  // The release version of the deployed chatbot, used to tag analytics events with the build that produced them.
  // CI passes the version into the Docker build, and Vite bakes it in at build time.
  // In local dev there is no version, so fall back to null and gtag omits the field instead of sending an empty value.
  const APP_VERSION = import.meta.env.VITE_APP_VERSION || null;

  // Props (attributes)
  let {
    'user-id': userId = '',
    'api-base-url': apiBaseUrl = '',
    'default-open': defaultOpen = true,
    mode: modeProp = 'floating',
    'max-input-chars': maxInputChars = DEFAULT_MAX_INPUT_CHARS,
    'max-prompts': maxPrompts = DEFAULT_MAX_PROMPTS,
    origin: originProp = '',
    'is-moderator': isModeratorAttr = false,
    // The host's free-answer limit for logged-out visitors, for analytics only:
    // the chat server enforces the limit.
    'anon-free-answers': anonFreeAnswersAttr = null,
    // The logged-in user's saved "Hide Ask button" choice ("true"/"false"), from their
    // account. Absent (logged out, or a host that doesn't save it): this browser's choice.
    'hide-launcher': hideLauncherAttr = null,
    'interface-lang': interfaceLang = 'en',
    // The microphone goes with deep research: the host can switch it on without it ("true")
    // or off altogether ("false")
    dictation: dictationAttr = null,
    // The host page needs its own space (Sefaria's Settings page): start closed, whatever the saved
    // state says, without changing it. The pill still opens the assistant.
    'start-closed': startClosedAttr = false,
    // A Sefaria/design-system branch or commit to preview on top of the bundled tokens. Only
    // non-production hosts pass it (see src/lib/designSystem.js).
    'design-system-preview': designSystemPreview = ''
  } = $props();

  let designSystemPreviewCss = $state('');
  $effect(() => {
    const ref = designSystemPreview;
    let current = true;
    designSystemPreviewCss = '';
    if (ref) {
      fetchPreviewCss(ref).then((css) => {
        if (current) designSystemPreviewCss = css;
      });
    }
    return () => {
      current = false;
    };
  });

  // The attribute arrives uncoerced — it can be a boolean or a string, and "false"
  // is truthy. Normalize here; consumers read isModerator, never the raw attribute.
  let isModerator = $derived(!!isModeratorAttr && isModeratorAttr !== 'false');
  // A bare attribute arrives as "" and counts as set; absent, false or "false" does not.
  let startClosed = $derived(startClosedAttr != null && startClosedAttr !== false && startClosedAttr !== 'false');

  // GA4 custom dimensions are text.
  let isStaff = $derived(isModerator ? 'true' : 'false');

  // No user-id means a logged-out visitor: chat history, New chat and the
  // opt-out link are for logged-in users only.
  let isLoggedIn = $derived(!!userId);

  // A logged-out visitor who used up their free answers sees the login prompt
  // in place of the text box. Kept in localStorage, so a reload, a later visit
  // or another tab still shows it. Logged-in users never see it.
  let anonLimitReached = $state(false);
  let loginRequired = $derived(!isLoggedIn && anonLimitReached);

  // The host's free-answer limit, or undefined when it passes none. An attribute is text.
  function hostFreeAnswers() {
    return anonFreeAnswersAttr == null ? undefined : Number(anonFreeAnswersAttr);
  }

  // For analytics: free answers a logged-out visitor has left before a send.
  // The last answer's count (kept in localStorage, so other tabs' answers count),
  // or the host's limit before any answer. Undefined when logged in or unknown.
  function promptsLeft() {
    if (isLoggedIn) return undefined;
    if (anonLimitReached) return 0;
    const remaining = getStorage(STORAGE_KEYS.ANON_RESPONSES_REMAINING, null);
    if (typeof remaining === 'number') return remaining;
    return hostFreeAnswers();
  }

  function track(event, params = {}) {
    if (typeof window.gtag !== 'function') return;
    window.gtag('event', event, { ...params, is_staff: isStaff, la_version: APP_VERSION });
  }

  function trackAssistantClick(featureName) {
    track('assistant_click', { feature_name: featureName });
  }

  // State
  let mode = $state('floating');
  let isOpen = $state(false);
  let messages = $state([]);
  let inputText = $state('');
  let sendingSessionIds = $state({});
  let activeRequests = $state({});
  let conversationDrafts = $state({});
  let conversationNavigation = 0;
  let stopErrors = $state({});
  // Lab compare: the plain arm can outlive the main turn, so it is tracked by chat until it settles.
  let plainArms = $state({});
  let isCurrentSessionStopping = $derived(!!(activeRequests[sessionId]?.stopping || plainArms[sessionId]?.stopping));
  let isLoadingHistory = $state(false);
  // A chat picked in History is loading: the open one hides meanwhile (see openConversation)
  let isOpeningConversation = $state(false);
  let visibleMessages = $derived(isOpeningConversation ? [] : messages);
  // Only the server can say a session has older messages, so assume none until it does
  // (a new chat, a logged-out visitor, or messages carried over after logging in)
  let hasMoreHistory = $state(false);
  let sessionId = $state('');
  let panelWidth = $state(300);
  let panelHeight = $state(456);
  let isResizing = $state(false);
  let resizeEdge = $state(null);

  let appetizerData = $state(null);

  // Streaming UX: the final answer shows as the server sends it, word by word,
  // each new word fading in. Per-turn bookkeeping (queue, timers, played text)
  // lives on the request object in activeRequests so concurrent sends across
  // different sessions never share state; these top-level vars only mirror
  // whichever request belongs to the currently foregrounded session.
  const WORD_FADE_MS = 400;
  // Sentinel the server inlines into the delta stream the instant a tool call
  // opens (see sdk_runner.py's TOOL_WAIT_MARKER). Travels through the same
  // timed word-reveal queue as real text, so the shimmer toggles exactly when
  // playback reaches that point -- not whenever the network event arrives.
  const TOOL_WAIT_MARKER = '';
  let streamingMarkdown = $state('');
  let streamEl = $state(null);
  let streamTextDone = $state(false);
  // Shimmers "Synthesizing response" while playback is at a tool-wait marker;
  // static while real words are actively being revealed.
  let toolWaitActive = $state(false);
  // Thumbs show as soon as the streamed text ends, before the final message
  // (and its traceId) arrives; a click is held under this id until then.
  const PENDING_FEEDBACK_ID = 'pending-streamed-answer';
  let pendingFeedback = $state(null);
  const TOPICS_APPEAR_MS = 250;
  // Before the answer starts streaming, "Synthesizing response" stays up for
  // at least this long; text that arrives sooner is held until then.
  const SYNTHESIZING_MIN_MS = 1000;

  function hasOpenMarkup(text) {
    if (text.lastIndexOf('[') > text.lastIndexOf(']')) return true;
    if (text.lastIndexOf('](') > text.lastIndexOf(')')) return true;
    return (text.split('**').length - 1) % 2 === 1;
  }

  function topicsAppearMs() {
    return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : TOPICS_APPEAR_MS;
  }

  $effect(() => {
    if (!streamEl) return;
    streamEl.innerHTML = renderMarkdown(streamingMarkdown);
    const activeRequest = activeRequests[sessionId];
    if (activeRequest) fadeInNewWords(streamEl, activeRequest);
  });

  // The streamed HTML is re-rendered on every update, so each word keeps the
  // time it first appeared and resumes its fade from there (negative delay).
  // Reveal times live on the request (not a local var) so a word's fade only
  // restarts if it was never shown to begin with (e.g. this session was
  // backgrounded for the whole time it streamed in).
  function fadeInNewWords(root, request) {
    const wordRevealTimes = (request.wordRevealTimes ??= []);
    const now = performance.now();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const textNodes = [];
    while (walker.nextNode()) textNodes.push(walker.currentNode);
    let wordIndex = 0;
    for (const node of textNodes) {
      const frag = document.createDocumentFragment();
      let hasFadingWord = false;
      for (const part of node.data.split(/(\s+)/)) {
        if (!part.trim()) {
          frag.append(part);
          continue;
        }
        const age = now - (wordRevealTimes[wordIndex] ??= now);
        wordIndex++;
        if (age >= WORD_FADE_MS) {
          frag.append(part);
          continue;
        }
        const span = document.createElement('span');
        span.className = 'lc-word-fade';
        span.style.animationDelay = `-${Math.round(age)}ms`;
        span.textContent = part;
        frag.append(span);
        hasFadingWord = true;
      }
      if (hasFadingWord) node.replaceWith(frag);
    }
  }

  let thinkingMessageKey = $state('assistant.loading.initial');
  let thinkingMessageIndex = $state(-1);
  let thinkingMessageKeys = []; // filled by startThinkingMessages()
  let isThinkingMessageFading = $state(false);
  let thinkingMessageTimeout = null;
  let thinkingMessageFadeTimeout = null;
  // Dedupe guard for the one-time flip to the final/writing thinking label;
  // shared because only one session's thinking indicator is ever shown.
  let finalThinkingPending = false;

  // Auto-scroll controller
  let autoScrollEnabled = $state(true);
  // Per latency UX spec: on final response the top edge of the response package
  // is scrolled to sit 80px below the container top, clearing the package's top margin/padding.
  const RESPONSE_PACKAGE_TOP_OFFSET = 80;
  const SEFARIA_BASE_URL = 'https://www.sefaria.org';
  const CONFIGURED_SEFARIA_HOSTNAMES = (import.meta.env.VITE_SEFARIA_HOSTNAMES || '')
    .split(',')
    .map(normalizeHostname)
    .filter(Boolean);
  let loadingWrapperRef = $state(null);

  // Personalization settings state, read once per signed-in user. It drives the two-answer display:
  // the plain arm is asked for only when the lab is on and the user chose to see the plain response.
  let showPlainResponse = $state(false);
  // question messageId -> { status: 'loading'|'done'|'error'|'stopped', markdown }
  let comparePlain = $state({});

  $effect(() => {
    const base = apiBaseUrl;
    const user = userId;
    if (!base || !user) return;
    let current = true;
    fetchPersonalizationState(base, user).then((state) => {
      if (!current) return;
      showPlainResponse = state.labEnabled === true && state.testing?.showPlainResponse === true;
    });
    return () => { current = false; };
  });

  // Settings state
  let showSettings = $state(false);
  let promptSlugs = $state({
    corePromptSlug: '',
    labs: false
  });
  let defaultPromptSlugs = $state({
    corePromptSlug: '',
    labs: false
  });
  let settingsLoaded = $state(false);
  let isLoadingSettings = $state(false);
  let settingsError = $state('');

  let expandedSections = $state({});
  function toggleSection(key) {
    expandedSections[key] = !expandedSections[key];
  }

  let isClearing = $state(false);
  let isFirstTimeUser = $state(true);
  let isRestarted = $state(false);
  let isNewSession = $state(false);

  let turnCount = $state(0);
  let chatJustRestarted = $state(false);
  let showHistoryPanel = $state(false);
  let conversations = $state([]);
  let conversationCache = $state({});
  let conversationsOffset = $state(0);
  let hasMoreConversations = $state(false);
  let isLoadingConversations = $state(false);
  let hasLoadedConversations = $state(false);
  // Last known answer to "does this user have saved chats?" (see STORAGE_KEYS.HAS_CONVERSATIONS)
  let knownHasConversations = $state(!!getStorage(STORAGE_KEYS.HAS_CONVERSATIONS, false));
  function rememberHasConversations(value) {
    knownHasConversations = value;
    setStorage(STORAGE_KEYS.HAS_CONVERSATIONS, value);
  }
  let historySearchOpen = $state(false);
  let historySearchText = $state('');
  let submittedHistorySearch = $state('');
  // Whether History has chats to search. Until the list loads, go by what's known already:
  // saved chats last time, chats listed so far, or a chat open now.
  let hasConversationsToSearch = $derived(hasLoadedConversations
    ? conversations.length > 0
    : knownHasConversations || conversations.length > 0 || messages.length > 0);
  // Search can always be closed, or cleared after a search
  let historySearchDisabled = $derived(!historySearchOpen && !submittedHistorySearch && !hasConversationsToSearch);
  let historyError = $state('');
  let editingConversationId = $state(null);
  let editingConversationTitle = $state('');
  let deletingConversation = $state(null);
  let activeHistoryMenuId = $state(null);
  let historyMenuFlipUp = $state(false);
  let canvasWidthBeforeHistoryPanel = $state(null);

  // maxPrompts and maxInputChars are set by admins in RemoteConfig but for security's sake, there are default absolute maximums
  // We want to use the minimum of the two values, thus allowing RemoteConfig to override the hardcoded defaults
  let effectiveMaxPrompts = $derived(Math.min(Number(maxPrompts), DEFAULT_MAX_PROMPTS));
  let effectiveMaxInputChars = $derived(Math.min(Number(maxInputChars), DEFAULT_MAX_INPUT_CHARS));

  let limitReached = $derived(turnCount >= effectiveMaxPrompts);
  // The window may be as wide as the viewport less a 32px margin; the history panel is inside that bound.
  let viewportWidth = $state(window.innerWidth);
  let maxPanelWidth = $derived(Math.max(MIN_WIDTH, viewportWidth - VIEWPORT_MARGIN));
  // The canvas keeps MIN_WIDTH, but the viewport bound wins when both cannot fit.
  let maxCanvasWidth = $derived(showHistoryPanel ? Math.max(MIN_WIDTH, maxPanelWidth - HISTORY_PANEL_WIDTH) : maxPanelWidth);
  let visiblePanelWidth = $derived(showHistoryPanel
    ? Math.min(maxPanelWidth, Math.max(MIN_WIDTH, Math.min(panelWidth, maxCanvasWidth)) + HISTORY_PANEL_WIDTH)
    : Math.min(panelWidth, maxPanelWidth));
  let isCurrentSessionSending = $derived(!!sendingSessionIds[sessionId]);
  // Once the answer is fully on screen, the rest of the turn (link validation,
  // persistence) runs invisibly server-side and isn't something to wait on or
  // offer to stop -- only the stretch before that locks the composer.
  let isCurrentSessionFinalizing = $derived(isCurrentSessionSending && !streamTextDone);
  // Stop stays on while either compare arm is still running.
  let showStop = $derived(isCurrentSessionFinalizing || !!plainArms[sessionId]);
  let historySearchReady = $derived(historySearchText.trim().length >= getHistorySearchMinChars(historySearchText));

  // Menu state
  let showMenu = $state(false);
  let menuContainer = $state(null);
  // The visitor can turn off the floating Ask button (kebab menu → Ask button); the host's
  // own entry points (Sefaria's header and mobile menu) still open the assistant.
  let launcherHidden = $state(
    hideLauncherAttr == null
      ? getStorage(STORAGE_KEYS.HIDE_LAUNCHER, false)
      : !!hideLauncherAttr && hideLauncherAttr !== 'false'
  );
  let showFloatingButtonModal = $state(false);
  // Personalization toast (above the text box). Every answer that used the Profile carries the notice, so it appears with
  // each chat's first personalized answer and stays up in that chat. Dismiss (✕) or Manage closes it for good (Penina,
  // 2026-12-20). Kept in this browser for now (an account setting later).
  let personalizationToastDismissed = $state(!!getStorage(STORAGE_KEYS.PERSONALIZATION_TOAST_DISMISSED, false));
  let chatIsPersonalized = $derived(messages.some((m) => m.role === 'assistant' && m.personalizationNotice === true));
  let showPersonalizationToast = $derived(isLoggedIn && chatIsPersonalized && !personalizationToastDismissed && !loginRequired);
  // The toast floats over the list's bottom padding, which grows when it mounts. A reader at the
  // end of the answer stays there (measured before the DOM changes, scrolled after).
  // A new non-streamed answer is the exception: the response handler sets toastLeavesScroll, and its
  // scrollToResponseStart() decides where the reader lands.
  let toastKeepsEnd = false;
  let toastWasShown = false;
  let toastLeavesScroll = false;
  $effect.pre(() => {
    const shown = showPersonalizationToast;
    if (shown && !toastWasShown && messageListRef && !toastLeavesScroll) {
      toastKeepsEnd = messageListRef.scrollHeight - messageListRef.scrollTop - messageListRef.clientHeight < 80;
    }
    toastWasShown = shown;
    toastLeavesScroll = false;
  });
  $effect(() => {
    if (showPersonalizationToast && toastKeepsEnd) {
      toastKeepsEnd = false;
      scrollToBottom({ instant: true });
    }
  });
  // Center the toast in the conversation, not the whole panel: when the list shows a scrollbar (always-on scrollbars,
  // e.g. macOS with a mouse), the toast leaves the scrollbar's width free on that side (Penina, 2026-11-29).
  let listScrollbarWidth = $state(0);
  let toastRef = $state(null);
  // True while the toast plays its outro: the list keeps its padding until the toast is gone
  let toastLeaving = $state(false);
  $effect(() => {
    if (!showPersonalizationToast || !messageListRef) return;
    const el = messageListRef;
    const toast = toastRef;
    // The list reserves the toast's real height (a wrapped Hebrew toast is taller than one line) plus its gap
    const measure = () => {
      listScrollbarWidth = el.offsetWidth - el.clientWidth;
      if (toast) el.style.setProperty('--p13n-toast-h', `${toast.offsetHeight + (parseFloat(getComputedStyle(toast).bottom) || 0)}px`);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    if (toast) observer.observe(toast);
    for (const child of el.children) observer.observe(child);
    const mutations = new MutationObserver(() => {
      measure();
      for (const child of el.children) observer.observe(child);
    });
    mutations.observe(el, { childList: true });
    return () => { observer.disconnect(); mutations.disconnect(); };
  });
  // Analytics: assistant_element_shown when the toast is on screen in an open panel, once per chat (sessionId). The
  // toast sits outside the message list the automatic element-shown tracking watches, so it is sent from here.
  const toastShownInChats = new Set();
  $effect(() => {
    if (!showPersonalizationToast || !isOpen || toastShownInChats.has(sessionId)) return;
    toastShownInChats.add(sessionId);
    track('assistant_element_shown', { feature_name: 'personalization_toast_shown' });
  });
  const reducedMotion = () => !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  function dismissPersonalizationToast({ focusInput = true } = {}) {
    personalizationToastDismissed = true;
    setStorage(STORAGE_KEYS.PERSONALIZATION_TOAST_DISMISSED, true);
    // On phones focusing the text box would open the keyboard over the answer: the panel takes focus instead
    if (focusInput) isFullscreen ? panelRef?.focus({ preventScroll: true }) : inputRef?.focus();
  }
  // Feedback modal state
  let showFeedbackModal = $state(false);
  let feedbackModalMessageId = $state(null);
  let feedbackComment = $state('');
  let feedbackType = $state(null); // FEEDBACK_UP | FEEDBACK_DOWN
  let feedbackReason = $state(''); // For dislikes: selected reason category

  const STATUS_FAILED = 'failed';

  // Feedback score constants (must match backend SCORE_CHOICES)
  const FEEDBACK_UP = 'up';
  const FEEDBACK_DOWN = 'down';

  const FEEDBACK_ICON = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>`;
  const THUMBUP = '<svg width="17" height="17" viewBox="0 0 17 17" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M8.3457 6.439e-05C8.82494 0.00605952 9.29664 0.120247 9.72559 0.334049C10.1546 0.547943 10.53 0.856213 10.8232 1.23542C11.1165 1.61466 11.3208 2.05545 11.4199 2.52448C11.5187 2.9925 11.5096 3.47698 11.3955 3.94147L10.8975 6.00006H14.207C14.5695 6.00006 14.9277 6.08404 15.252 6.24616C15.576 6.4082 15.8577 6.64384 16.0752 6.93366C16.2926 7.22359 16.44 7.5605 16.5049 7.91706C16.5697 8.27354 16.5506 8.64049 16.4492 8.98835L14.7012 14.9883C14.5597 15.4733 14.2654 15.9001 13.8613 16.2032C13.4571 16.5063 12.9652 16.67 12.46 16.67H2.33496C1.71568 16.67 1.12149 16.4243 0.683594 15.9864C0.245697 15.5485 0 14.9543 0 14.335V8.33503C0 7.71574 0.245696 7.12156 0.683594 6.68366C1.12149 6.24576 1.71568 6.00006 2.33496 6.00006H4.4043C4.52801 6 4.64974 5.96566 4.75488 5.90045C4.86 5.83526 4.94496 5.74169 5 5.63092L7.58789 0.461002L7.64844 0.359439C7.80498 0.133378 8.0657 -0.00340299 8.3457 6.439e-05ZM6.49414 6.37604C6.30081 6.76418 6.0033 7.09086 5.63477 7.3194C5.56531 7.36247 5.49306 7.40024 5.41992 7.43561V15.0001H12.46C12.6038 15.0001 12.7443 14.9536 12.8594 14.8673C12.9743 14.781 13.0583 14.6595 13.0986 14.5215L14.8457 8.52155C14.8746 8.42244 14.8798 8.31746 14.8613 8.21589C14.8428 8.1144 14.8012 8.01813 14.7393 7.93561C14.6774 7.8532 14.5971 7.7864 14.5049 7.7403C14.4125 7.69413 14.3103 7.66999 14.207 7.66999H9.83496C9.57899 7.66999 9.33703 7.55274 9.17871 7.35163C9.0204 7.15029 8.96303 6.88665 9.02344 6.63776L9.77344 3.54792L9.77441 3.54499C9.82901 3.32384 9.83314 3.09306 9.78613 2.87018C9.73906 2.64723 9.6423 2.43718 9.50293 2.2569C9.36353 2.07661 9.18442 1.93085 8.98047 1.82917C8.92425 1.80114 8.86657 1.77666 8.80762 1.75592L6.49414 6.37604ZM1.66992 14.335C1.66992 14.5114 1.73955 14.681 1.86426 14.8057C1.98897 14.9304 2.15859 15.0001 2.33496 15.0001H3.75V7.66999H2.33496C2.15859 7.66999 1.98897 7.73961 1.86426 7.86432C1.73955 7.98903 1.66992 8.15866 1.66992 8.33503V14.335Z" fill="currentColor"/></svg>'
  const THUMBDOWN = '<svg width="17" height="17" viewBox="0 0 17 17" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M14.8716 2.33496C14.8716 2.15859 14.802 1.98897 14.6773 1.86426C14.5526 1.73968 14.3829 1.66992 14.2066 1.66992H12.7916V9H14.2066C14.3829 9 14.5526 8.93024 14.6773 8.80566C14.802 8.68095 14.8716 8.51133 14.8716 8.33496V2.33496ZM4.0816 1.66992C3.93795 1.67001 3.79812 1.71658 3.68316 1.80273C3.56816 1.88899 3.48424 2.01046 3.44391 2.14844L1.69586 8.14844C1.66695 8.24755 1.66177 8.35253 1.68023 8.4541C1.69872 8.55561 1.7404 8.65183 1.8023 8.73438C1.86414 8.81678 1.94456 8.88355 2.03668 8.92969C2.12902 8.97586 2.23129 9 2.33453 9H6.7066C6.96268 9 7.20551 9.11708 7.36383 9.31836C7.52214 9.51969 7.57853 9.78333 7.51812 10.0322L6.76812 13.1221V13.125C6.71352 13.3462 6.70938 13.5769 6.7564 13.7998C6.80348 14.0228 6.90021 14.2328 7.03961 14.4131C7.17892 14.5932 7.35734 14.7392 7.56109 14.8408C7.61711 14.8687 7.67521 14.8924 7.73394 14.9131L10.0474 10.2939C10.2407 9.90584 10.5384 9.57915 10.9068 9.35059C10.9763 9.30751 11.0485 9.26877 11.1216 9.2334V1.66992H4.0816ZM16.5416 8.33496C16.5416 8.95424 16.2959 9.54843 15.858 9.98633C15.4201 10.4241 14.8258 10.6699 14.2066 10.6699H12.1373C12.0137 10.67 11.8927 10.7045 11.7877 10.7695C11.6825 10.8347 11.5976 10.9283 11.5425 11.0391L8.95367 16.209C8.81047 16.4948 8.51653 16.6738 8.19683 16.6699C7.71735 16.664 7.24512 16.5499 6.81598 16.3359C6.3869 16.122 6.01161 15.8139 5.71832 15.4346C5.42511 15.0554 5.22171 14.6145 5.12262 14.1455C5.02356 13.6763 5.03111 13.1902 5.14605 12.7246L5.64508 10.6699H2.33453C1.97218 10.6699 1.61471 10.5858 1.29058 10.4238C0.966416 10.2617 0.683849 10.0263 0.466366 9.73633C0.248938 9.44642 0.102533 9.10945 0.0376551 8.75293C-0.0271694 8.39639 -0.00809404 8.02954 0.0933192 7.68164L1.84039 1.68164L1.90094 1.50195C2.05771 1.09146 2.32764 0.731974 2.68121 0.466797C3.08524 0.163841 3.57661 9.28572e-05 4.0816 0H14.2066C14.8258 0 15.4201 0.245831 15.858 0.683594C16.2959 1.12149 16.5416 1.71568 16.5416 2.33496V8.33496Z" fill="currentColor"/></svg>'

  $effect(() => {
    setLocale(interfaceLang);
  });

  let welcomeMessage = $derived($_('assistant.welcome.message'));
  let restartMessage = $derived($_('assistant.welcome.restart'));
  let newSessionMessage = $derived($_('assistant.welcome.newSession'));

  // Feedback issue options for dislikes — labels resolved reactively from the i18n store
  const DISLIKE_REASON_KEYS = [
    { value: 'inaccurate', key: 'assistant.feedback.reason.inaccurate' },
    { value: 'disrespectful', key: 'assistant.feedback.reason.disrespectful' },
    { value: 'unhelpful', key: 'assistant.feedback.reason.unhelpful' },
    { value: 'overly_definitive', key: 'assistant.feedback.reason.overlyDefinitive' },
    { value: 'tech_issue', key: 'assistant.feedback.reason.techIssue' },
    { value: 'other', key: 'assistant.feedback.reason.other' }
  ];
  let DISLIKE_REASONS = $derived(DISLIKE_REASON_KEYS.map(r => ({ value: r.value, label: $_(r.key) })));

  // Refs
  let messageListRef = $state(null);
  let inputRef = $state(null);
  let panelRef = $state(null);
  // Phones: what had focus when the sheet opened (the pill, or the host's own button)
  let sheetOpener = null;

  // Derive static base URL by removing '/api' suffix from apiBaseUrl
  let staticBaseUrl = $derived(apiBaseUrl.replace(/\/api\/?$/, ''));
  let staticIconsBaseUrl = `${staticBaseUrl}/static/icons`;

  function getTestingVersionFromApiBaseUrl(url) {
    if (!url) return '';

    try {
      const normalizedUrl =
        url.startsWith('http://') || url.startsWith('https://') ? url : `https://${url}`;
      const hostname = new URL(normalizedUrl).hostname;
      const match = hostname.match(/^(\d+)\.ai-server\.coolifydev\.sefaria\.org$/i);
      return match ? match[1] : '';
    } catch {
      return '';
    }
  }

  let testingVersion = $derived(getTestingVersionFromApiBaseUrl(apiBaseUrl));

  // Size constraints
  const MIN_WIDTH = 300;
  const MIN_HEIGHT = 456;
  const VIEWPORT_MARGIN = 32;
  const MAX_HEIGHT_RATIO = 0.8;

  // Settles once a just-logged-in user's logged-out chats are claimed (see
  // claimLoggedOutChats). Requests that need the session to be the user's wait for it.
  let loggedOutChatsClaimed = Promise.resolve();

  // Phones (portrait, or landscape where the panel can't fit) get a full-screen sheet
  // instead of the floating/docked panel.
  const FULLSCREEN_QUERY = '(max-width: 600px), (max-height: 500px)';
  let isFullscreen = $state(window.matchMedia(FULLSCREEN_QUERY).matches);
  let layout = $derived(isFullscreen ? 'fullscreen' : mode);
  // Host-set launcher (chatbot:launcher): another label, and a question its click asks
  let launcherOverride = $state(null);
  let launcherLabel = $derived(launcherOverride ? $_(LAUNCHER_LABELS[launcherOverride.source]) : '');
  // A reply landed while the assistant was closed: the closed launcher shows it until opened
  let responseReady = $state(false);
  let pendingNavigation = null;
  // Where the chat was scrolled, so reopening the assistant returns there
  let lastScroll = null;

  // Phones: how far the sheet is dragged down by its header (lib/sheetDrag.js)
  let sheetOffset = $state(0);
  let sheetSettling = $state(false);
  // The panel, not the container, follows the visual viewport (see the .mode-fullscreen CSS)
  let sheetStyle = $derived(
    (keyboard.box ? `top: ${keyboard.box.top}px; height: ${keyboard.box.height}px;` : '') +
    (sheetOffset ? ` transform: translateY(${sheetOffset}px);` : '')
  );
  // Desktop: the panel's size (docked, it's as tall as the page)
  let desktopPanelStyle = $derived(`width: ${visiblePanelWidth}px;` + (mode === 'docked' ? '' : ` height: ${panelHeight}px;`));

  // Deep research: its own state, so it never counts as chat sending (lib/researchSession.svelte.js)
  const research = createResearch({
    api: () => [apiBaseUrl, userId],
    sefariaBase: () => sefariaBase(),
    sessionId: () => sessionId,
    messages: () => messages,
    update(targetSessionId, change) {
      const cached = conversationCache[targetSessionId];
      if (targetSessionId === sessionId) {
        messages = change(messages);
        saveMessagesToStorage();
        if (cached) conversationCache[targetSessionId] = { ...cached, messages };
        return;
      }
      const next = change(cached?.messages ?? getStorage(STORAGE_KEYS.MESSAGES + ':' + targetSessionId, []));
      setStorage(STORAGE_KEYS.MESSAGES + ':' + targetSessionId, next);
      if (cached) conversationCache[targetSessionId] = { ...cached, messages: next };
    },
    // Restores a question without overwriting what has been typed since
    setDraft(targetSessionId, text) {
      if (targetSessionId !== sessionId) conversationDrafts[targetSessionId] = text;
      else if (!text || !inputText.trim()) inputText = text;
    },
    started(targetSessionId, text) {
      updateSessionActivity(targetSessionId);
      const now = new Date().toISOString();
      const conversation = conversationCache[targetSessionId]?.conversation
        ?? { sessionId: targetSessionId, title: getDefaultConversationTitle(text), createdAt: now, turnCount };
      conversationCache[targetSessionId] = { conversation, messages: [...messages] };
      upsertConversationSummary({ ...conversation, lastActivity: now });
      scrollToBottom();
    },
    keepFocus: keepResearchFocus,
    showReport(targetSessionId) {
      if (!isOpen) responseReady = true;
      else if (targetSessionId === sessionId) {
        scrollToResponseStart({ instant: window.matchMedia('(prefers-reduced-motion: reduce)').matches });
      }
    },
    setStopError(targetSessionId, failed) {
      if (failed) stopErrors[targetSessionId] = true;
      else delete stopErrors[targetSessionId];
    }
  });
  let researchComposer = $derived(research.composer());
  let openReport = $derived(showSettings ? null : research.reading);
  let openMap = $derived(showSettings || (isFullscreen && showHistoryPanel) ? null : research.mapped);
  let mapView = $state();
  // Phones: history covers the chat, and the report with it
  let reportShown = $derived(openReport && !(isFullscreen && showHistoryPanel));

  // The microphone beside Send (DictationButton.svelte): closed whenever the box can't be
  // written or is covered
  let dictation = $state();
  let dictationShown = $derived(String(dictationAttr) === 'true'
    || (String(dictationAttr) !== 'false' && research.enabled));
  let dictationLang = $derived(interfaceLang === 'he' ? 'he' : 'en');
  let dictationOff = $derived(isCurrentSessionFinalizing || limitReached || !!openReport || !!openMap || showSettings
    || researchComposer === 'plan' || researchComposer === 'busy' || (isFullscreen && showHistoryPanel));

  /** Ask `question` as if typed; what is in the text box meanwhile stays there. */
  async function sendQuestion(question) {
    if (!question) return;
    const draft = inputText;
    inputText = question;
    handleSend();
    await loggedOutChatsClaimed; // handleSend takes the text after this
    if (draft.trim() && draft !== question) inputText = draft;
  }

  // Escape stops the microphone first, and only that: caught on the way in, before a menu or
  // the map can take it
  function onPanelKeydownCapture(e) {
    if (e.key === 'Escape' && dictation?.stop()) e.stopPropagation();
  }

  function onPanelKeydown(e) {
    if (e.key !== 'Escape' || (!reportShown && !openMap)) return;
    if (e.target.closest('.chat-history-panel, .menu-container, .feedback-modal-overlay')) return;
    // The map is on top of the report
    if (openMap) mapView.escape();
    else closeReport();
  }

  /** Back to the chat, where it was, with focus on the button that opened the report. */
  async function closeReport() {
    const runId = openReport?.run.id;
    // The map over it goes too: the header's button is outside the map
    research.closeMap();
    research.closeReport();
    await tick();
    messageListRef?.querySelector(`[data-research-open="${runId}"]`)?.focus({ preventScroll: true });
  }

  /** From the report to the text box, for a question about it. */
  async function askAboutReport() {
    research.closeReport();
    await tick(); // the footer is inert while the report is open
    inputRef?.focus();
  }

  // Before the DOM is touched: a new user never sees the previous one's research
  $effect.pre(() => {
    const user = userId;
    untrack(() => research.setUser(user));
  });
  $effect(() => {
    // A run on the person's own account is answered by this page, open panel or not
    if ((isOpen || rememberedRuns().length) && userId && apiBaseUrl) untrack(() => research.loadCapability());
  });
  $effect(() => research.follow());
  $effect(() => research.destroy);

  // A change of state can remove or disable the focused control: focus then goes to the run's
  // heading. Focus that was elsewhere stays where it is.
  async function keepResearchFocus(apply) {
    const root = panelRef?.getRootNode();
    const had = !!root?.activeElement;
    const atEnd = messageListRef
      && messageListRef.scrollHeight - messageListRef.scrollTop - messageListRef.clientHeight < 40;
    apply();
    await tick();
    const active = root?.activeElement;
    if (had && (!active || active.disabled)) {
      [...messageListRef?.querySelectorAll('[data-research-heading]') ?? []].at(-1)?.focus({ preventScroll: true });
    }
    if (atEnd && !messageListRef?.querySelector('.lc-response-package:last-child')) scrollToBottom();
  }

  // Initialize on mount
  $effect(() => {
    // Initialize session
    clearLoggedInChatWhenLoggedOut(!!userId);
    // Logged out after a logged-in user hid the Ask button: that cleared it, so show it again
    if (untrack(() => hideLauncherAttr) == null) launcherHidden = getStorage(STORAGE_KEYS.HIDE_LAUNCHER, false);
    // Logout cleared the toast's dismissal too: the next user on this browser sees it again
    personalizationToastDismissed = !!getStorage(STORAGE_KEYS.PERSONALIZATION_TOAST_DISMISSED, false);
    const { sessionId: sid, isNew } = getOrCreateSession(false, !!userId);
    sessionId = sid;
    isNewSession = isNew;
    isFirstTimeUser = !getStorage(STORAGE_KEYS.HAS_USED, false);

    // Restore UI state
    const savedUI = getStorage(STORAGE_KEYS.UI, null);
    // A full-screen sheet never opens by itself: it would hide the page the user came for.
    isOpen = !untrack(() => isFullscreen) && !untrack(() => startClosed) && (savedUI?.isOpen ?? defaultOpen);
    // Except on its own history entry: Back from a host page opened inside the sheet (e.g.
    // Sefaria's sign-up form) returns to the sheet as the visitor left it, open, and the next
    // Back closes it as usual.
    if (untrack(() => isFullscreen) && isOnSheetEntry()) {
      adoptSheetEntry(onSheetPopped);
      isOpen = true;
    }
    if (savedUI?.mode) {
      mode = savedUI.mode;
    } else {
      mode = modeProp;
    }

    // Restore size
    const savedSize = getStorage(STORAGE_KEYS.SIZE, null);
    if (savedSize) {
      const maxHeight = window.innerHeight * MAX_HEIGHT_RATIO;
      panelWidth = Math.max(MIN_WIDTH, Math.min(savedSize.width, maxPanelWidth));
      panelHeight = Math.max(MIN_HEIGHT, Math.min(savedSize.height, maxHeight));
    }

    // Restore draft
    const savedDraft = getStorage(STORAGE_KEYS.DRAFT + ':' + sid, null) || getStorage(STORAGE_KEYS.DRAFT, null);
    if (savedDraft?.text) {
      inputText = savedDraft.text;
    }

    // Restore prompt slugs
    const savedPromptSlugs = getStorage(STORAGE_KEYS.PROMPT_SLUGS, null);
    if (savedPromptSlugs) {
      promptSlugs = {
        corePromptSlug: savedPromptSlugs.corePromptSlug || '',
        labs: savedPromptSlugs.labs === true
      };
      settingsLoaded = true;
    }

    // Load messages from local storage
    const savedMessages = getStorage(STORAGE_KEYS.MESSAGES + ':' + sid, []);
    messages = withStoppedTurns(savedMessages);

    if (userId) {
      removeStorage(STORAGE_KEYS.ANON_LIMIT_REACHED);
      removeStorage(STORAGE_KEYS.ANON_RESPONSES_REMAINING);
    } else {
      anonLimitReached = getStorage(STORAGE_KEYS.ANON_LIMIT_REACHED, false) === true;
    }

    // Opening by itself skips openPanel, so land on the latest message here (the chat
    // would otherwise start at its top)
    if (untrack(() => isOpen)) scrollToBottom({ instant: true });

    // A visitor who just logged in: their logged-out chats become the user's.
    const anonId = getStorage(STORAGE_KEYS.ANON_ID, null);
    if (userId && anonId && apiBaseUrl) {
      loggedOutChatsClaimed = claimLoggedOutChats(anonId);
    }
  });

  /**
   * Move a just-logged-in user's logged-out chats to them, so they continue the
   * same conversation and it shows in their history. If the claim fails, the
   * current session still belongs to the anonymous ID and the server would refuse
   * the next question in it, so start a fresh conversation (keeping the draft);
   * the anonymous ID is kept, and the next load tries again.
   */
  async function claimLoggedOutChats(anonId) {
    try {
      await claimAnonChats(apiBaseUrl, userId, anonId);
      removeStorage(STORAGE_KEYS.ANON_ID);
    } catch (e) {
      console.warn('[lc-chatbot] Failed to claim logged-out chats:', e);
      const draft = inputText;
      handleNewChat();
      inputText = draft;
    }
  }

  // Sync turn limits from server when panel opens (skip when chat was just restarted)
  $effect(() => {
    if (sessionId && apiBaseUrl && isOpen) {
      if (untrack(() => chatJustRestarted)) {
        chatJustRestarted = false;
        return;
      }
      syncSessionState();
    }
  });

  // Until it loads, History's search button goes by hasConversationsToSearch
  $effect(() => {
    if (showHistoryPanel && !hasLoadedConversations && !isLoadingConversations) {
      loadConversationPage({ reset: true });
    }
  });

  function sizePrompt(element) {
    if (!element || !element.clientWidth) return;
    const styles = getComputedStyle(element);
    const borders = parseFloat(styles.borderTopWidth) + parseFloat(styles.borderBottomWidth);
    element.style.height = 'auto';
    element.style.height = `${element.scrollHeight + borders}px`;
  }

  // Wait for bound text to reach the DOM before measuring typing or restored drafts.
  $effect(() => {
    inputText;
    researchComposer; // a longer placeholder may need another line
    research.enabled; // the composer box gives the text a different width
    const element = inputRef;
    let cancelled = false;
    tick().then(() => { if (!cancelled) sizePrompt(element); });
    return () => { cancelled = true; };
  });

  // Save draft on input change
  $effect(() => {
    if (sessionId) {
      setStorage(STORAGE_KEYS.DRAFT + ':' + sessionId, { text: inputText });
    }
  });

  // GA4 tracking: attach listener on the host element (light DOM) so it
  // receives clicks bubbling out of the shadow root
  $effect(() => {
    const host = $host();
    if (!host) return;

    function trackClick(e) {
      const path = e.composedPath();
      // Skip the toggle button — toggleMode() fires its own specific event
      const isToggle = path.some(
        el => el instanceof Element && el.getAttribute('aria-label') === 'Toggle docked/floating'
      );
      if (isToggle) return;
      // Explicit analytics label wins over the generic link/aria-label logic
      // below (e.g. appetizer topic links, thinking-step links are <a> elements).
      const labelled = path.find(
        el => el instanceof Element && el.getAttribute('data-feature-name')
      );
      if (labelled) {
        track('assistant_click', { feature_name: labelled.getAttribute('data-feature-name'), link_text: labelled.textContent.trim() });
        return;
      }
      // If a response link was clicked — capture the link text
      const link = path.find(
        el => el instanceof Element && el.tagName === 'A' && el.getAttribute('href')
      );
      if (link) {
        const raw = link.getAttribute('href');
        // new URL() throws on a malformed href — a bad link must not kill the handler
        let link_url = raw;
        if (raw.startsWith('http')) {
          try {
            const url = new URL(raw);
            link_url = url.pathname + (url.search || '');
          } catch {
            // keep the raw href
          }
        }
        const link_text = link.textContent.trim();
        track('assistant_click', { feature_name: 'Response link', text: link_text, link_url, link_text });
        return;
      }

      // Otherwise walk up the path for the nearest aria-label. No link_text here:
      // this fallback matches broad containers (e.g. the "Chat messages" scroll
      // region) whose textContent is the whole conversation, not a link label.
      const target = path.find(
        el => el instanceof Element && el.getAttribute('aria-label')
      );
      if (!target) return;
      track('assistant_click', { feature_name: target.getAttribute('aria-label') });
    }

    host.addEventListener('click', trackClick);
    return () => host.removeEventListener('click', trackClick);
  });

  // GA4 tracking: fire 'assistant_element_shown' the first time an element with
  // data-element-shown-name scrolls into view within the messages panel. Content
  // (thinking steps, appetizer topics, location tag) streams in after mount, so
  // this watches for new matching elements via MutationObserver rather than
  // scanning once.
  $effect(() => {
    if (!messageListRef) return;
    const root = messageListRef;

    const seen = new WeakSet();
    const io = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const el = entry.target;
        io.unobserve(el);
        if (seen.has(el)) continue;
        seen.add(el);
        track('assistant_element_shown', { feature_name: el.getAttribute('data-element-shown-name') });
      }
    }, { root, threshold: 0.5 });

    function observe(node) {
      if (!(node instanceof Element)) return;
      if (node.hasAttribute('data-element-shown-name') && !seen.has(node)) {
        io.observe(node);
      }
      node.querySelectorAll?.('[data-element-shown-name]').forEach(el => {
        if (!seen.has(el)) io.observe(el);
      });
    }

    observe(root);

    const mo = new MutationObserver((mutations) => {
      for (const m of mutations) {
        m.addedNodes.forEach(observe);
      }
    });
    mo.observe(root, { childList: true, subtree: true });

    return () => {
      io.disconnect();
      mo.disconnect();
    };
  });

  // Dispatch custom events
  function dispatchEvent(name, detail = {}) {
    const event = new CustomEvent(`chatbot:${name}`, {
      bubbles: true,
      composed: true,
      detail
    });
    document.dispatchEvent(event);
  }

  function markAnonLimitReached() {
    anonLimitReached = true;
    setStorage(STORAGE_KEYS.ANON_LIMIT_REACHED, true);
  }

  // Signing up is the host's job: the host page puts its own sign-up options in
  // the prompt as children of <lc-chatbot> with slot="signup-options". This adds
  // a native <slot> rather than Svelte's <slot>, which is only created when the
  // host's children are already there as the element connects.
  function hostSlot(node, name) {
    const slot = document.createElement('slot');
    slot.name = name;
    node.append(slot);
    return { destroy: () => slot.remove() };
  }

  function sampleThinkingMessageDelay() {
    return THINKING_MESSAGE_MIN_MS + Math.random() * (THINKING_MESSAGE_MAX_MS - THINKING_MESSAGE_MIN_MS);
  }

  function clearThinkingMessageTimer() {
    if (thinkingMessageTimeout) {
      clearTimeout(thinkingMessageTimeout);
      thinkingMessageTimeout = null;
    }
  }

  function clearThinkingMessageFadeTimer() {
    if (thinkingMessageFadeTimeout) {
      clearTimeout(thinkingMessageFadeTimeout);
      thinkingMessageFadeTimeout = null;
    }
  }

  function clearThinkingMessageTimers() {
    clearThinkingMessageTimer();
    clearThinkingMessageFadeTimer();
  }

  function getThinkingMessageFadeMs() {
    return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : THINKING_MESSAGE_FADE_MS;
  }

  function fadeToThinkingMessage(nextKey, nextIndex = thinkingMessageIndex, scheduleAfterFade = false) {
    clearThinkingMessageTimers();
    const fadeMs = getThinkingMessageFadeMs();
    isThinkingMessageFading = true;
    thinkingMessageFadeTimeout = setTimeout(() => {
      thinkingMessageKey = nextKey;
      thinkingMessageIndex = nextIndex;
      if (nextKey === 'assistant.thinking.final') {
        // Anchors the synthesizing-hold timer on the foreground request, so
        // the answer's playback start can be delayed to match.
        const activeRequest = activeRequests[sessionId];
        if (activeRequest) activeRequest.synthesizingShownAt = performance.now();
        finalThinkingPending = false;
      }
      isThinkingMessageFading = false;
      thinkingMessageFadeTimeout = null;
      if (scheduleAfterFade) {
        scheduleNextThinkingMessage();
      }
    }, fadeMs);
  }

  function scheduleNextThinkingMessage() {
    clearThinkingMessageTimer();
    thinkingMessageTimeout = setTimeout(() => {
      if (thinkingMessageIndex < thinkingMessageKeys.length - 1) {
        const nextIndex = thinkingMessageIndex + 1;
        fadeToThinkingMessage(thinkingMessageKeys[nextIndex], nextIndex, true);
      } else {
        fadeToThinkingMessage('assistant.thinking.final');
      }
    }, sampleThinkingMessageDelay());
  }

  function startThinkingMessages() {
    clearThinkingMessageTimers();
    thinkingMessageKeys = getThinkingMessageKeys({ hanukkah: HANUKKAH_ON, lang: interfaceLang });
    thinkingMessageKey = 'assistant.loading.initial';
    thinkingMessageIndex = -1;
    isThinkingMessageFading = false;
    finalThinkingPending = false;
    scheduleNextThinkingMessage();
  }

  function stopThinkingMessages() {
    clearThinkingMessageTimers();
    thinkingMessageKey = 'assistant.loading.initial';
    thinkingMessageIndex = -1;
    isThinkingMessageFading = false;
  }

  function showFinalThinkingMessage() {
    if (thinkingMessageKey === 'assistant.thinking.final' || finalThinkingPending) return;
    finalThinkingPending = true;
    fadeToThinkingMessage('assistant.thinking.final');
  }

  $effect(() => {
    return () => clearThinkingMessageTimers();
  });

  function openPanel() {
    // The chat is rebuilt on open, at its top: land on the answer that arrived while closed,
    // else where the reader left this chat, else its end
    if (responseReady) scrollToResponseStart({ instant: true });
    else if (lastScroll?.sessionId === sessionId) restoreScroll(lastScroll.top);
    else scrollToBottom({ instant: true });
    isOpen = true;
    responseReady = false;
    showSettings = false;
    setStorage(STORAGE_KEYS.UI, { isOpen: true, mode });
    dispatchEvent('opened');

    if (isFullscreen) {
      pushSheetEntry(onSheetPopped);
      // Focus the sheet, not the text box (the keyboard would cover the conversation), so focus
      // and screen readers move off the page it covers
      sheetOpener = document.activeElement;
      setTimeout(() => {
        (panelRef?.querySelector('.reader [data-research-heading]') ?? panelRef)?.focus({ preventScroll: true });
      }, 100);
      return;
    }

    // Focus input after panel opens
    setTimeout(() => {
      inputRef?.focus();
    }, 100);

  }

  function closePanel() {
    if (messageListRef) lastScroll = { sessionId, top: messageListRef.scrollTop };
    // Phones: focus in the sheet goes back to what opened it: the pill (redrawn on close), or
    // the host's button
    const root = panelRef?.getRootNode();
    if (isFullscreen && panelRef?.contains(root.activeElement)) {
      const opener = sheetOpener;
      tick().then(() => {
        if (opener === $host()) root.querySelector('.lc-chatbot-ask')?.focus();
        else if (opener?.isConnected) opener.focus();
      });
    }
    isOpen = false;
    showSettings = false;
    setStorage(STORAGE_KEYS.UI, { isOpen: false, mode });
    dispatchEvent('closed');
    popSheetEntry();
  }

  // Back pressed, or the UI closed the sheet and its pop has landed.
  function onSheetPopped() {
    if (isOpen) closePanel();
    if (pendingNavigation) {
      const detail = pendingNavigation;
      pendingNavigation = null;
      navigateHost(detail);
    }
  }

  // In-page navigation through the host's 'sefaria:bootstrap-url' listener. On phones the
  // sheet closes to reveal the page, and the host navigates only once the sheet's history
  // entry is popped, or it would push the new URL on top of it.
  function navigateHost(detail) {
    if (hasSheetEntry()) {
      pendingNavigation = detail;
      closePanel();
      return;
    }
    document.dispatchEvent(new CustomEvent('sefaria:bootstrap-url', { detail }));
    if (isFullscreen && isOpen) closePanel();
  }

  // Removed by the host (e.g. it shows its own page): the next Back is the host's (sheetHistory.js)
  $effect(() => () => forgetSheetEntry());

  // Keep the width bound in step with the window (a saved wider width is clamped by maxPanelWidth)
  $effect(() => {
    const sync = () => { viewportWidth = window.innerWidth; };
    window.addEventListener('resize', sync);
    return () => window.removeEventListener('resize', sync);
  });

  $effect(() => {
    const query = window.matchMedia(FULLSCREEN_QUERY);
    const sync = () => {
      isFullscreen = query.matches;
      // An open panel that becomes the sheet gets its history entry too, so Back closes it
      if (isFullscreen && isOpen) pushSheetEntry(onSheetPopped);
    };
    query.addEventListener('change', sync);
    return () => query.removeEventListener('change', sync);
  });

  // Phones: lock the page behind the sheet, and keep the sheet above the keyboard
  const keyboard = keyboardViewport(() => inputRef, () => isFullscreen && isOpen);

  // A question asked from outside the panel starts a new chat and sends it there, so the panel
  // doesn't open on (and scroll through) the previous conversation. No question just opens it.
  // A logged-out visitor has one chat, so the question goes there, under the earlier ones; at
  // the free-answer limit nothing is sent, and the assistant opens on that chat's login prompt.
  // `source` tells the server where the question was asked from (see sendMessageStream).
  async function askInNewChat(question, source = '') {
    question = question.trim();
    if (loginRequired) {
      if (!isOpen) openPanel();
      return;
    }
    // Phones: History covers the chat, and would hide the question and its answer
    if (question && isFullscreen) showHistoryPanel = false;
    if (question && messages.length > 0 && isLoggedIn) handleNewChat();
    research.setMode(false); // the host's question is an ordinary one
    inputText = question; // handleNewChat clears it
    if (!isOpen) openPanel();
    if (!question) return;
    await tick();
    handleSend({ source });
  }

  // Hosts can open the assistant and relabel its launcher (lib/hostEvents.js)
  $effect(() => listenToHost({
    onOpen(detail) {
      // The page's own link to the relabelled launcher's question (e.g. the no-results text)
      // acts as a launcher click: the question is asked once, whichever is clicked first.
      // Only when it sends exactly the launcher's `source` and `question` (see lib/hostEvents.js):
      // any difference, even whitespace, makes it a new question, asked again in a new chat.
      if (detail?.question && launcherOverride?.source === detail.source && launcherOverride.question === detail.question) {
        askFromLauncher();
        return;
      }
      trackAssistantClick(detail?.source || 'host_open');
      if (detail?.question) askInNewChat(detail.question, detail.source);
      else if (!isOpen) openPanel();
      else if (!isFullscreen) nudge(panelRef, mode, interfaceLang === 'he');
    },
    getLauncher: () => launcherOverride,
    setLauncher: (launcher) => { launcherOverride = launcher; }
  }));

  // The host's question is asked once per page: closing and reopening from the same pill
  // goes back to that chat instead of asking it again. At the free-answer limit it isn't asked.
  function askFromLauncher() {
    trackAssistantClick(launcherOverride?.source || 'ask_pill_open');
    if (launcherOverride?.question && !launcherOverride.asked && !loginRequired) {
      launcherOverride.asked = true;
      askInNewChat(launcherOverride.question, launcherOverride.source);
    } else {
      openPanel();
    }
  }

  function toggleMode() {
    const newMode = mode === 'floating' ? 'docked' : 'floating';
    mode = newMode;
    const savedUI = getStorage(STORAGE_KEYS.UI, null) || {};
    setStorage(STORAGE_KEYS.UI, { ...savedUI, mode });
    track('assistant_click', { feature_name: `Toggle to ${newMode}` });
  }

  function handleNewChat() {
    conversationNavigation += 1;
    conversationDrafts[sessionId] = inputText;
    const { sessionId: newSessionId } = getOrCreateSession(true, !!userId);
    chatJustRestarted = true; // Skip sync — session doesn't exist on server yet
    sessionId = newSessionId;
    messages = [];
    inputText = '';
    isOpeningConversation = false;
    isLoadingHistory = false;
    hasMoreHistory = false;

    stopThinkingMessages();
    turnCount = 0;

    setStorage(STORAGE_KEYS.DRAFT, { text: '' });
    setStorage(STORAGE_KEYS.MESSAGES + ':' + newSessionId, []);
  }

  function getDefaultConversationTitle(content) {
    return clampHistoryTitle(content);
  }

  function upsertConversationSummary(summary) {
    const normalized = {
      sessionId: summary.sessionId,
      title: summary.title || '',
      createdAt: summary.createdAt || summary.lastActivity || new Date().toISOString(),
      lastActivity: summary.lastActivity || new Date().toISOString(),
      messageCount: summary.messageCount ?? 0,
      turnCount: summary.turnCount ?? 0
    };
    const withoutCurrent = conversations.filter(item => item.sessionId !== normalized.sessionId);
    conversations = [normalized, ...withoutCurrent].sort((a, b) => {
      return new Date(b.lastActivity || 0).getTime() - new Date(a.lastActivity || 0).getTime();
    });
    if (!knownHasConversations) rememberHasConversations(true);
  }

  function setSessionSending(targetSessionId, value) {
    if (value) {
      sendingSessionIds = { ...sendingSessionIds, [targetSessionId]: true };
      return;
    }
    const { [targetSessionId]: _done, ...rest } = sendingSessionIds;
    sendingSessionIds = rest;
  }

  function getHistorySearchMinChars(query) {
    return /[\u0590-\u05FF]/.test(query || '') ? 2 : 3;
  }

  function formatConversationDate(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    const now = new Date();
    const options = { month: 'short', day: 'numeric' };
    if (date.getFullYear() !== now.getFullYear()) {
      options.year = 'numeric';
    }
    return new Intl.DateTimeFormat(interfaceLang === 'he' ? 'he' : 'en', options).format(date);
  }

  function formatMessageTimestamp(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return new Intl.DateTimeFormat(interfaceLang === 'he' ? 'he' : 'en', {
      dateStyle: 'medium',
      timeStyle: 'short'
    }).format(date);
  }

  function clampHistoryTitle(title) {
    return String(title || '').trim().slice(0, HISTORY_TITLE_MAX_LENGTH);
  }

  function openHistoryPanel() {
    canvasWidthBeforeHistoryPanel = panelWidth;
    panelWidth = Math.max(MIN_WIDTH, Math.min(panelWidth, maxPanelWidth - HISTORY_PANEL_WIDTH));
    showHistoryPanel = true;
    track('assistant_click', { feature_name: 'chat_history_toggle' });
  }

  function closeHistoryPanel(featureName = 'chat_history_minimize') {
    showHistoryPanel = false;
    if (canvasWidthBeforeHistoryPanel != null) {
      panelWidth = Math.max(MIN_WIDTH, Math.min(canvasWidthBeforeHistoryPanel, maxPanelWidth));
      canvasWidthBeforeHistoryPanel = null;
    }
    resetHistorySearchState();
    editingConversationId = null;
    activeHistoryMenuId = null;
    track('assistant_click', { feature_name: featureName });
  }

  function resetHistorySearchState() {
    historySearchOpen = false;
    historySearchText = '';
    submittedHistorySearch = '';
    hasLoadedConversations = false;
  }

  async function toggleHistorySearch() {
    if (historySearchOpen) {
      historySearchOpen = false;
      if (historySearchText || submittedHistorySearch) {
        await clearHistorySearch();
      }
      return;
    }
    historySearchOpen = true;
  }

  async function loadConversationPage({ reset = false, search = submittedHistorySearch } = {}) {
    await loggedOutChatsClaimed;
    if (!apiBaseUrl || !userId || isLoadingConversations) return;
    if (!reset && !hasMoreConversations) return;

    const offset = reset ? 0 : conversationsOffset;
    if (reset) {
      hasLoadedConversations = false;
    }
    isLoadingConversations = true;
    historyError = '';
    try {
      const data = await loadConversationList(apiBaseUrl, userId, {
        limit: HISTORY_PAGE_SIZE,
        offset,
        search
      });
      const nextConversations = data.conversations || [];
      conversations = reset ? nextConversations : [...conversations, ...nextConversations];
      conversationsOffset = offset + nextConversations.length;
      hasMoreConversations = data.hasMore ?? false;
      if (reset && !search) rememberHasConversations(nextConversations.length > 0);
    } catch (e) {
      console.warn('[lc-chatbot] Failed to load conversations:', e);
      historyError = '';
    } finally {
      hasLoadedConversations = true;
      isLoadingConversations = false;
    }
  }

  function handleConversationScroll(e) {
    const el = e.target;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    if (nearBottom && hasMoreConversations && !isLoadingConversations) {
      loadConversationPage();
    }
  }

  async function submitHistorySearch(source = 'enter_click') {
    const query = historySearchText.trim();
    if (query && query.length < getHistorySearchMinChars(query)) return;
    track('assistant_search_submitted', { source, search_text: query });
    submittedHistorySearch = query;
    await loadConversationPage({ reset: true, search: query });
  }

  async function clearHistorySearch() {
    historySearchText = '';
    submittedHistorySearch = '';
    await loadConversationPage({ reset: true, search: '' });
  }

  async function handleHistorySearchInput(e) {
    historySearchText = e.currentTarget.value;
    if (!historySearchText.trim() && submittedHistorySearch) {
      await clearHistorySearch();
    }
  }

  /** Svelte action: focus the input and place the cursor/scroll at the end of its text. */
  function focusEnd(node) {
    node.focus();
    const end = node.value.length;
    node.setSelectionRange(end, end);
  }

  function startRenameConversation(conversation) {
    activeHistoryMenuId = null;
    editingConversationId = conversation.sessionId;
    editingConversationTitle = conversation.title || '';
  }

  function cancelRenameConversation() {
    editingConversationId = null;
    editingConversationTitle = '';
  }

  const HISTORY_ROW_MENU_HEIGHT = 78; // .history-row-dropdown: 2 items x 39px (48px on phones)

  function toggleHistoryRowMenu(conversation, event) {
    event?.stopPropagation();
    const isActive = activeHistoryMenuId === conversation.sessionId;
    activeHistoryMenuId = isActive ? null : conversation.sessionId;
    if (isActive) {
      // Closing via re-clicking the trigger — the button keeps native focus
      // otherwise, which would keep the kebab visible via :focus-within even
      // after the mouse moves off the row.
      event?.currentTarget?.blur?.();
      return;
    }
    const trigger = event?.currentTarget;
    const panel = trigger?.closest('.chat-history-panel');
    const spaceBelow = panel && trigger
      ? panel.getBoundingClientRect().bottom - trigger.getBoundingClientRect().bottom
      : Infinity;
    historyMenuFlipUp = spaceBelow < (isFullscreen ? 96 : HISTORY_ROW_MENU_HEIGHT) + 8;
  }

  async function commitRenameConversation(conversation) {
    const title = clampHistoryTitle(editingConversationTitle);
    if (!title || title === conversation.title) {
      cancelRenameConversation();
      return;
    }
    try {
      const data = await renameConversation(apiBaseUrl, userId, conversation.sessionId, title);
      const updated = data.conversation || { ...conversation, title };
      conversations = conversations.map(item => item.sessionId === conversation.sessionId ? updated : item);
      if (conversationCache[conversation.sessionId]) {
        conversationCache = {
          ...conversationCache,
          [conversation.sessionId]: {
            ...conversationCache[conversation.sessionId],
            conversation: updated
          }
        };
      }
    } catch (e) {
      console.warn('[lc-chatbot] Failed to rename conversation:', e);
      historyError = '';
    } finally {
      cancelRenameConversation();
    }
  }

  async function confirmDeleteConversation() {
    if (!deletingConversation) return;
    const deletedId = deletingConversation.sessionId;
    try {
      await deleteConversation(apiBaseUrl, userId, deletedId);
      conversations = conversations.filter(item => item.sessionId !== deletedId);
      const { [deletedId]: _deleted, ...rest } = conversationCache;
      conversationCache = rest;
      if (sessionId === deletedId) {
        // Not a first-time user just because their active chat was deleted —
        // show the "welcome back" copy, not the brand-new-user welcome screen.
        isRestarted = true;
        handleNewChat();
      }
    } catch (e) {
      console.warn('[lc-chatbot] Failed to delete conversation:', e);
      historyError = '';
    } finally {
      deletingConversation = null;
    }
  }

  async function pageUrlToLocationRef(pageUrl) {
    if (!pageUrl) return null;
    return await parseSefariaRef(pageUrl);
  }

  async function historyMessagesToUiMessages(historyMessages) {
    return withStoppedTurns(await Promise.all((historyMessages || []).map(async item => ({
      messageId: item.messageId,
      sessionId: item.sessionId,
      userId: item.userId,
      role: item.role,
      content: item.content || '',
      timestamp: item.timestamp,
      status: item.status || 'sent',
      processingState: item.processingState || '',
      feedback: null,
      traceId: null,
      toolCalls: item.toolCalls || null,
      appetizerData: item.appetizerData || null,
      researchRunId: item.researchRunId,
      // Shown with the answer when it was given; history keeps the notice flag on the answer.
      personalizationNotice: item.personalizationNotice === true,
      locationRef: item.locationRef || (item.role === 'user' ? await pageUrlToLocationRef(item.pageUrl) : null),
      noEntryAnimation: true
    }))));
  }

  async function openConversation(conversation) {
    if (!conversation?.sessionId) return;
    const navigation = ++conversationNavigation;
    // Phones show the history list and the chat one at a time.
    if (isFullscreen) showHistoryPanel = false;
    activeHistoryMenuId = null;
    editingConversationId = null;
    resetScroll();

    let payload = conversationCache[conversation.sessionId];
    const cached = !!payload;
    if (!payload) {
      // The open chat hides while the picked one loads, so it doesn't show in its place. Its
      // messages stay put until the switch: a reply still arriving for it is saved onto them.
      isOpeningConversation = true;
      isLoadingHistory = true;
      try {
        payload = await loadConversation(apiBaseUrl, userId, conversation.sessionId);
      } catch (e) {
        console.warn('[lc-chatbot] Failed to load conversation:', e);
        // Another chat was picked meanwhile: what shows is now up to that one
        if (navigation !== conversationNavigation) return;
        historyError = '';
        isOpeningConversation = false;
        isLoadingHistory = false;
        return;
      }
    }

    const uiMessages = cached ? withStoppedTurns(payload.messages) : await historyMessagesToUiMessages(payload.messages);
    if (navigation !== conversationNavigation) return;
    conversationCache = { ...conversationCache, [conversation.sessionId]: {...payload, messages: uiMessages} };
    chatJustRestarted = true; // Skip sync — set before sessionId so the effect sees it on first run
    conversationDrafts[sessionId] = inputText;
    sessionId = conversation.sessionId;
    inputText = conversationDrafts[sessionId] ?? getStorage(STORAGE_KEYS.DRAFT + ':' + sessionId, {text: ''}).text;
    updateSessionActivity(sessionId);
    appetizerData = activeRequests[sessionId]?.appetizerData || null;
    streamingMarkdown = activeRequests[sessionId]?.streamingMarkdown || '';
    streamTextDone = !!activeRequests[sessionId]?.streamTextDone;
    pendingFeedback = activeRequests[sessionId]?.pendingFeedback || null;
    stopThinkingMessages();
    if (streamingMarkdown && !streamTextDone) {
      // Already past the thinking/synthesizing phase for this turn — resume
      // showing it rather than restarting the cycle.
      thinkingMessageKey = 'assistant.thinking.final';
    } else if (activeRequests[sessionId] && !activeRequests[sessionId].stopping && !streamingMarkdown) {
      startThinkingMessages();
    }
    messages = uiMessages;
    isOpeningConversation = false;
    turnCount = payload.conversation?.turnCount ?? conversation.turnCount ?? messages.filter(item => item.role === 'user').length;
    hasMoreHistory = false;
    isLoadingHistory = false;
    isRestarted = false;
    isNewSession = false;
    saveMessagesToStorage();
    await scrollToBottom({ instant: true });
  }

  async function openSettings() {
    showSettings = true;
    settingsError = '';

    if (isModerator && !settingsLoaded && apiBaseUrl) {
      isLoadingSettings = true;
      try {
        const defaults = await fetchPromptDefaults(apiBaseUrl);
        defaultPromptSlugs = {
          corePromptSlug: defaults.corePromptSlug || '',
          labs: defaults.labs === true
        };
        promptSlugs = {
          corePromptSlug: promptSlugs.corePromptSlug || defaultPromptSlugs.corePromptSlug,
          labs: promptSlugs.labs === true
        };
        settingsLoaded = true;
      } catch (e) {
        settingsError = e.message || 'Failed to load settings.';
      } finally {
        isLoadingSettings = false;
      }
    }
  }

  function closeSettings() {
    showSettings = false;
    settingsError = '';
  }

  function saveSettings() {
    setStorage(STORAGE_KEYS.PROMPT_SLUGS, {
      corePromptSlug: promptSlugs.corePromptSlug || '',
      labs: promptSlugs.labs === true
    });
    settingsError = '';
  }

  async function resetSettings() {
    settingsError = '';
    if (!apiBaseUrl) {
      settingsError = 'API base URL is missing.';
      return;
    }

    isLoadingSettings = true;
    try {
      const defaults = await fetchPromptDefaults(apiBaseUrl);
      defaultPromptSlugs = {
        corePromptSlug: defaults.corePromptSlug || '',
        labs: defaults.labs === true
      };
      promptSlugs = { ...defaultPromptSlugs };
      setStorage(STORAGE_KEYS.PROMPT_SLUGS, { ...defaultPromptSlugs });
      settingsLoaded = true;
    } catch (e) {
      settingsError = e.message || 'Failed to reset settings.';
    } finally {
      isLoadingSettings = false;
    }
  }

  async function syncSessionState() {
    await loggedOutChatsClaimed;
    if (!userId || !sessionId || !apiBaseUrl) return;

    try {
      const result = await loadHistory(apiBaseUrl, userId, sessionId, null, 20);

      if (result.session) {
        turnCount = result.session.turnCount ?? 0;
      }
      hasMoreHistory = result.hasMore;

      // Only load messages if we don't have any locally
      if (messages.length === 0 && result.messages.length > 0) {
        messages = withStoppedTurns(result.messages.map(m => ({ ...m, noEntryAnimation: true })));
        hasMoreHistory = result.hasMore;
        saveMessagesToStorage();
        scrollToBottom({ instant: true });
      }
    } catch (e) {
      console.warn('[lc-chatbot] Failed to sync session state:', e);
    }
  }

  async function loadMoreHistory() {
    if (!userId || isLoadingHistory || !hasMoreHistory || messages.length === 0) return;

    const oldestMessage = messages[0];
    if (!oldestMessage) return;

    isLoadingHistory = true;
    try {
      const result = await loadHistory(apiBaseUrl, userId, sessionId, oldestMessage.timestamp, 20);
      messages = withStoppedTurns([...result.messages.map(m => ({ ...m, noEntryAnimation: true })), ...messages]);
      hasMoreHistory = result.hasMore;
      saveMessagesToStorage();
    } catch (e) {
      console.warn('[lc-chatbot] Failed to load more history:', e);
    } finally {
      isLoadingHistory = false;
    }
  }

  function saveMessagesToStorage() {
    setStorage(STORAGE_KEYS.MESSAGES + ':' + sessionId, messages);
  }

  async function scrollToBottom({ instant = false } = {}) {
    await tick();
    if (!messageListRef) return;
    const top = messageListRef.scrollHeight - messageListRef.clientHeight;
    // .lc-chatbot-messages has scroll-behavior: smooth for in-conversation scrolling
    // (new replies, etc). Arriving into a conversation that's already scrolled to the
    // bottom should be instant, not an animated scroll the user has to watch play out.
    if (instant) {
      messageListRef.scrollTo({ top, behavior: 'instant' });
    } else {
      messageListRef.scrollTop = top;
    }
  }

  /** Returns the scrollTop value that places el's top edge at the container's top edge. */
  function getScrollTopForElement(el) {
    const containerRect = messageListRef.getBoundingClientRect();
    const elRect = el.getBoundingClientRect();
    return messageListRef.scrollTop + elRect.top - containerRect.top;
  }

  async function scrollToResponseStart({ instant = false } = {}) {
    await tick();
    if (!messageListRef || (!autoScrollEnabled && !instant)) return;
    const behavior = instant ? 'instant' : 'smooth';
    // Prefer to scroll so the .lc-response-package top sits RESPONSE_PACKAGE_TOP_OFFSET px below container top.
    // querySelectorAll returns a NodeList (no Array.at), so spread before indexing.
    const pkgEl = [...messageListRef.querySelectorAll('.lc-response-package')].at(-1);
    if (pkgEl) {
      applyAutoScroll(getScrollTopForElement(pkgEl) - RESPONSE_PACKAGE_TOP_OFFSET, behavior);
      return;
    }

    // Fallback: scroll to the last assistant message top.
    const contents = [...messageListRef.querySelectorAll('.message.assistant .message-content')];
    const lastResponse = contents.at(-1)?.closest('.message.assistant');
    if (!lastResponse) return;
    applyAutoScroll(getScrollTopForElement(lastResponse), behavior);
  }

  async function restoreScroll(top) {
    await tick();
    messageListRef?.scrollTo({ top, behavior: 'instant' });
  }

  function applyAutoScroll(top, behavior = 'smooth') {
    messageListRef.scrollTo({ top: Math.max(0, top), behavior });
  }

  function resetScroll() {
    autoScrollEnabled = true;
  }

  async function scrollToLoadingElement() {
    if (!autoScrollEnabled || !messageListRef) return;
    await tick();
    // Always scroll so the bottom of the loading wrapper (newest step) is visible.
    // We unconditionally target the wrapper bottom rather than checking rects, because
    // in-progress smooth scrolls leave getBoundingClientRect() in an intermediate state
    // that causes the condition checks to incorrectly skip the scroll.
    const el = loadingWrapperRef || messageListRef.querySelector('.lc-loading-wrapper');
    if (!el) return;

    const containerHeight = messageListRef.clientHeight;
    const elTop = getScrollTopForElement(el);
    const elBottom = elTop + el.offsetHeight;

    if (el.offsetHeight <= containerHeight) {
      // Wrapper fits: keep its top in view (don't scroll past the top edge).
      applyAutoScroll(elTop);
    } else {
      // Wrapper taller than viewport: show its bottom (newest content).
      applyAutoScroll(elBottom - containerHeight);
    }
  }

  // Lab compare: the same question again with personalization off, in a throwaway session that
  // is never added to the history. Stop on the main turn stops this one too.
  async function startPlainStream(request, text, chatId) {
    plainArms[chatId] = request;
    comparePlain = { ...comparePlain, [request.messageId]: { status: 'loading', markdown: '' } };
    // Its own session and message ids, kept so Stop can cancel this turn on the server too.
    request.plain = { sessionId: plainSessionIdFor(chatId), messageId: generateMessageId() };
    let outcome;
    try {
      const response = await sendMessageStream(
        apiBaseUrl, userId, request.plain.sessionId, text, {}, promptSlugs, originProp, isModerator,
        promptSlugs.labs === true, { messageId: request.plain.messageId },
        interfaceLang,
        { signal: request.controller.signal, contextOverrides: { personalizationMode: 'off', labCompare: true } }
      );
      outcome = { status: 'done', markdown: response.markdown || '' };
    } catch (e) {
      outcome = e?.name === 'AbortError' ? { status: 'stopped', markdown: '' } : { status: 'error', markdown: '' };
    }
    comparePlain = { ...comparePlain, [request.messageId]: outcome };
    if (plainArms[chatId] === request) delete plainArms[chatId];
  }

  // `source`: where on the host page the question was asked from (only askInNewChat passes one)
  async function handleSend({ source = '' } = {}) {
    // Before anything waits: what is in the box now is what is sent. With nothing to send, or an
    // answer still on its way, the microphone goes on
    if (inputText.trim() && !isCurrentSessionSending && !plainArms[sessionId] && !limitReached) {
      dictation?.abort();
      dictation?.dismiss();
    }
    await loggedOutChatsClaimed;
    const text = inputText.trim();
    // A live plain arm blocks new turns, research ones too: its entry must not be overwritten.
    const isFree = !isCurrentSessionSending && !plainArms[sessionId] && !limitReached;
    if (isFree && research.send(text, interfaceLang)) return;
    const isReadyToSend = text && isFree;
    if (!isReadyToSend) return;
    const sendingSessionId = sessionId;
    setSessionSending(sendingSessionId, true);
    activeRequests[sendingSessionId] = {
      messageId: generateMessageId(), controller: new AbortController(), text,
      stopping: false, appetizerData: null,
      // Streaming UX bookkeeping for this turn (see WORD_FADE_MS above).
      streamingMarkdown: '', streamTextDone: false, pendingFeedback: null,
      playedStreamText: '', streamQueue: [], streamDelayMs: null, streamTimer: null,
      contentDoneReceived: false, wordRevealTimes: [], synthesizingShownAt: 0,
      toolWaitActive: false
    };
    const request = activeRequests[sendingSessionId];
    request.compare = showPlainResponse && !!userId;
    delete stopErrors[sendingSessionId];
    conversationDrafts[sendingSessionId] = '';
    // Reset auto-scroll on each new send
    resetScroll();
    // gtag drops an undefined prompts_left (logged in, or not known).
    track('assistant_message_sent', { length: text.length, prompts_left: promptsLeft() });
    // Clear input and draft
    inputText = '';
    setStorage(STORAGE_KEYS.DRAFT, { text: '' });

    // Create user message. It shows straight away; the location pin under it waits on a
    // ref lookup, so it's added when that returns.
    const pageUrl = window.location.href;
    const locationRef = null;
    const userMessage = {
      messageId: request.messageId,
      sessionId: sendingSessionId,
      userId,
      role: 'user',
      content: text,
      timestamp: new Date().toISOString(),
      status: 'sending',
      locationRef
    };

    messages = withStoppedTurns([...messages, userMessage]);
    saveMessagesToStorage();
    // Phones: the emptied text box shrinks right after, which would cut a smooth scroll short
    if (isFullscreen) pinChatToBottom(() => messageListRef);
    else scrollToBottom();

    appetizerData = null;
    streamingMarkdown = '';
    streamTextDone = false;
    toolWaitActive = false;
    pendingFeedback = null;
    startThinkingMessages();
    updateSessionActivity(sendingSessionId);

    const provisionalConversation = {
      sessionId: sendingSessionId,
      title: getDefaultConversationTitle(text),
      createdAt: userMessage.timestamp,
      lastActivity: userMessage.timestamp,
      messageCount: messages.length,
      turnCount: turnCount || 0
    };
    upsertConversationSummary(provisionalConversation);
    conversationCache = {
      ...conversationCache,
      [sendingSessionId]: {
        conversation: provisionalConversation,
        messages: [...messages]
      }
    };

    // Streaming playback for this turn only -- closes over `request` and
    // `sendingSessionId` so concurrent sends in other sessions never collide.
    // Streamed text and timers are kept on `request` itself (background-safe,
    // and restored by openConversation when switching back); the top-level
    // streamingMarkdown/streamTextDone/pendingFeedback are only touched while
    // this session is the one currently shown.
    let onStreamDrained = null;

    function showCompleteWords() {
      for (let end = request.playedStreamText.length; end > request.streamingMarkdown.length; end--) {
        if (!/\s/.test(request.playedStreamText[end - 1])) continue;
        const candidate = request.playedStreamText.slice(0, end);
        // A bare list marker ("1. " or "- ") would render as an empty bullet.
        if (!hasOpenMarkup(candidate) && !/(^|\n)\s*(\d+\.|[-*])\s*$/.test(candidate)) {
          request.streamingMarkdown = candidate;
          if (sessionId === sendingSessionId) streamingMarkdown = candidate;
          return;
        }
      }
    }

    function showAllPlayedText() {
      if (request.playedStreamText.length > request.streamingMarkdown.length) {
        request.streamingMarkdown = request.playedStreamText;
        if (sessionId === sendingSessionId) streamingMarkdown = request.playedStreamText;
      }
    }

    function playStreamQueue() {
      request.streamTimer = null;
      const now = performance.now();
      let released = '';
      while (request.streamQueue.length && request.streamQueue[0].at + request.streamDelayMs <= now) {
        released += request.streamQueue.shift().text;
      }
      // The marker itself renders as nothing; it only flips the shimmer on
      // (or, once real words follow it, back off) at the moment playback
      // reaches it -- not whenever the server-side event actually arrived.
      if (released.includes(TOOL_WAIT_MARKER)) {
        released = released.split(TOOL_WAIT_MARKER).join('');
        request.toolWaitActive = true;
        if (sessionId === sendingSessionId) toolWaitActive = true;
      } else if (released && request.toolWaitActive) {
        request.toolWaitActive = false;
        if (sessionId === sendingSessionId) toolWaitActive = false;
      }
      if (released) {
        request.playedStreamText += released;
        showCompleteWords();
      }
      if (request.streamQueue.length) {
        request.streamTimer = setTimeout(playStreamQueue, request.streamQueue[0].at + request.streamDelayMs - now);
      } else {
        onStreamDrained?.();
        finishStreamIfDone();
      }
    }

    function queueStreamDelta(delta) {
      request.streamQueue.push({ text: delta, at: performance.now() });
      if (request.streamDelayMs === null) {
        if (request.streamTimer) return;
        const isForeground = sessionId === sendingSessionId;
        if (isForeground) showFinalThinkingMessage();
        const shownAt = request.synthesizingShownAt || performance.now() + getThinkingMessageFadeMs();
        // A backgrounded session has nothing on screen to hold, so skip the wait.
        const revealAt = isForeground ? Math.max(performance.now(), shownAt + SYNTHESIZING_MIN_MS) : performance.now();
        request.streamTimer = setTimeout(() => {
          // The queue can be empty here: text handed over can be taken back (see onPartial).
          request.streamDelayMs = revealAt - (request.streamQueue[0]?.at ?? revealAt);
          // Stop cycling through loading messages, but keep "Synthesizing
          // response" up (no fade) rather than switching to a static
          // "Writing…" label -- it shimmers again whenever playback hits a
          // tool-wait marker (see playStreamQueue), stays still otherwise.
          if (sessionId === sendingSessionId) {
            clearThinkingMessageTimers();
            isThinkingMessageFading = false;
          }
          playStreamQueue();
        }, Math.max(0, revealAt - performance.now()));
        return;
      }
      if (!request.streamTimer) playStreamQueue();
    }

    function finishStreamIfDone() {
      if (!request.contentDoneReceived || request.streamQueue.length || request.streamTimer) return;
      showAllPlayedText();
      request.streamTextDone = true;
      request.toolWaitActive = false;
      if (sessionId === sendingSessionId) {
        streamTextDone = true;
        toolWaitActive = false;
      }
    }

    // Resolves once every queued piece of text is on screen.
    function streamDrained() {
      if (!request.streamQueue.length && !request.streamTimer) return Promise.resolve();
      return new Promise((resolve) => { onStreamDrained = resolve; });
    }

    if (request.compare) startPlainStream(request, text, sendingSessionId);

    try {
      // Resolve location independently; Stop and chat switching remain responsive.
      parseSefariaRef(pageUrl).then(location => {
        userMessage.locationRef = location;
        const cached = conversationCache[sendingSessionId];
        if (cached) cached.messages = cached.messages.map(m => m.messageId === request.messageId ? {...m, locationRef: location} : m);
        if (sessionId === sendingSessionId) {
          messages = messages.map(m => m.messageId === request.messageId ? {...m, locationRef: location} : m);
          saveMessagesToStorage();
        }
      }).catch(() => {});
      const response = await waitForTurn(sendMessageStream(apiBaseUrl, userId, sendingSessionId, text, {
        onProgress: (progress) => {
          if (request.stopping) return;
          if (progress?.type === 'content_done') {
            request.contentDoneReceived = true;
            finishStreamIfDone();
            return;
          }
          if (progress?.type === 'appetizer' && progress.appetizerData) {
            request.appetizerData = progress.appetizerData;
          }
          if (sessionId !== sendingSessionId) return;
          if (progress?.type === 'appetizer' && progress.appetizerData) {
            appetizerData = progress.appetizerData;
            // Dump the full served sentence (frame + topic titles) into `text` so
            // analytics can measure what was actually shown — e.g. "While we prepare
            // a response, explore sources about Prayer." The server sends the
            // comma-joined, locale-aware titles as progress.text; we splice them into
            // the localized sentence frame (same string the user sees).
            if (progress.text) {
              const shownText = get(_)('assistant.appetizer.sentence').replace('{topics}', progress.text);
              track('assistant_element_shown', { feature_name: 'related_topics', text: shownText });
            }
            scrollToLoadingElement();
            return;
          }
          // Once the answer is streaming, leave the scroll position alone.
          if (progress?.type === 'status' && !request.streamingMarkdown) {
            if (/synthesi/i.test(progress.text || '')) {
              showFinalThinkingMessage();
            }
            scrollToLoadingElement();
          }
        },
        onPartial: (delta) => {
          if (request.stopping || !delta) return;
          queueStreamDelta(delta);
        },
        onError: (error) => {
          console.error('[lc-chatbot] Stream error:', error);
        }
      }, promptSlugs, originProp, isModerator, promptSlugs.labs === true, {
        messageId: userMessage.messageId,
        timestamp: userMessage.timestamp
      }, interfaceLang, {
        signal: request.controller.signal, source
      }), request.controller.signal);

      // Let the delayed playback and the last word's fade finish before
      // swapping in the final message.
      await streamDrained();
      showAllPlayedText();
      const didStream = !!request.streamingMarkdown;
      if (didStream && sessionId === sendingSessionId) {
        await new Promise((resolve) => setTimeout(resolve, WORD_FADE_MS));
      }

      const cachedPayload = conversationCache[sendingSessionId];
      const baseMessages = sessionId === sendingSessionId
        ? messages
        : (cachedPayload?.messages || [userMessage]);
      const sentMessages = baseMessages.map(m =>
        m.messageId === userMessage.messageId
          ? { ...m, status: 'sent' }
          : m
      );

      // Each narration round the model wrote gets its own row server-side
      // (ChatMessage.MessageKind.NARRATION, persisted before the final answer)
      // so it's still there on reload -- these mirror those rows here so the
      // narration that was already visible while streaming stays on screen
      // instead of being replaced by the final-answer-only bubble below.
      const narrationMessages = (response.narrationMessages || []).map((narration, i) => ({
        messageId: narration.messageId,
        sessionId: response.sessionId,
        userId,
        role: 'assistant',
        content: narration.content,
        timestamp: narration.timestamp,
        status: 'sent',
        traceId: null,
        toolCalls: [],
        stats: null,
        appetizerData: i === 0 && request.appetizerData ? {...request.appetizerData} : null,
        // Already on screen as streamed text, so don't animate it in again.
        noEntryAnimation: didStream,
        feedback: null
      }));

      // Add assistant response
      const assistantMessage = {
        messageId: response.messageId,
        sessionId: response.sessionId,
        userId,
        role: 'assistant',
        content: response.markdown,
        timestamp: response.timestamp,
        status: 'sent',
        compareKey: request.compare ? request.messageId : undefined,
        personalizationNotice: response.personalizationNotice === true,
        traceId: response.traceId || null,
        toolCalls: response.toolCalls,
        stats: response.stats,
        appetizerData: narrationMessages.length === 0 && request.appetizerData
          ? {...request.appetizerData} : null,
        // Already on screen as streamed text, so don't animate it in again.
        noEntryAnimation: didStream,
        feedback: request.pendingFeedback
      };
      if (feedbackModalMessageId === PENDING_FEEDBACK_ID) {
        feedbackModalMessageId = assistantMessage.messageId;
      }

      const completedMessages = [...sentMessages, ...narrationMessages, assistantMessage];
      if (sessionId === sendingSessionId) {
        toastLeavesScroll = !didStream;
        messages = completedMessages;
        // The flag is for this update only (the toast may not appear with this answer)
        tick().then(() => (toastLeavesScroll = false));
        saveMessagesToStorage();
        // A streamed answer is already in view; jumping to its start would be jarring.
        if (!didStream) scrollToResponseStart();
      } else {
        setStorage(STORAGE_KEYS.MESSAGES + ':' + sendingSessionId, completedMessages);
      }
      const completedConversation = {
        ...(cachedPayload?.conversation || provisionalConversation),
        sessionId: sendingSessionId,
        title: (cachedPayload?.conversation?.title || provisionalConversation.title || completedMessages.find(m => m.role === 'user')?.content?.slice(0, HISTORY_TITLE_MAX_LENGTH) || ''),
        lastActivity: assistantMessage.timestamp,
        // The server's count (refusals don't count); +1 only if it didn't send one.
        turnCount: response.session?.turnCount ?? ((cachedPayload?.conversation?.turnCount || turnCount || 0) + 1),
        messageCount: completedMessages.length
      };
      conversationCache = {
        ...conversationCache,
        [sendingSessionId]: {
          conversation: completedConversation,
          messages: completedMessages
        }
      };
      upsertConversationSummary(completedConversation);
      if (showHistoryPanel) {
        loadConversationPage({ reset: true });
      }

      // Update turn count from server response
      if (response.session && sessionId === sendingSessionId) {
        turnCount = response.session.turnCount ?? 0;
      }
      if (!userId && typeof response.anonResponsesRemaining === 'number') {
        setStorage(STORAGE_KEYS.ANON_RESPONSES_REMAINING, response.anonResponsesRemaining);
        // The answer that used the last free one (a recovered copy of it doesn't count again).
        if (response.anonResponsesRemaining === 0 && !anonLimitReached) {
          track('chat_rate_limit_reached', {
            rate_limit: hostFreeAnswers(),
            total_messages_sent: response.anonMessagesSent
          });
        }
      }
      if (!userId && response.anonResponsesRemaining === 0) {
        markAnonLimitReached();
      }
      if (isFirstTimeUser) {
        isFirstTimeUser = false;
        setStorage(STORAGE_KEYS.HAS_USED, true);
      }
      if (isRestarted) {
        isRestarted = false;
      }

      dispatchEvent('message_sent', {
        messageId: userMessage.messageId,
        sessionId: sendingSessionId,
        toolCalls: response.toolCalls,
        stats: response.stats
      });
      // Only for the chat that opens: an answer to another chat waits for it in History
      if (!isOpen && sessionId === sendingSessionId) responseReady = true;

    } catch (e) {
      if (e?.code === 'stream_cancelled') {
        const cached = conversationCache[sendingSessionId];
        const base = sessionId === sendingSessionId ? messages : (cached?.messages || [userMessage]);
        const sentMessages = base.map(m => m.messageId === request.messageId ? {...m, status: 'sent'} : m);
        // Whatever had already streamed to the screen stays there as the answer
        // (incomplete, but real) -- on top of, not instead of, the usual "stopped,
        // edit or resend" notice and input restore, so it's still clear the
        // answer was cut off and the question is still there to tweak or resend.
        const streamedText = request.streamingMarkdown;
        const cancelledMessages = sentMessages.map(m => m.messageId === request.messageId
          ? {...m, processingState: 'cancelled'} : m);
        // withStoppedTurns inserts the notice right after the cancelled question --
        // the cancelled message is always the last one here, so the notice ends up
        // last too. When there's a partial answer, move it ahead of that notice so
        // the notice reads as explaining the answer, not sitting before it.
        const stopped = withStoppedTurns(cancelledMessages);
        if (streamedText) {
          const notice = stopped.pop();
          stopped.push({
            messageId: `${request.messageId}_partial`,
            sessionId: sendingSessionId,
            userId,
            role: 'assistant',
            content: streamedText,
            timestamp: new Date().toISOString(),
            status: 'sent',
            traceId: null,
            toolCalls: [],
            stats: null,
            appetizerData: request.appetizerData ? {...request.appetizerData} : null,
            noEntryAnimation: true,
            feedback: request.pendingFeedback
          }, notice);
        }
        conversationCache[sendingSessionId] = {...cached, messages: stopped};
        setStorage(STORAGE_KEYS.MESSAGES + ':' + sendingSessionId, stopped);
        conversationDrafts[sendingSessionId] = text;
        setStorage(STORAGE_KEYS.DRAFT + ':' + sendingSessionId, {text});
        if (sessionId === sendingSessionId) {
          messages = stopped;
          inputText = text;
          // Phones: glide to the stop notice above the text box, once the restored question
          // has grown the box (pinChatToBottom holds off the chat-area resize effect meanwhile)
          if (isFullscreen) pinChatToBottom(() => messageListRef);
        }
        track('assistant_response_stopped');
      } else if (e?.status === 403 && e?.code === 'login_required') {
        // The free answers were already used up (e.g. in another tab): no error,
        // just the login prompt. The question goes back to the draft, so it's still
        // in the text box after logging in. Only a logged-out visitor gets this, and
        // they can't switch conversations (New chat and history are locked), so the
        // question is always in the current one.
        messages = messages.filter(m => m.messageId !== userMessage.messageId);
        saveMessagesToStorage();
        inputText = text;
        setStorage(STORAGE_KEYS.DRAFT + ':' + sessionId, { text });
        markAnonLimitReached();
      } else {
        console.error('[lc-chatbot] Send failed:', e);

        // Mark message as failed for other errors
        const cachedPayload = conversationCache[sendingSessionId];
        const baseMessages = sessionId === sendingSessionId
          ? messages
          : (cachedPayload?.messages || [userMessage]);
        const failedMessages = baseMessages.map(m =>
          m.messageId === userMessage.messageId
            ? { ...m, status: STATUS_FAILED }
            : m
        );
        if (sessionId === sendingSessionId) {
          messages = failedMessages;
          saveMessagesToStorage();
        } else {
          setStorage(STORAGE_KEYS.MESSAGES + ':' + sendingSessionId, failedMessages);
        }
        conversationCache = {
          ...conversationCache,
          [sendingSessionId]: {
            conversation: cachedPayload?.conversation || provisionalConversation,
            messages: failedMessages
          }
        };

        dispatchEvent('error', {
          type: 'send_failed',
          messageId: userMessage.messageId,
          error: e.message
        });
      }
    } finally {
      delete activeRequests[sendingSessionId];
      delete stopErrors[sendingSessionId];
      setSessionSending(sendingSessionId, false);
      clearTimeout(request.streamTimer);
      if (sessionId === sendingSessionId) {
        stopThinkingMessages();
        appetizerData = null;
        streamingMarkdown = '';
        streamTextDone = false;
        pendingFeedback = null;
        if (conversationDrafts[sendingSessionId] === text) {
          await tick();
          if (sessionId === sendingSessionId) {
            sizePrompt(inputRef);
            // Phones: focus would open the keyboard over the stop notice (iOS ignores it anyway)
            if (!isFullscreen) {
              inputRef?.focus({ preventScroll: true });
              inputRef?.setSelectionRange(text.length, text.length);
            }
            if (inputRef) inputRef.scrollTop = inputRef.scrollHeight;
            // Smoothly reveal the notice after the restored composer has its final size
            // (phones already started this in the stop handler above)
            if (!isFullscreen) await scrollToBottom();
          }
        }
      }
    }
  }

  async function handleStop() {
    const targetSessionId = sessionId;
    const mainRequest = activeRequests[targetSessionId];
    const request = mainRequest || plainArms[targetSessionId];
    if (!request || request.stopping) return;
    request.stopping = true;
    stopThinkingMessages();
    delete stopErrors[targetSessionId];
    if (!mainRequest) {
      // The main turn already settled; only the lab's plain arm is still running.
      try {
        await cancelStream(apiBaseUrl, { userId, ...request.plain });
      } catch {
        // Fall through: aborting the stream below still ends it on this side.
      }
      request.controller.abort();
      request.stopping = false;
      return;
    }
    if (request.plain) {
      // The lab's plain arm is its own server turn; best effort, the main cancel decides the UI.
      cancelStream(apiBaseUrl, { userId, ...request.plain }).catch(() => {});
    }
    try {
      const outcome = await cancelStream(apiBaseUrl, {
        userId, sessionId: targetSessionId, messageId: request.messageId
      });
      if (activeRequests[targetSessionId] !== request) return;
      // Only a durable server stop may unlock the composer before the stream ends.
      if (outcome.status === 'cancelled') {
        const error = new Error('Turn cancelled');
        error.name = 'AbortError';
        error.code = 'stream_cancelled';
        request.controller.abort(error);
      }
      // Older servers may still return cancelling; completion keeps its normal path.
      if (!['cancelling', 'cancelled', 'complete'].includes(outcome.status)) throw new Error('Cancel not accepted');
    } catch {
      if (activeRequests[targetSessionId] !== request) return;
      request.stopping = false;
      stopErrors[targetSessionId] = true;
      if (sessionId === targetSessionId) startThinkingMessages();
    }
  }

  function researchStatusKey(conversation) {
    return research.enabled ? historyStatusKey(research.statusOf(conversation)) : null;
  }

  function researchPlaceholder() {
    if (researchComposer === 'answer') return 'assistant.research.clarify.placeholder';
    if (researchComposer === 'plan') return 'assistant.research.plan.composer';
    if (researchComposer === 'busy') return 'assistant.research.running.composer';
    if (research.enabled && research.modeOn()) return 'assistant.research.placeholder';
    return research.enabled && research.afterReport ? 'assistant.research.followup.placeholder' : 'assistant.input.placeholder';
  }

  function handleKeydown(e) {
    if (e.key === 'Escape' && research.modeOn() && researchComposer === 'open') {
      e.stopPropagation();
      research.setMode(false);
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  async function handleFeedback(messageId, score) {
    if (!apiBaseUrl) return;
    const isPending = messageId === PENDING_FEEDBACK_ID;
    const target = messages.find(m => m.messageId === messageId);
    if (!isPending && !target?.traceId) return;

    // Show the feedback modal for both likes and dislikes
    feedbackModalMessageId = messageId;
    feedbackComment = '';
    feedbackReason = '';
    feedbackType = score === 1 ? FEEDBACK_UP : FEEDBACK_DOWN;
    showFeedbackModal = true;

    // The streamed answer has no messageId/traceId yet; hold the choice until
    // the final message arrives (handleSend reassigns feedbackModalMessageId).
    if (isPending) {
      const request = activeRequests[sessionId];
      if (request) request.pendingFeedback = feedbackType;
      pendingFeedback = feedbackType;
      return;
    }

    // Update UI immediately to show selection
    messages = messages.map(m =>
      m.messageId === messageId ? { ...m, feedback: feedbackType } : m
    );
  }

  function closeFeedbackModal() {
    showFeedbackModal = false;
    feedbackModalMessageId = null;
    feedbackComment = '';
    feedbackType = null;
    feedbackReason = '';
  }

  async function submitFeedback(includeDetails = true) {
    const target = messages.find(m => m.messageId === feedbackModalMessageId);
    try {
      if (target?.traceId) {
        await sendFeedback(apiBaseUrl, {
          traceId: target.traceId,
          score: feedbackType,
          ...identityFields(userId),
          sessionId,
          messageId: feedbackModalMessageId,
          comment: includeDetails ? feedbackComment : '',
          feedbackReason: includeDetails ? feedbackReason : ''
        });
      }
    } catch (e) {
      console.warn('[lc-chatbot] Feedback failed:', e);
    } finally {
      closeFeedbackModal();
    }
  }

  function handleScroll(e) {
    const el = e.target;
    // Load more when near top (within 50px)
    if (el.scrollTop < 50 && hasMoreHistory && !isLoadingHistory) {
      loadMoreHistory();
    }
  }

  // Genuine user-scroll intent is detected via explicit input events (wheel/touch)
  // rather than scroll-position drift, which programmatic smooth scrolls trip falsely.
  function handleWheel() {
    if (isCurrentSessionSending) autoScrollEnabled = false;
  }

  function handleTouchMove() {
    if (isCurrentSessionSending) autoScrollEnabled = false;
  }

  async function retryMessage(messageId) {
    const failedMessage = messages.find(m => m.messageId === messageId && m.status === STATUS_FAILED);
    if (!failedMessage) return;

    // Remove the failed message and resend
    messages = messages.filter(m => m.messageId !== messageId);
    inputText = failedMessage.content;
    await handleSend();
  }

  // Resize handling
  function startResize(edge, e) {
    e.preventDefault();

    // In docked mode, only allow horizontal resize (e/w)
    const allowHorizontal = edge.includes('w') || edge.includes('e');
    const allowVertical = (edge.includes('n') || edge.includes('s')) && mode !== 'docked';

    if (!allowHorizontal && !allowVertical) return;

    isResizing = true;
    resizeEdge = edge;

    const startX = e.clientX;
    const startY = e.clientY;
    const startWidth = panelWidth;
    const startHeight = panelHeight;

    function onMouseMove(e) {
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;

      const maxHeight = window.innerHeight * MAX_HEIGHT_RATIO;

      if (allowHorizontal) {
        const widthDelta = resizeEdge.includes('w') ? -dx : dx;
        panelWidth = Math.max(MIN_WIDTH, Math.min(startWidth + widthDelta, maxCanvasWidth));
      }

      if (allowVertical) {
        const heightDelta = resizeEdge.includes('n') ? -dy : dy;
        panelHeight = Math.max(MIN_HEIGHT, Math.min(startHeight + heightDelta, maxHeight));
      }
    }

    function onMouseUp() {
      isResizing = false;
      resizeEdge = null;
      setStorage(STORAGE_KEYS.SIZE, { width: panelWidth, height: panelHeight });
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseup', onMouseUp);
    }

    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
  }

  function handleMessageLinkClick(e) {
    const anchor = e.target?.closest?.('a');
    // A plain link (a source sheet, the PageIndex guide) goes where it says, in its own tab
    if (!anchor || anchor.hasAttribute('data-plain-link')) return;

    const href = anchor.getAttribute('href');
    if (!href) return;

    e.preventDefault();

    let resolvedUrl;
    try {
      resolvedUrl = new URL(href, window.location.href);
    } catch {
      return;
    }

    const sheetMatch = resolvedUrl.pathname.match(/^\/sheets\/([^/?#]+)\/?$/);
    if (sheetMatch) {
      const rebasedSheetUrl = `${window.location.origin}/sheets/${sheetMatch[1]}`;
      window.open(rebasedSheetUrl, '_blank', 'noopener,noreferrer');
      return;
    }

    // Only dispatch in-page navigation for Sefaria URLs on a Sefaria host.
    // External links and off-Sefaria embeds fall back to a new tab.
    const isSefariaDomain = (h) => h === '' || h.includes('sefaria.org');
    if (!isSefariaDomain(resolvedUrl.hostname)) {
      window.open(resolvedUrl.href, '_blank', 'noopener,noreferrer');
      return;
    }
    if (!isSefariaDomain(window.location.hostname)) {
      window.open(`${SEFARIA_BASE_URL}${resolvedUrl.pathname}${resolvedUrl.search}${resolvedUrl.hash}`, '_blank', 'noopener,noreferrer');
      return;
    }

    const path = resolvedUrl.pathname + resolvedUrl.search + resolvedUrl.hash;

    navigateHost({ url: path, replaceHistory: true });
  }

  function toggleMenu() {
    showMenu = !showMenu;
  }

  function closeMenu() {
    showMenu = false;
  }

  // Kept in this browser, and the host is told so it can save it to a logged-in user's
  // account (and pass it back as `hide-launcher` on their next page load, on any device).
  function setLauncherHidden(hidden) {
    launcherHidden = hidden;
    setStorage(STORAGE_KEYS.HIDE_LAUNCHER, hidden);
    dispatchEvent('launcher_visibility', { hidden });
  }

  // Log-in and sign-up links that return the visitor to the page they were on
  function accountUrl(path) {
    return `${sefariaBase()}/${path}?next=${encodeURIComponent(location.pathname + location.search)}`;
  }

  // The note under the switch is one sentence with link placeholders ({log_in}, {sign_up},
  // {account_settings}), so translators can order it freely; it's split into text and link
  // parts so each link is its own <a>.
  const ACCOUNT_LINKS = {
    log_in: { href: () => accountUrl('login'), key: 'assistant.floating_button_modal.log_in' },
    sign_up: { href: () => accountUrl('register'), key: 'assistant.floating_button_modal.sign_up' },
    // Straight to the Library Assistant on/off setting on Sefaria's Library Assistant settings tab
    account_settings: { href: () => `${sefariaBase()}/settings/library-assistant#libraryAssistantSetting`, key: 'assistant.floating_button_modal.account_settings' }
  };
  let floatingButtonNoteParts = $derived.by(() => {
    const [key, names] = isLoggedIn
      ? ['assistant.floating_button_modal.main_menu_logged_in', ['account_settings']]
      : ['assistant.floating_button_modal.main_menu_logged_out', ['log_in', 'sign_up']];
    const values = Object.fromEntries(names.map(name => [name, `\u0000${name}\u0000`]));
    return $_(key, { values })
      .split('\u0000')
      .filter(Boolean)
      .map(part => ({ text: part, link: names.includes(part) ? ACCOUNT_LINKS[part] : null }));
  });

  $effect(() => {
    if (!showMenu) return;

    function handleClickOutside(e) {
      if (!e.composedPath().includes(menuContainer)) {
        closeMenu();
      }
    }

    // Defer so the click that opened the menu doesn't immediately trigger close
    const timeoutId = setTimeout(() => {
      document.addEventListener('click', handleClickOutside);
    }, 0);

    return () => {
      clearTimeout(timeoutId);
      document.removeEventListener('click', handleClickOutside);
    };
  });

  // Close a chat history row's kebab menu on an outside click, and blur its
  // trigger so :focus-within stops keeping the kebab icon visible once the
  // mouse moves off the row.
  $effect(() => {
    if (!activeHistoryMenuId) return;

    function handleClickOutsideRowMenu(e) {
      const insideMenu = e.composedPath().some(
        el => el instanceof Element && el.classList?.contains('history-row-menu')
      );
      if (!insideMenu) {
        activeHistoryMenuId = null;
        if (document.activeElement instanceof HTMLElement) {
          document.activeElement.blur();
        }
      }
    }

    const timeoutId = setTimeout(() => {
      document.addEventListener('click', handleClickOutsideRowMenu);
    }, 0);

    return () => {
      clearTimeout(timeoutId);
      document.removeEventListener('click', handleClickOutsideRowMenu);
    };
  });

  function handleRestartConvo() {
    if (!isLoggedIn) return; // locked for logged-out visitors (one conversation only)
    closeMenu();
    if (isFullscreen) showHistoryPanel = false;
    isRestarted = true;
    handleNewChat();
  }

  function normalizeAppetizerData(raw) {
    if (!raw) return null;
    if (raw.topics) return raw;
    return { topics: [{ topicSlug: raw.topicSlug, topicTitle: raw.topicTitle, topicUrl: raw.topicUrl }] };
  }

  function normalizeHostname(value) {
    const trimmed = String(value || '').trim();
    if (!trimmed) return '';
    try {
      return new URL(trimmed.includes('://') ? trimmed : `https://${trimmed}`).hostname;
    } catch {
      return trimmed.split(':')[0];
    }
  }

  /**
   * Returns true for:
   * - sefaria.org, *.sefaria.org, sefaria.org.il, *.sefaria.org.il
   * - hostnames listed in VITE_SEFARIA_HOSTNAMES, comma-separated
   */
  function isSefariaHostname(hostname) {
    const normalized = normalizeHostname(hostname);
    return (
      /(^|\.)sefaria\.org(\.il)?$/.test(normalized) ||
      CONFIGURED_SEFARIA_HOSTNAMES.includes(normalized)
    );
  }

  // Whether the page hosting the widget is a Sefaria page.
  function isOnSefariaPage() {
    return isSefariaHostname(window.location.hostname);
  }

  function refToUrlPath(ref) {
    const m = ref.match(/^(.+?)[\s.](\d[\w:.\-–]*)$/);
    if (!m) {
      return null;
    }
    const book = m[1].trim().replace(/\s+/g, '_');
    const section = m[2].replace(/:/g, '.');
    return `${book}.${section}`;
  }

  function refLabelFromTref(ref) {
    if (!/\s/.test(ref)) {
      const m = ref.match(/^(.+?)\.(\d[\w.\-–]*)$/);
      if (m) {
        return `${m[1].replace(/_/g, ' ')} ${m[2].replace(/\./g, ':')}`;
      }
    }
    return ref;
  }

  /**
   * Base host for ref resolution + links: the current Sefaria host when embedded
   * on one (prod, .org.il, or a cauldron/staging), else canonical prod. This lets
   * the ref API be exercised on whatever environment the widget runs in.
   */
  function sefariaBase() {
    if (isOnSefariaPage()) {
      return window.location.origin;
    }
    return SEFARIA_BASE_URL;
  }

  async function parseSefariaRef(href) {
    const tref = extractCandidateTref(href);
    if (!tref) {
      return null;
    }
    let originalUrl = href;
    try {
      originalUrl = new URL(href, sefariaBase()).href;
    } catch {
      originalUrl = `${sefariaBase()}/${refToUrlPath(tref) || tref}`;
    }
    const refData = await fetchRefData(tref);
    if (refData && refData.is_ref) {
      const label = (interfaceLang === 'he' && refData.hebrew) ? refData.hebrew : refData.normalized;
      return { label, url: originalUrl };
    }
    // Fallback (feature: location pin) — /api/ref unavailable: derive URL+label from the tref.
    const fallbackPath = refToUrlPath(tref);
    if (!fallbackPath) {
      return null;
    }
    return { label: refLabelFromTref(tref), url: originalUrl };
  }

  function findRefLikeString(value) {
    const decoded = decodeURIComponent(String(value || ''));
    const matches = decoded.match(/[A-Za-z][A-Za-z0-9_'’\-]*(?:_[A-Za-z0-9_'’\-]+)*\.\d[\w.:\-–]*/g) || [];
    return matches.find(match => !/^(v|version|lang)\./i.test(match)) || null;
  }

  function extractCandidateTref(href) {
    let url;
    try {
      url = new URL(href, sefariaBase());
    } catch {
      return null;
    }
    if (!isSefariaHostname(url.hostname)) {
      return null;
    }
    const path = decodeURIComponent(url.pathname).replace(/^\//, '').replace(/\/$/, '');
    const routeOnly = /^(texts|topics|sheets|search|profile|collections|groups|community|static|api|questions|calendars|donate|account|login|register)$/i;
    const skip = /^(topics|sheets|search|profile|collections|groups|community|static|api|questions|calendars|donate|account|login|register)\//i;
    if (!path || skip.test(path)) {
      return null;
    }
    if (/^texts\//i.test(path)) {
      const refLikeSegment = path
        .split('/')
        .reverse()
        .find(segment => /\.\d/.test(segment));
      return refLikeSegment || findRefLikeString(`${url.search} ${url.hash}`);
    }
    if (routeOnly.test(path)) {
      return findRefLikeString(`${url.search} ${url.hash}`);
    }
    return path;
  }

  async function fetchRefData(tref) {
    try {
      const res = await fetch(`${sefariaBase()}/api/ref/${encodeURIComponent(tref)}`);
      if (!res.ok) {
        return null;
      }
      return await res.json();
    } catch {
      return null;
    }
  }

  function handleLocationClick(url) {
    try {
      const urlObj = new URL(url);
      const hostname = urlObj.hostname;
      if (isSefariaHostname(hostname)) {
        navigateHost({ url });
      } else {
        window.open(url, '_blank', 'noopener,noreferrer');
      }
    } catch {
      window.open(url, '_blank', 'noopener,noreferrer');
    }
  }

  function handleAppetizerClick(topicSlug, topicUrl) {
    if (isOnSefariaPage()) {
      // In-page navigation via ReaderApp's existing event listener
      navigateHost({ url: `/topics/${topicSlug}` });
    } else {
      // Off-site: open topic page in new tab
      window.open(topicUrl || `${SEFARIA_BASE_URL}/topics/${topicSlug}`, '_blank', 'noopener,noreferrer');
    }

    const el = $host();
    if (el) {
      el.dispatchEvent(new CustomEvent('appetizer_click', {
        detail: { topicSlug, sessionId },
        bubbles: true,
        composed: true
      }));
    }
  }

  function getEmptyStateMessage() {
    if (isFirstTimeUser) return welcomeMessage;
    if (isRestarted) return restartMessage;
    if (isNewSession) return newSessionMessage;
    return welcomeMessage;
  }

</script>

<!-- Design system tokens (see src/lib/designSystem.js), as text, never as HTML. A preview, when the
     host asks for one, comes after the bundled tokens and overrides them. -->
<svelte:element this={'style'} data-design-system>{designSystemCss}</svelte:element>
{#if designSystemPreviewCss}
  <svelte:element this={'style'} data-design-system-preview>{designSystemPreviewCss}</svelte:element>
{/if}

<div
  class="lc-chatbot-container"
  class:mode-floating={layout === 'floating'}
  class:mode-docked={layout === 'docked'}
  class:mode-fullscreen={layout === 'fullscreen'}
  class:is-open={isOpen}
  class:interface-hebrew={interfaceLang === 'he'}
  class:sheet-moving={sheetOffset > 0 || sheetSettling}
>
  <span class="sr-only" aria-live="polite">{responseReady ? $_('assistant.header.response_ready_announcement') : ''}</span>
  {#if research.enabled}<span class="sr-only" role="status" data-testid="la-research-status">{research.announcement}</span>{/if}
  {#if !isOpen}
    {#if !launcherHidden}
      <AskLauncher label={launcherLabel} ready={responseReady} onclick={() => askFromLauncher()} />
    {/if}
  {:else}
    <!-- Chat Panel -->
    <div
      bind:this={panelRef}
      class="lc-chatbot-panel"
      onkeydown={onPanelKeydown}
      onkeydowncapture={onPanelKeydownCapture}
      class:resizing={isResizing}
      class:sheet-settling={sheetSettling}
      class:sheet-lifted={sheetOffset > 0 || sheetSettling}
      style={isFullscreen ? sheetStyle : desktopPanelStyle}
      role="dialog"
      aria-modal={isFullscreen ? 'true' : undefined}
      tabindex="-1"
      aria-label={$_('assistant.header.chatWindow')}
    >
      <!-- Resize Handles - visual-only affordances for mouse resizing -->
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-n" onmousedown={(e) => startResize('n', e)}></div>
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-s" onmousedown={(e) => startResize('s', e)}></div>
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-e" onmousedown={(e) => startResize('e', e)}></div>
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-w" onmousedown={(e) => startResize('w', e)}></div>
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-ne" onmousedown={(e) => startResize('ne', e)}></div>
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-nw" onmousedown={(e) => startResize('nw', e)}></div>
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-se" onmousedown={(e) => startResize('se', e)}></div>
      <!-- svelte-ignore a11y_no_static_element_interactions a11y_no_noninteractive_element_interactions -->
      <div class="resize-handle resize-sw" onmousedown={(e) => startResize('sw', e)}></div>

      <!-- Header -->
      <div class="lc-chatbot-dimmable" class:dimmed={!!deletingConversation}>
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
      <header
        class="lc-chatbot-header"
        role="banner"
        use:sheetDrag={{
          enabled: isFullscreen,
          onMove: (offset) => { sheetOffset = offset; },
          onSettle: (settling) => { sheetSettling = settling; },
          onClose: closePanel
        }}
      >
        {#if isFullscreen}<span class="sheet-grabber" aria-hidden="true"></span>{/if}
        <div class="header-left">
          {#if reportShown}
            <button type="button" class="report-back" onclick={closeReport}>
              <ResearchIcon name="back" size={18} />{$_('assistant.research.report.back')}
            </button>
          {:else}
          <h2>
            <!-- Same drawn ✦ as the Ask button; as text it looked different from the other entry points -->
            <svg class="header-sparkle" width="12" height="12" viewBox="0 0 24 24" aria-hidden="true">
              <path fill="currentColor" d="M12 0C12.6 6.6 17.4 11.4 24 12C17.4 12.6 12.6 17.4 12 24C11.4 17.4 6.6 12.6 0 12C6.6 11.4 11.4 6.6 12 0Z"/>
            </svg>
            <span class="header-title-text">{$_('assistant.title')}{#if testingVersion} (V{testingVersion}){/if}</span>
          </h2>
          {/if}
        </div>
        <div class="header-actions">
          <!-- Logged out, history is locked. aria-disabled (not disabled) keeps it
               focusable and hoverable, so its tooltip and label can say why. With no
               data-feature-name, a locked click sends no analytics event. -->
          <HeaderButton
            className="history-btn"
            title={$_(isLoggedIn ? 'assistant.header.history.tooltip' : 'assistant.header.history.login_tooltip')}
            onClick={(e) => { e.stopPropagation(); if (!isLoggedIn) return; showHistoryPanel ? closeHistoryPanel('chat_history_toggle') : openHistoryPanel(); }}
            aria-expanded={isLoggedIn ? showHistoryPanel : undefined}
            aria-disabled={isLoggedIn ? undefined : 'true'}
            data-feature-name={isLoggedIn ? 'chat_history_toggle' : undefined}
          >
            <img src="{staticIconsBaseUrl}/history.svg" alt="" width="18" height="18" />
          </HeaderButton>
          {#if !isFullscreen}
          <HeaderButton
            className="panel-btn"
            title={(mode === 'floating') ? $_('assistant.header.dock.tooltip') : $_('assistant.header.undock.tooltip')}
            onClick={(e) => { e.stopPropagation(); toggleMode(); }}
          >
            <img
              src="{staticIconsBaseUrl}/{(mode === 'floating') ? 'expand' : 'picture-in-picture-2'}.svg"
              alt=""
              width="18"
              height="18"
            />
          </HeaderButton>
          {/if}
          <div class="menu-container" bind:this={menuContainer}>
            <HeaderButton className="menu-btn" onClick={toggleMenu} title={$_('assistant.header.moreOptions')} aria-expanded={showMenu} data-feature-name="menu_button">
              <img src="{staticIconsBaseUrl}/ellipsis-vertical.svg" alt="" width="18" height="18" />
            </HeaderButton>
            {#if showMenu}
              <div class="menu-dropdown" role="menu">
                {#if isModerator}
                  <button class="menu-item" aria-label={$_('assistant.menu.settings.aria')} onclick={() => { openSettings(); closeMenu(); }} role="menuitem">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                      <circle cx="12" cy="12" r="3"></circle>
                      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c0 .64.38 1.22.97 1.49.22.1.46.15.7.15H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"></path>
                    </svg>
                    {$_('assistant.menu.settings')}
                  </button>
                {/if}
                <!-- Logged out, New chat is locked with a login tooltip: aria-disabled (not
                     disabled) so the tooltip can show, and no data-feature-name while locked. -->
                <button
                  class="menu-item"
                  aria-label={$_('assistant.menu.restart.aria')}
                  data-feature-name={isLoggedIn ? 'new_chat_button' : undefined}
                  onclick={handleRestartConvo}
                  disabled={isLoggedIn && messages.length === 0}
                  aria-disabled={isLoggedIn ? undefined : 'true'}
                  use:tooltip={isLoggedIn ? '' : $_('assistant.menu.restart.login_tooltip')}
                  role="menuitem"
                >
                  <img src="{staticIconsBaseUrl}/circle-plus.svg" alt="" width="18" height="18" />
                  {$_('assistant.history.header.new.tooltip')}
                </button>
                {#if isLoggedIn}
                  <!-- Personalization opens the Personalized answers section of the Library Assistant tab. -->
                  <a class="menu-item" aria-label={$_('assistant.menu.personalization.aria')} href={settingsHref('personalization', 'personalization_menu_item')} role="menuitem" onclick={closeMenu} data-feature-name="personalization_menu_item">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <path d="M2 21a8 8 0 0 1 10.821-7.487"></path>
                      <path d="M21.378 16.626a1 1 0 0 0-3.004-3.004l-4.01 4.012a2 2 0 0 0-.506.854l-.837 2.87a.5.5 0 0 0 .62.62l2.87-.837a2 2 0 0 0 .854-.506z"></path>
                      <circle cx="10" cy="8" r="5"></circle>
                    </svg>
                    {$_('assistant.menu.personalization')}
                  </a>
                {/if}
                <button class="menu-item" aria-label={$_('assistant.menu.floating_button_aria')} onclick={() => { showFloatingButtonModal = true; closeMenu(); }} role="menuitem" data-feature-name={launcherHidden ? 'show_ask_button_menu_item' : 'hide_ask_button_menu_item'}>
                  <img src="{staticIconsBaseUrl}/{launcherHidden ? 'eye' : 'eye-off'}.svg" alt="" width="18" height="18" />
                  {$_(launcherHidden ? 'assistant.menu.show_floating_button' : 'assistant.menu.hide_floating_button')}
                </button>
                {#if isLoggedIn}
                  <!-- Disable opens the top of the Library Assistant tab, at the on/off switch. -->
                  <a class="menu-item" aria-label={$_('assistant.menu.optOut.aria')} href={settingsHref('', 'disable_assistant_menu_item')} role="menuitem" onclick={closeMenu} data-feature-name="disable_assistant_menu_item">
                    <img src="{staticIconsBaseUrl}/toggle-right.svg" alt="" width="16" height="16" />
                    {$_('assistant.menu.optout')}
                  </a>
                {/if}
                <a class="menu-item" aria-label={$_('assistant.menu.feedback')} href={$_('assistant.menu.feedbackURL')} target="_blank" rel="noopener noreferrer" role="menuitem" onclick={closeMenu} data-feature-name="feedback_menu_item">
                  <img src="{staticIconsBaseUrl}/message-square.svg" alt="" width="18" height="18" />
                  {$_('assistant.menu.feedback')}
                </a>
<a class="menu-item" aria-label={$_('assistant.menu.help.aria')} href={$_('assistant.menu.helpURL')} target="_blank" rel="noopener noreferrer" role="menuitem" onclick={closeMenu} data-feature-name="help_menu_item">
                  <img src="{staticIconsBaseUrl}/info.svg" alt="" width="16" height="16" />
                  {$_('assistant.menu.help')}
                </a>
              </div>
            {/if}
          </div>
          <HeaderButton className="close-btn" onClick={closePanel} title={$_('assistant.header.close.tooltip')}>
            <img src="{staticIconsBaseUrl}/minus.svg" alt="" width="18" height="18" />
          </HeaderButton>
        </div>
      </header>

      <div class="lc-chatbot-body" class:with-history={showHistoryPanel}>
      {#if showHistoryPanel}
        <aside class="chat-history-panel" aria-label={$_('assistant.header.history.aria')}>
          <div class="history-toolbar">
            <div class="history-toolbar-group">
              <Tooltip text={$_('assistant.history.header.new.tooltip')}>
                <button class="history-icon-btn" type="button" aria-label={$_('assistant.history.header.new.aria')} data-feature-name="new_chat_button" onclick={handleRestartConvo} disabled={messages.length === 0}>
                  <img src="{staticIconsBaseUrl}/circle-plus.svg" alt="" width="18" height="18" />
                </button>
              </Tooltip>
              <Tooltip text={$_(historySearchOpen ? 'assistant.history.header.search_close.tooltip' : 'assistant.history.header.search_open.tooltip')}>
                <button
                  class="history-icon-btn"
                  type="button"
                  aria-label={$_(historySearchOpen ? 'assistant.history.header.search_close.aria' : 'assistant.history.header.search_open.aria')}
                  data-feature-name="chat_history_search"
                  onclick={toggleHistorySearch}
                  disabled={historySearchDisabled}
                >
                  <img src="{staticIconsBaseUrl}/search.svg" alt="" width="18" height="18" />
                </button>
              </Tooltip>
            </div>
            <Tooltip text={$_('assistant.history.header.close.tooltip')}>
              <button class="history-icon-btn" type="button" aria-label={$_('assistant.history.header.close.aria')} data-feature-name="chat_history_minimize" onclick={(e) => { e.stopPropagation(); closeHistoryPanel(); }}>
                <img src="{staticIconsBaseUrl}/x.svg" alt="" width="18" height="18" />
              </button>
            </Tooltip>
          </div>

          {#if historySearchOpen}
            <form class="history-search" onsubmit={(e) => { e.preventDefault(); submitHistorySearch('enter_click'); }}>
              <input
                type="search"
                bind:value={historySearchText}
                aria-label={$_('assistant.history.header.search_open.aria')}
                placeholder={$_('assistant.history.search.placeholder')}
                oninput={handleHistorySearchInput}
              />
              <Tooltip text={$_(submittedHistorySearch ? 'assistant.history.search_clear.tooltip' : 'assistant.history.search_submit.tooltip')}>
                <button
                  type="button"
                  class="history-search-submit"
                  class:is-clear={!!submittedHistorySearch}
                  aria-label={$_(submittedHistorySearch ? 'assistant.history.search_clear.aria' : 'assistant.history.search_submit.aria')}
                  data-feature-name={submittedHistorySearch ? 'chat_history_search_clear' : 'chat_history_search_submit'}
                  disabled={!submittedHistorySearch && !historySearchReady}
                  onclick={(e) => { e.stopPropagation(); if (submittedHistorySearch) { clearHistorySearch(); } else { submitHistorySearch('search_icon_click'); } }}
                >
                  <img src="{staticIconsBaseUrl}/{submittedHistorySearch ? 'x' : 'search'}.svg" alt="" width="18" height="18" />
                </button>
              </Tooltip>
            </form>
          {/if}

          {#if historyError}
            <p class="history-error">{historyError}</p>
          {/if}

          <div class="history-list-wrap">
          <div class="history-list" onscroll={handleConversationScroll}>
            {#if conversations.length === 0 && isLoadingConversations}
              <div class="history-loading">{$_('assistant.history.search.loading')}</div>
            {:else if conversations.length === 0}
              <div class="history-empty">
                {#if submittedHistorySearch}
                  <span class="history-empty-icon" aria-hidden="true">
                    <img src="{staticIconsBaseUrl}/search.svg" alt="" width="18" height="18" />
                  </span>
                  <p>{$_('assistant.history.search.empty')}</p>
                {:else}
                  <span class="history-empty-icon" aria-hidden="true">
                    <img src="{staticIconsBaseUrl}/message-square.svg" alt="" width="18" height="18" />
                  </span>
                  <strong>{$_('assistant.history.list.empty.header')}</strong>
                  <p>{$_('assistant.history.list.empty.subheader')}</p>
                {/if}
              </div>
            {/if}

            {#each conversations as conversation (conversation.sessionId)}
              <div class="history-row-wrap">
                {#if editingConversationId === conversation.sessionId}
                  <form class="history-rename-form" onsubmit={(e) => { e.preventDefault(); commitRenameConversation(conversation); }}>
                    <input
                      type="text"
                      maxlength={HISTORY_TITLE_MAX_LENGTH}
                      bind:value={editingConversationTitle}
                      aria-label={$_('assistant.history.rename.aria')}
                      onkeydown={(e) => { if (e.key === 'Escape') cancelRenameConversation(); }}
                      onblur={() => commitRenameConversation(conversation)}
                      use:focusEnd
                    />
                    <button type="submit" aria-label={$_('assistant.history.rename.done.aria')} data-feature-name="rename_saved">
                      <img src="{staticIconsBaseUrl}/check.svg" alt="" width="14" height="14" />
                    </button>
                  </form>
                {:else}
                  <button
                    type="button"
                    class="history-row"
                    class:active={conversation.sessionId === sessionId}
                    data-feature-name="open_old_chat"
                    onclick={() => openConversation(conversation)}
                  >
                    <Tooltip text={conversation.title}>
                      <span class="history-row-title">{conversation.title}</span>
                    </Tooltip>
                    <span class="history-row-date">{#if researchStatusKey(conversation)}{$_(researchStatusKey(conversation))}{' · '}{/if}{formatConversationDate(conversation.lastActivity)}</span>
                  </button>
                  <div class="history-row-menu">
                    <button
                      type="button"
                      class="history-row-menu-trigger"
                      aria-label={$_('assistant.history.more.aria')}
                      aria-expanded={activeHistoryMenuId === conversation.sessionId}
                      onclick={(e) => toggleHistoryRowMenu(conversation, e)}
                    >
                      <img src="{staticIconsBaseUrl}/ellipsis-vertical.svg" alt="" width="12" height="12" />
                    </button>
                    {#if activeHistoryMenuId === conversation.sessionId}
                      <div class="history-row-dropdown" class:flip-up={historyMenuFlipUp} role="menu">
                        <button type="button" role="menuitem" aria-label={$_('assistant.history.rename.aria')} data-feature-name="rename_started" onclick={() => startRenameConversation(conversation)}>
                          <img src="{staticIconsBaseUrl}/pencil.svg" alt="" width="14" height="14" />
                          <span>{$_('assistant.history.menu.rename')}</span>
                        </button>
                        <button type="button" role="menuitem" class="danger" aria-label={$_('assistant.history.delete.aria')} data-feature-name="delete_chat_started" onclick={() => { activeHistoryMenuId = null; deletingConversation = conversation; }}>
                          <img src="{staticIconsBaseUrl}/trash-2-danger.svg" alt="" width="14" height="14" />
                          <span>{$_('assistant.history.menu.delete')}</span>
                        </button>
                      </div>
                    {/if}
                  </div>
                {/if}
              </div>
            {/each}

            {#if conversations.length > 0 && isLoadingConversations}
              <div class="history-loading inline">{$_('assistant.history.search.loading')}</div>
            {/if}
          </div>
          {#if conversations.length > 0}
            <div class="history-list-fade" aria-hidden="true"></div>
          {/if}
          </div>
        </aside>
      {/if}

      <section class="lc-chatbot-canvas">
      {#if showSettings}
        <div class="settings-panel">
          <div class="settings-header">
            <button class="settings-back" onclick={closeSettings} aria-label={$_('assistant.settings.back.aria')}>
              {$_('assistant.settings.back')}
            </button>
            <div class="settings-title">{$_('assistant.settings.title')}</div>
          </div>

          {#if isLoadingSettings}
            <div class="settings-loading">{$_('assistant.settings.loading')}</div>
          {/if}

          {#if settingsError}
            <div class="settings-error">{settingsError}</div>
          {/if}

          <div class="settings-fields">
            <label class="settings-field">
              <span>{$_('assistant.settings.corePromptSlug')}</span>
              <input
                type="text"
                bind:value={promptSlugs.corePromptSlug}
                placeholder="core-8fbc"
                disabled={isLoadingSettings}
              />
            </label>
            <label class="settings-toggle">
              <input
                type="checkbox"
                bind:checked={promptSlugs.labs}
                disabled={isLoadingSettings}
              />
              <span>{$_('assistant.settings.labs')}</span>
            </label>
          </div>

          <div class="settings-actions">
            <button class="settings-save" onclick={saveSettings} disabled={isLoadingSettings}>
              {$_('assistant.settings.save')}
            </button>
            <button class="settings-reset" onclick={resetSettings} disabled={isLoadingSettings}>
              {$_('assistant.settings.reset')}
            </button>
          </div>

          <p class="settings-note">{$_('assistant.settings.note')}</p>
        </div>
      {:else}
      <!-- Message List -->
      <div
        class="lc-chatbot-messages"
        class:clearing={isClearing}
        inert={!!openReport}
        class:has-p13n-toast={showPersonalizationToast || toastLeaving}
        bind:this={messageListRef}
        use:keepAnchorOnResize={isFullscreen}
        onscroll={handleScroll}
        onwheel={handleWheel}
        ontouchmove={handleTouchMove}
        onclick={handleMessageLinkClick}
        role="log"
        aria-label={$_('assistant.messages.aria')}
        aria-live="polite"
      >
        {#snippet feedbackButtons(messageId, feedback)}
          <div class="feedback">
            <div class="feedback-buttons">
              <button
                class="feedback-btn"
                class:active={feedback === FEEDBACK_UP}
                onclick={() => handleFeedback(messageId, 1)}
                aria-label={$_('assistant.feedback.positive')}
              >
                {@html THUMBUP}
              </button>
              <button
                class="feedback-btn"
                class:active={feedback === FEEDBACK_DOWN}
                onclick={() => handleFeedback(messageId, 0)}
                aria-label={$_('assistant.feedback.negative')}
              >
                {@html THUMBDOWN}
              </button>
            </div>
            {#if feedback}
              <p class="feedback-thanks">{$_('assistant.messages.feedbackThanks')}</p>
            {/if}
          </div>
        {/snippet}

        {#snippet assistantBubble(content, showFeedback, feedbackProps)}
          <div class="message assistant" class:failed={feedbackProps?.status === STATUS_FAILED} class:no-entry-animation={feedbackProps?.noEntryAnimation}>
            <div class="message-content">
              {@html renderMarkdown(content)}
            </div>
            {#if feedbackProps?.status === STATUS_FAILED || (showFeedback && feedbackProps)}
              <div class="message-meta">
                {#if feedbackProps?.status === STATUS_FAILED}
                  <button class="retry-btn" aria-label={$_('assistant.messages.retry')} onclick={() => retryMessage(feedbackProps.messageId)}>
                    {$_('assistant.messages.retry')}
                  </button>
                {/if}
                {#if showFeedback && feedbackProps}
                  {@render feedbackButtons(feedbackProps.messageId, feedbackProps.feedback)}
                {/if}
              </div>
            {/if}
          </div>
        {/snippet}

        {#if isLoadingHistory}
          <!-- Lucide loader-circle, spinning as on lucide-animated.com: centered in an empty
               chat, at the top while older messages load above the open one -->
          <div class="loading-indicator" class:centered={visibleMessages.length === 0} role="status" aria-label={$_('assistant.messages.loadingHistory')}>
            <svg class="loading-spinner" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 12a9 9 0 1 1-6.219-8.56"/>
            </svg>
          </div>
        {/if}

        {#if visibleMessages.length === 0 && !isLoadingHistory}
          <div class="empty-state">
            {@render assistantBubble(getEmptyStateMessage(), false, null)}
          </div>
        {/if}

        {#each visibleMessages.map(research.asShown) as item (item.messageId)}
          {#if item.role === 'research'}
            {#if research.enabled}
              <ResearchRun {item} {research} onSend={sendQuestion} />
            {/if}
          {:else if item.role === 'stopped'}
            {#if item.appetizerData || item.showNotice}
              <div class="message assistant no-entry-animation stopped-message">
                {#if item.appetizerData}
                  <TopicAppetizer data={normalizeAppetizerData(item.appetizerData)} streaming={true} onClickTopic={handleAppetizerClick} />
                {/if}
                {#if item.showNotice}<p class="stop-notice">{$_('assistant.stop.message')}</p>{/if}
              </div>
            {/if}
          {:else if item.role === 'assistant'}
            <div class="lc-response-package">
              {#if item.appetizerData}
                <Accordion kind="topics"
                  expanded={!!expandedSections[`${item.messageId}_topics`]}
                  onToggle={() => toggleSection(`${item.messageId}_topics`)}>
                  <TopicAppetizer collapsed data={normalizeAppetizerData(item.appetizerData)} onClickTopic={handleAppetizerClick} />
                </Accordion>
              {/if}
              {#if item.compareKey && comparePlain[item.compareKey]}
                {@const plain = comparePlain[item.compareKey]}
                <div class="lab-compare-wrap">
                <div class="lab-compare" data-testid="lab-compare">
                  <div class="lab-compare-col" data-testid="lab-compare-personalized">
                    <div class="lab-compare-label">Personalized</div>
                    {@render assistantBubble(item.content, item.status === 'sent' && !!item.traceId, item)}
                  </div>
                  <div class="lab-compare-col" data-testid="lab-compare-plain">
                    <div class="lab-compare-label">Plain</div>
                    <div class="message assistant no-entry-animation">
                      <div class="message-content">
                        {#if plain.status === 'loading'}
                          <p>Loading…</p>
                        {:else if plain.status === 'error'}
                          <p>The plain answer failed.</p>
                        {:else if plain.status === 'stopped'}
                          <p>Stopped.</p>
                        {:else}
                          {@html renderMarkdown(plain.markdown)}
                        {/if}
                      </div>
                    </div>
                  </div>
                </div>
                </div>
              {:else}
                {@render assistantBubble(item.content, item.status === 'sent' && !!item.traceId, item)}
              {/if}
            </div>
          {:else}
            <div class="message user" class:no-entry-animation={item.noEntryAnimation}>
              <div class="message-content">
                <p>{item.content}</p>
              </div>
              <div class="message-meta-row">
                <div class="message-meta">
                  {#if item.status === STATUS_FAILED}
                    <button class="retry-btn" aria-label={$_('assistant.messages.retry')} onclick={() => retryMessage(item.messageId)}>
                      {$_('assistant.messages.retry')}
                    </button>
                  {/if}
                  <span class="message-timestamp">{formatMessageTimestamp(item.timestamp)}</span>
                </div>
                {#if item.locationRef}
                  <div class="message-location-tag">
                    <LocationTag label={item.locationRef.label} href={item.locationRef.url} onActivate={handleLocationClick} />
                  </div>
                {/if}
              </div>
            </div>
          {/if}
        {/each}

        {#if isCurrentSessionSending}
          <div class="message assistant">
            <div class="lc-loading-wrapper" bind:this={loadingWrapperRef}>
              {#if appetizerData}
                <div in:fade={{ duration: topicsAppearMs() }}>
                  <TopicAppetizer data={normalizeAppetizerData(appetizerData)} streaming={true} onClickTopic={handleAppetizerClick} />
                </div>
              {/if}
              {#if streamingMarkdown && !isCurrentSessionStopping}
                <div class="lc-streaming-answer">
                  <div class="message-content lc-streaming-content" class:is-writing={!streamTextDone} bind:this={streamEl}></div>
                  {#if streamTextDone}
                    <div class="message-meta">
                      {@render feedbackButtons(PENDING_FEEDBACK_ID, pendingFeedback)}
                    </div>
                  {/if}
                </div>
              {/if}
              {#if !isCurrentSessionStopping && !(streamingMarkdown && streamTextDone)}
                <div class="lc-thinking-block" class:is-writing={!!streamingMarkdown} class:is-paused={toolWaitActive}>
                  <div class="lc-thinking-step">
                    {#if HANUKKAH_ON}
                      <span class="lc-thinking-glyph lc-dreidel" aria-hidden="true">
                        <svg viewBox="0 0 40 56" width="11.43" height="16" focusable="false">
                          <g class="lc-dreidel-tilt">
                            <rect x="17" y="1" width="6" height="12" rx="2.5" />
                            <path class="lc-dreidel-body" d="M5,12 H35 V33 L20,53 L5,33 Z" />
                          </g>
                        </svg>
                      </span>
                    {:else}
                      <span class="lc-thinking-glyph" aria-hidden="true">✦</span>
                    {/if}
                    <span class="lc-thinking-label-wrap" class:is-fading={isThinkingMessageFading}>
                      <span class="lc-thinking-label lc-thinking-label-base">{$_(getThinkingLabelKey(thinkingMessageKey, { hanukkah: HANUKKAH_ON, lang: interfaceLang }))}</span>
                    </span>
                  </div>
                </div>
              {/if}
            </div>
          </div>
        {/if}

        {#if limitReached}
          <div class="message assistant limit-message">
            <div class="message-content">
              <p>
                {$_('assistant.limit.reached')}
              </p>
              <p>
                 <button aria-label={$_('assistant.limit.maxTurnsRestart.aria')} type="button" class="link-like" onclick={handleRestartConvo}>{$_('assistant.limit.startNew')}</button>
              </p>
            </div>
          </div>
        {/if}
      </div>

      {#if stopErrors[sessionId]}
        <p class="stop-error" role="alert">{$_('assistant.stop.error')}</p>
      {/if}
      <!-- Live region: always present (empty), so a screen reader announces the toast inserted into it -->
      <div role="status" data-testid="personalization-live-region">
        {#if showPersonalizationToast}
          <!-- Personalization toast: floats over the bottom of the message list, just above the text box, so the list and
               its scrollbar run all the way down to the text box (Penina, 2026-11-29). Dismissable (see showPersonalizationToast). -->
          <div class="p13n-toast-anchor" style:--p13n-scrollbar="{listScrollbarWidth}px">
            <div class="p13n-toast" data-testid="personalization-toast" bind:this={toastRef}
              onintrostart={() => { toastLeaving = false; }} onoutrostart={() => { toastLeaving = true; }} onoutroend={() => { toastLeaving = false; messageListRef?.style.removeProperty('--p13n-toast-h'); }}
              transition:fly={{ y: 8, duration: reducedMotion() ? 0 : 200 }}>
              <p class="p13n-toast-text">{$_('assistant.personalization.toast.text')}</p>
              <a class="p13n-toast-action" href={settingsHref('personalization', 'personalization_toast')} aria-label={$_('assistant.personalization.toast.manage.aria')} data-feature-name="personalization_toast_manage"
                onclick={() => dismissPersonalizationToast({ focusInput: false })}>{$_('assistant.personalization.toast.manage.link')}</a>
              <button type="button" class="p13n-toast-close" aria-label={$_('assistant.personalization.toast.dismiss.aria')} data-feature-name="personalization_toast_dismiss"
                onclick={() => dismissPersonalizationToast()}>
                <svg width="16" height="16" viewBox="0 0 18 18" fill="none" aria-hidden="true"><path d="M4.5 4.5L13.5 13.5M13.5 4.5L4.5 13.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
              </button>
            </div>
          </div>
        {/if}
      </div>
      <!-- Input Footer -->
      {#if loginRequired}
        <!-- The free answers are used up: the login prompt replaces the text box.
             It doesn't take focus. The host's sign-up options follow the text. -->
        <div class="login-prompt" data-testid="la-login-prompt" use:hostSlot={'signup-options'}>
          <p class="login-prompt-text">{$_('assistant.anon.limit_reached')}</p>
        </div>
      {:else}
        <footer class="lc-chatbot-input" class:with-research={research.enabled} inert={!!openReport}>
          <textarea
            bind:this={inputRef}
            bind:value={inputText}
            onkeydown={handleKeydown}
            oninput={() => dictation?.dismiss()}
            ontouchstart={keyboard.onTouchStart}
            ontouchend={keyboard.onTouchEnd}
            maxlength={effectiveMaxInputChars}
            placeholder={isCurrentSessionFinalizing ? $_('assistant.input.generating') : (limitReached ? "" : $_(researchPlaceholder()))}
            aria-label={$_('assistant.input.aria')}
            enterkeyhint="send"
            rows="1"
            disabled={isCurrentSessionFinalizing || limitReached || researchComposer === 'plan' || researchComposer === 'busy'}
          ></textarea>
          {#if research.enabled}
            <!-- The one bordered box, drawn behind the text box and its buttons. A sibling, not a
                 wrapper, so the text box is never remounted and nothing changes without research. -->
            <div class="composer-box" role="presentation"
              onmousedown={(e) => e.preventDefault()} onclick={() => inputRef?.focus()}></div>
          {/if}
          {#if research.enabled && !limitReached}
            <!-- A new chip for each chat, so a reason asked for in one is not shown in the next -->
            {#key sessionId}
              <ResearchChip on={research.modeOn() || researchComposer === 'busy'}
                unavailable={(research.researched || !research.available) && researchComposer === 'open'}
                reason={research.researched ? 'assistant.research.once' : 'assistant.research.unavailable'}
                fixed={researchComposer !== 'open'} onToggle={research.setMode} />
            {/key}
          {/if}
          {#if dictationShown && !limitReached}
            <DictationButton bind:this={dictation} bind:text={inputText} field={inputRef}
              max={effectiveMaxInputChars} lang={dictationLang} chat={`${userId} ${sessionId}`} off={dictationOff} />
          {/if}
          {#if showStop || research.canStop}
            {@const stopLabel = research.canStop ? 'assistant.research.stop' : 'assistant.stop.aria'}
            <Tooltip text={isFullscreen ? '' : $_(research.canStop ? stopLabel : 'assistant.stop.tooltip')}>
              <button type="button" class="stop-btn" class:primary={research.canStop} onclick={() => research.canStop ? research.stop() : handleStop()}
                disabled={research.canStop ? research.stopping : isCurrentSessionStopping} aria-label={$_(stopLabel)}>
                <img src={stopIcon} alt="" width="18" height="18" />
              </button>
            </Tooltip>
          {:else}
          <button
            class="send-btn"
            onclick={() => handleSend()}
            disabled={!inputText.trim() || isCurrentSessionSending || !!plainArms[sessionId] || limitReached || researchComposer === 'plan'}
            aria-label={$_('assistant.input.send.tooltip')}
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <line x1="22" y1="2" x2="11" y2="13"></line>
              <polygon points="22 2 15 22 11 13 2 9 22 2"></polygon>
            </svg>
          </button>
          {/if}
        </footer>
      {/if}
      {#if openReport}
        {#key openReport.run.id}
          <ResearchReport report={openReport.run.report} banner={viewOf(openReport.run).banner}
            runId={openReport.run.id} {research} onAsk={askAboutReport}
            base={research.sefariaBase} date={openReport.restored ? openReport.run.startedAt : null}
            onLink={handleMessageLinkClick}
            onMap={hasMap(openReport.run) ? (e) => research.showMap(openReport.run.id, e.currentTarget) : null}
            at={research.place(openReport.run.id)} onPlace={research.setPlace.bind(null, openReport.run.id)} />
        {/key}
      {/if}
      {#if openMap}
        {#key openMap.entry.run.id}
          <ResearchMap bind:this={mapView} run={openMap.entry.run} opener={openMap.opener} base={research.sefariaBase}
            onClose={research.closeMap} onLink={handleMessageLinkClick} />
        {/key}
      {/if}
      {/if}
      </section>
      </div>
      </div>

      <!-- Feedback Modal -->
      {#if showFeedbackModal}
        <!-- svelte-ignore a11y_no_static_element_interactions -->
        <div class="feedback-modal-overlay" onclick={closeFeedbackModal} onkeydown={(e) => e.key === 'Escape' && closeFeedbackModal()}>
          <!-- svelte-ignore a11y_no_static_element_interactions -->
          <div class="feedback-modal" onclick={(e) => e.stopPropagation()}>
            <h3 class="feedback-modal-title">{$_('assistant.feedback.modal.title')}</h3>
            <p class="feedback-modal-subtitle">{$_('assistant.feedback.modal.subtitle')}</p>
            {#if feedbackType === FEEDBACK_DOWN}
              <div class="feedback-modal-field">
                <label for="select" class="feedback-modal-select-label">{$_('assistant.feedback.modal.issueLabel')}</label>
                <select
                  id="select"
                  class="feedback-modal-select"
                  class:is-placeholder={!feedbackReason}
                  bind:value={feedbackReason}
                >
                  <option value="" disabled>{$_('assistant.feedback.modal.selectIssue')}</option>
                  {#each DISLIKE_REASONS as issue}
                    <option value={issue.value}>{issue.label}</option>
                  {/each}
                </select>
              </div>
            {/if}
            <textarea
              class="feedback-modal-input"
              bind:value={feedbackComment}
              placeholder={feedbackType === FEEDBACK_DOWN ? $_('assistant.feedback.modal.placeholder.detailed') : $_('assistant.feedback.modal.placeholder.optional')}
            />
            <div class="feedback-modal-actions">
              <button
                class="feedback-modal-btn submit"
                onclick={() => submitFeedback(true)}
                disabled={feedbackType === FEEDBACK_DOWN && !feedbackReason}
              >
                {$_('assistant.feedback.modal.submit')}
              </button>
              <button class="feedback-modal-btn skip" onclick={() => submitFeedback(false)}>
                {$_('assistant.feedback.modal.skip')}
              </button>
            </div>
          </div>
        </div>
      {/if}
      {#if showFloatingButtonModal}
        <!-- Ask button settings: reuses the feedback modal's card -->
        <!-- svelte-ignore a11y_no_static_element_interactions -->
        <div class="feedback-modal-overlay" onclick={(e) => { if (e.target === e.currentTarget) showFloatingButtonModal = false; }} onkeydown={(e) => e.key === 'Escape' && (showFloatingButtonModal = false)}>
          <div class="feedback-modal floating-button-modal" role="dialog" aria-labelledby="lc-floating-button-modal-title">
            <h3 class="feedback-modal-title" id="lc-floating-button-modal-title">{$_('assistant.floating_button_modal.title')}</h3>
            <label class="floating-button-toggle">
              <span>{$_('assistant.floating_button_modal.toggle')}</span>
              <input
                type="checkbox"
                role="switch"
                aria-label={launcherHidden
                  ? $_('assistant.floating_button_modal.toggle_show_aria')
                  : $_('assistant.floating_button_modal.toggle_hide_aria')}
                checked={!launcherHidden}
                onchange={(e) => setLauncherHidden(!e.currentTarget.checked)}
              />
            </label>
            <p class="floating-button-modal-text">{$_('assistant.floating_button_modal.description')}</p>
            <p class="floating-button-modal-text">
              {#each floatingButtonNoteParts as part}{#if part.link}<a href={part.link.href()}>{$_(part.link.key)}</a>{:else}{part.text}{/if}{/each}
            </p>
            <div class="feedback-modal-actions">
              <button class="feedback-modal-btn submit" onclick={() => { showFloatingButtonModal = false; }}>
                {$_('assistant.floating_button_modal.done')}
              </button>
            </div>
          </div>
        </div>
      {/if}
      {#if deletingConversation}
        <!-- svelte-ignore a11y_no_static_element_interactions -->
        <div class="feedback-modal-overlay delete-modal-overlay" onclick={() => { deletingConversation = null; }}>
          <!-- svelte-ignore a11y_no_static_element_interactions -->
          <div class="feedback-modal delete-modal" onclick={(e) => e.stopPropagation()}>
            <h3 class="feedback-modal-title">{$_('assistant.history.delete_modal.header')}</h3>
            <p class="delete-modal-subtext">{$_('assistant.history.delete_modal.text')}</p>
            <div class="feedback-modal-actions">
              <button class="feedback-modal-btn submit danger" onclick={(e) => { e.stopPropagation(); trackAssistantClick('delete_chat_confirmed'); confirmDeleteConversation(); }}>
                {$_('assistant.history.delete_modal.delete')}
              </button>
              <button class="feedback-modal-btn skip" onclick={(e) => { e.stopPropagation(); trackAssistantClick('delete_chat_cancelled'); deletingConversation = null; }}>
                {$_('assistant.history.delete_modal.cancel')}
              </button>
            </div>
          </div>
        </div>
      {/if}
    </div>
  {/if}
</div>

<style>
  /* CSS Custom Properties for theming */
  :host {
    /* Core and semantic tokens come from @sefaria/design-system (injected at the top of the markup).
       Don't redefine them here; to change one, change it in the design system. */

    /* Component tokens: the Library Assistant's own layer. Point them at semantic tokens. */
    --lc-primary: var(--action-primary);
    --lc-primary-hover: #465D7D;
    --lc-bg: #ffffff;
    --lc-body-bg: #F9FAFB;
    --lc-bg-secondary: #FAFAFA;
    --lc-bg-tertiary: #f1f5f9;
    --lc-text: #1e293b;
    --lc-text-secondary: var(--text-secondary);
    --lc-text-muted: #999999;
    --lc-border: #e2e8f0;
    --lc-user-bg: var(--module-primary);
    --lc-user-text: #ffffff;
    --lc-assistant-bg: #f1f5f9;
    --lc-assistant-text: #1e293b;
    --lc-error: #ef4444;
    --lc-sefaria-blue: var(--sefaria-blue);
    --lc-disabled-button: #e6e6e6;
    --lc-disabled-text: #999;
    --lc-submit-white: #FBFDFE;

    --lc-shadow: 0 20px 25px -5px rgb(0 0 0 / 0.1), 0 8px 10px -6px rgb(0 0 0 / 0.1);
    --lc-radius: 16px;
    --lc-radius-sm: 8px;
    --lc-font: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
    --lc-font-size-sm: 12px;
    --lc-font-size: 14px;
    --lc-font-size-lg: 16px;
    --lc-send-size: 40px;
    /* Matches Sefaria reader chrome: #panelWrapBox uses top: 60px; docked column must inset too or it sits under the fixed header */
    --lc-docked-top-offset: 60px;
    --lc-border-strong: var(--core-neutral-gray-300);
    --lc-bg-hover: var(--core-neutral-gray-100);
    --lc-on-primary: var(--core-base-white);
    --lc-icon-primary: var(--icon-muted);
    --lc-icon-muted: var(--icon-muted);
    --lc-topics-bg: var(--module-accent);
    --lc-tooltip-bg: #3a3a3a;
    --lc-tooltip-text: var(--core-base-white);
    --lc-danger: #C03522;
    --lc-danger-hover: #A02C1C;

    display: block;
    font-family: var(--lc-font);
  }

  /* Fill #main row height when docked so the panel stays in view (banners shrink #main, not 100vh) */
  :host(:has(.lc-chatbot-container.mode-docked.is-open)) {
    height: 100%;
    min-height: 0;
    max-height: 100%;
  }

  * {
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }

  /* --lc-launcher-bottom-offset: set by the host to lift the closed widget above its own
     bottom bar (Sefaria's cookie banner) while that bar shows. It always slides there and
     back, at every width and with reduced motion too: a jump reads as a glitch. */
  .lc-chatbot-container {
    position: fixed;
    bottom: calc(24px + var(--lc-launcher-bottom-offset, 0px));
    inset-inline-end: 24px;
    z-index: 9999;
    direction: ltr;
    transition: bottom 0.2s ease;
  }

  .lc-chatbot-container.interface-hebrew {
    direction: rtl;
    font-family: Heebo;
  }

  .lc-chatbot-container.mode-docked.is-open {
    position: static;
    flex-shrink: 0;
    align-self: stretch;
    width: fit-content;
    /* Inset below global header (same band as .multiPanel #panelWrapBox top: 60px); height shrinks so column still fits #main */
    margin-top: var(--lc-docked-top-offset);
    height: calc(100% - var(--lc-docked-top-offset));
    max-height: calc(100% - var(--lc-docked-top-offset));
    min-height: 0;
    padding-bottom: 24px;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    align-items: stretch;
  }

  .lc-chatbot-container.mode-docked .lc-chatbot-panel {
    flex: 1 1 0;
    min-height: 0;
    height: auto;
    max-height: 100%;
    border-radius: 12px;
    box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.08), 0 16px 32px 0 rgba(13, 3, 32, 0.16);
    margin-inline-start: 10px;
    margin-inline-end: 10px;
    margin-bottom: 0;
  }

  .lc-chatbot-container.mode-docked .resize-n,
  .lc-chatbot-container.mode-docked .resize-s,
  .lc-chatbot-container.mode-docked .resize-ne,
  .lc-chatbot-container.mode-docked .resize-nw,
  .lc-chatbot-container.mode-docked .resize-se,
  .lc-chatbot-container.mode-docked .resize-sw {
    display: none;
  }

  /* Full-screen sheet on phones (FULLSCREEN_QUERY) */
  /* Phones read at arm's length: one step up the type scale, 44px touch targets */
  .lc-chatbot-container.mode-fullscreen {
    --lc-send-size: 44px;
    --lc-font-size-sm: 14px;
    --lc-font-size: 16px;
    --lc-font-size-lg: 18px;
    bottom: calc(var(--global-dimension-200) + env(safe-area-inset-bottom) + var(--lc-launcher-bottom-offset, 0px));
    inset-inline-end: var(--global-dimension-200);
  }

  /* The open container is a full-screen backdrop in the panel's colour. Only the panel
     follows the visual viewport (inline top/height), and the viewport reports a closing
     keyboard only after it has gone, so without the backdrop the page flashes through
     where the keyboard was. While the sheet is dragged, the backdrop clears to show the page. */
  /* One step above the host's own bottom bars (Sefaria's cookie banner is also z-index 9999),
     so they can't cover the input; they show again once the sheet closes */
  .lc-chatbot-container.mode-fullscreen.is-open {
    top: 0;
    bottom: 0;
    inset-inline: 0;
    z-index: 10000;
    background: var(--lc-body-bg);
    transition: none;
  }

  .lc-chatbot-container.mode-fullscreen.is-open.sheet-moving {
    background: transparent;
  }

  .mode-fullscreen .lc-chatbot-panel {
    position: absolute;
    top: 0;
    inset-inline: 0;
    width: 100%;
    height: 100%;
    border-radius: 0;
    box-shadow: none;
  }

  .mode-fullscreen .resize-handle {
    display: none;
  }

  /* The header is the sheet's drag handle; the grabber bar sits above the title */
  .mode-fullscreen .lc-chatbot-header {
    position: relative;
    padding: calc(var(--global-dimension-250) + env(safe-area-inset-top)) var(--global-dimension-150) var(--global-dimension-100) var(--global-dimension-200);
    touch-action: none;
    user-select: none;
    -webkit-user-select: none;
  }

  .sheet-grabber {
    position: absolute;
    inset-block-start: calc(var(--global-dimension-100) + env(safe-area-inset-top));
    left: 50%; /* physical, so translateX centres it in RTL too */
    width: 36px;
    height: 5px;
    border-radius: 3px;
    background: var(--lc-border-strong);
    transform: translateX(-50%);
  }

  .mode-fullscreen .lc-chatbot-panel.sheet-settling {
    transition: transform 0.2s ease;
  }

  /* While dragged, the sheet lifts off the page: rounded top and an upward shadow */
  .mode-fullscreen .lc-chatbot-panel.sheet-lifted {
    border-radius: var(--lc-radius) var(--lc-radius) 0 0;
    box-shadow: 0 -1px 3px rgb(0 0 0 / 0.08), 0 -8px 32px rgb(0 0 0 / 0.22);
  }

  .mode-fullscreen .header-actions {
    gap: 0;
  }

  .mode-fullscreen .header-actions :global(:is(.history-btn, .menu-btn, .close-btn)) {
    width: var(--lc-send-size);
    height: var(--lc-send-size);
  }

  .mode-fullscreen .menu-item {
    min-height: 48px;
    padding: var(--global-dimension-150) var(--global-dimension-200);
    font-size: var(--lc-font-size);
  }

  .mode-fullscreen .lc-chatbot-body {
    position: relative;
  }

  /* History covers the chat rather than squeezing it; the chat keeps its scroll position */
  .mode-fullscreen .chat-history-panel {
    position: absolute;
    inset: 0;
    z-index: 2;
    width: auto;
    min-width: 0;
    border: 0;
  }

  .mode-fullscreen .lc-chatbot-messages,
  .mode-fullscreen .history-list {
    overscroll-behavior: contain;
  }

  .mode-fullscreen .lc-chatbot-input {
    padding-bottom: calc(var(--global-dimension-200) + env(safe-area-inset-bottom));
  }

  /* Below 16px, iOS zooms the page when a field takes focus */
  .mode-fullscreen .lc-chatbot-input textarea,
  .mode-fullscreen .history-search input,
  .mode-fullscreen .history-rename-form input,
  .mode-fullscreen .feedback-modal-input,
  .mode-fullscreen .settings-field input {
    font-size: var(--lc-font-size);
  }

  .mode-fullscreen .lc-chatbot-input textarea {
    min-height: var(--lc-send-size);
  }

  .mode-fullscreen .send-btn {
    flex: none;
  }

  /* Reply text: the panel sets no size of its own, so it would follow the host page */
  .mode-fullscreen .message-content {
    font-size: var(--lc-font-size);
    line-height: 1.4;
  }

  .mode-fullscreen .message-content :global(:is(.response-title, .response-generic, .response-section, .response-list, .response-link)) {
    line-height: 1.4;
  }

  .mode-fullscreen .message.assistant .message-content :global(li) {
    margin-bottom: var(--global-dimension-100);
  }

  /* Inline links: block padding widens the tap area without moving the text */
  .mode-fullscreen .message-content :global(a),
  .mode-fullscreen .link-like,
  .mode-fullscreen :global(:is(.lc-topic-link, .trail-ref-link)) {
    padding-block: 6px;
    -webkit-tap-highlight-color: rgb(0 0 0 / 0.08);
  }

  .mode-fullscreen :global(:is(.lc-topic-link, .trail-ref-link, .appetizer-sentence, .progress-trail-entry)) {
    font-size: var(--lc-font-size-sm);
    line-height: 22px;
  }

  /* Rotating loading text ("Searching the library", "Synthesizing response") and its glyph */
  .mode-fullscreen :is(.lc-thinking-glyph, .lc-thinking-label) {
    font-size: var(--lc-font-size-sm);
    line-height: 22px;
  }

  .mode-fullscreen :global(.progress-trail-toggle) {
    min-height: var(--lc-send-size);
    font-size: 13px;
  }

  .mode-fullscreen :global(.lc-accordion-header) {
    min-height: var(--lc-send-size);
  }

  .mode-fullscreen :global(.lc-location-tag) {
    min-height: 36px;
    padding: var(--global-dimension-100) var(--global-dimension-150);
    font-size: var(--lc-font-size-sm);
  }

  .mode-fullscreen :is(.message-timestamp, .message-status, .retry-btn) {
    font-size: 13px;
    line-height: 18px;
  }

  /* The phone timestamp is 18px tall, so the pin steps down 4px + 18px to clear it.
     Same triggers as the desktop rule further down: not the pin itself, nor with Retry. */
  .mode-fullscreen .message-content:hover ~ .message-meta-row .message-meta:not(:has(.retry-btn)) ~ .message-location-tag,
  .mode-fullscreen .message-meta:focus-within:not(:has(.retry-btn)) ~ .message-location-tag {
    transform: translateY(22px);
  }

  .mode-fullscreen .retry-btn {
    min-height: var(--lc-send-size);
    padding: 0 var(--global-dimension-100);
  }

  .mode-fullscreen .feedback-buttons {
    gap: 0;
    margin-inline-start: 0;
  }

  .mode-fullscreen .feedback-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: var(--lc-send-size);
    height: var(--lc-send-size);
    padding: 0;
  }

  .mode-fullscreen .feedback-modal-btn {
    min-height: var(--lc-send-size);
  }

  /* Delete-chat confirmation: phone-sized card, text and equal-width 48px buttons */
  .mode-fullscreen .delete-modal {
    width: 320px;
    padding: var(--global-dimension-300) var(--global-dimension-250) var(--global-dimension-250);
    border-radius: 12px;
  }

  .mode-fullscreen .delete-modal .feedback-modal-title {
    font-size: var(--lc-font-size-lg);
    line-height: 24px;
    margin-bottom: var(--global-dimension-100);
  }

  .mode-fullscreen .delete-modal-subtext {
    font-size: 15px;
    line-height: 22px;
    margin-bottom: var(--global-dimension-300);
  }

  .mode-fullscreen .delete-modal .feedback-modal-actions {
    gap: var(--global-dimension-150);
  }

  .mode-fullscreen .delete-modal .feedback-modal-btn {
    flex: 1 1 0;
    height: 48px;
    font-size: var(--lc-font-size);
    border-radius: var(--lc-radius-sm);
  }

  /* Chat history. Toolbar insets put the icons in line with the header's title and close icon */
  .mode-fullscreen .history-toolbar {
    height: 60px;
    min-height: 60px;
    padding-block: var(--global-dimension-100);
    padding-inline: 6px var(--global-dimension-150);
  }

  .mode-fullscreen .history-toolbar-group {
    gap: var(--global-dimension-100);
  }

  /* Search field: 48px tall, with a full 44px search/clear button at its end */
  .mode-fullscreen .history-search {
    height: 48px;
    margin: 0 var(--global-dimension-150) var(--global-dimension-150);
    padding: 0 1px 0 var(--global-dimension-200);
    gap: var(--spacing-xsmall);
  }

  .mode-fullscreen .history-search input {
    height: 100%;
    line-height: 22px;
  }

  .mode-fullscreen .history-search-submit {
    width: var(--lc-send-size);
    height: var(--lc-send-size);
    flex: 0 0 44px;
  }

  .mode-fullscreen .history-search-submit img {
    width: 22px;
    height: 22px;
  }

  .mode-fullscreen .history-icon-btn {
    width: 44px;
    height: 44px;
    padding: 13px;
  }

  .mode-fullscreen .history-row {
    height: auto;
    min-height: 64px;
    padding-block: 10px;
    padding-inline: var(--global-dimension-200) 48px;
  }

  .mode-fullscreen .history-row-title {
    font-size: var(--lc-font-size);
    line-height: 22px;
  }

  .mode-fullscreen .history-row-date {
    font-size: 13px;
  }

  .mode-fullscreen .history-row-menu {
    inset-block-start: 10px;
    inset-inline-end: 2px;
  }

  .mode-fullscreen .history-row-menu-trigger {
    width: var(--lc-send-size);
    height: var(--lc-send-size);
  }

  .mode-fullscreen .history-row-menu-trigger img {
    width: 22px;
    height: 22px;
  }

  /* Icons: CSS size wins over the width/height attributes */
  .mode-fullscreen :is(.header-actions, .history-icon-btn) img,
  .mode-fullscreen .send-btn svg {
    width: 24px;
    height: 24px;
  }

  .mode-fullscreen .menu-item :is(img, svg),
  .mode-fullscreen .stop-btn img {
    width: 22px;
    height: 22px;
  }

  .mode-fullscreen .feedback-btn :global(svg) {
    width: 22px;
    height: 22px;
  }

  .mode-fullscreen .history-row-dropdown img {
    width: 20px;
    height: 20px;
  }

  /* Rename: a 44px Done button whose 24px check sits right under the header's close X, with
     room between it and a field whose text lines up with the chat titles */
  .mode-fullscreen .history-rename-form {
    gap: var(--global-dimension-200);
    padding-inline: var(--global-dimension-150);
  }

  .mode-fullscreen .history-rename-form img {
    width: 24px;
    height: 24px;
  }

  .mode-fullscreen .history-rename-form button {
    width: var(--lc-send-size);
    height: var(--lc-send-size);
  }

  /* Open clear of the 44px trigger, wide enough for the 15px labels, and inset from the
     screen edge */
  .mode-fullscreen .history-row-dropdown {
    inset-block-start: 44px;
    inset-inline-end: var(--global-dimension-150);
    width: 136px;
  }

  .mode-fullscreen .history-row-dropdown.flip-up {
    inset-block-start: auto;
    inset-block-end: 44px;
  }

  .mode-fullscreen .history-row-dropdown button {
    height: 48px;
    min-height: 48px;
    padding: 0 var(--global-dimension-200);
    font-size: 15px !important;
  }

  .mode-fullscreen .history-row-dropdown button span {
    font-size: 15px;
  }

  /* Empty states (no chats, no search results), loading and error text */
  .mode-fullscreen .history-empty {
    gap: 10px;
    padding-top: 80px;
  }

  .mode-fullscreen .history-empty-icon {
    width: 48px;
    height: 48px;
  }

  .mode-fullscreen .history-empty-icon img {
    width: 24px;
    height: 24px;
  }

  .mode-fullscreen .history-empty strong {
    font-size: var(--lc-font-size);
    line-height: 22px;
  }

  .mode-fullscreen .history-empty p {
    max-width: 260px;
    font-size: 15px;
    line-height: 22px;
  }

  .mode-fullscreen :is(.history-loading, .history-error) {
    font-size: 15px;
    line-height: 22px;
  }

  .mode-fullscreen .history-loading.inline {
    font-size: var(--lc-font-size-sm);
    line-height: 20px;
  }

  .mode-fullscreen .feedback-modal-overlay {
    inset: 0;
    border-radius: 0;
  }

  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }

  /* Chat Panel */
  /* Focused only by code, to move focus into the sheet; its contents show their own focus */
  .lc-chatbot-panel:focus {
    outline: none;
  }

  .lc-chatbot-panel {
    display: flex;
    flex-direction: column;
    min-height: 0;
    background: var(--lc-body-bg);
    border-radius: var(--lc-radius);
    box-shadow: var(--lc-shadow);
    overflow: hidden;
    position: relative;
  }

  .lc-chatbot-panel.resizing {
    user-select: none;
  }

  .lc-chatbot-body {
    display: flex;
    flex: 1 1 0;
    min-height: 0;
    min-width: 0;
    background: var(--lc-body-bg);
  }

  .interface-hebrew .lc-chatbot-body {
    direction: ltr;
  }

  .lc-chatbot-canvas {
    display: flex;
    position: relative; /* the open research report covers it */
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    flex-direction: column;
  }

  .interface-hebrew .lc-chatbot-canvas,
  .interface-hebrew .chat-history-panel {
    direction: rtl;
  }

  .chat-history-panel {
    display: flex;
    flex: 0 0 220px;
    width: 220px;
    min-width: 220px;
    flex-direction: column;
    min-height: 0;
    background: var(--lc-bg-secondary);
    border-inline-end: 1px solid var(--lc-border);
    order: 0;
  }

  .interface-hebrew .chat-history-panel {
    order: 2;
    /* .lc-chatbot-body stays LTR in Hebrew — `order` alone flips the panel to the
       visual right, so the divider facing the canvas is the panel's PHYSICAL left
       edge, not its logical inline-start (which follows this panel's own
       direction:rtl and would resolve to the physical right instead). */
    border-inline-start: 0;
    border-inline-end: 0;
    border-left: 1px solid var(--lc-border);
  }

  .history-toolbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 4px;
    height: 40px;
    min-height: 40px;
    padding-block: 8px;
    padding-inline: 10px 4px;
  }

  .history-toolbar-group {
    display: inline-flex;
    align-items: center;
    gap: 12px;
  }

  .history-icon-btn,
  .history-row-menu-trigger,
  .history-row-dropdown button,
  .history-rename-form button,
  .history-search-submit {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border: none;
    background: transparent;
    color: var(--lc-icon-primary);
    cursor: pointer;
    border-radius: 6px;
    transition: background 0.15s ease, color 0.15s ease;
  }

  .history-icon-btn img,
  .history-row-menu-trigger img,
  .history-row-dropdown img,
  .history-rename-form img,
  .history-search-submit img,
  .header-actions img,
  .menu-item img {
    filter: brightness(0) saturate(100%) invert(41%) sepia(0%) saturate(2%) hue-rotate(150deg) brightness(92%) contrast(87%);
  }

  /* trash-2-danger.svg is pre-colored red; the shared gray filter above would flatten it back to gray */
  .history-row-dropdown button.danger img {
    filter: none;
  }

  .history-icon-btn {
    width: 24px;
    height: 24px;
    padding: 3px;
    border-radius: 6px;
  }

  /* Matches the LA's existing icon-hover convention (see HeaderButton.svelte's
     .menu-btn/.panel-btn/.history-btn), not the hover styling shown in Figma.
     The search bar's icon (search glyph or its clear/X state) never gets a
     hover treatment in either state — see .history-search-submit below. */
  .history-icon-btn:hover:not(:disabled),
  .history-row-dropdown button:hover,
  .history-rename-form button:hover {
    background: var(--lc-bg-tertiary);
    color: var(--lc-text);
  }

  .history-icon-btn:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  .history-search {
    position: relative;
    display: flex;
    align-items: center;
    width: calc(100% - 24px);
    height: 35px;
    margin: 4px 12px 12px;
    padding: 10px 8px 10px 12px;
    border: 1px solid var(--lc-border);
    border-radius: 8px;
    background: var(--lc-bg);
    overflow: hidden;
  }

  .history-search input,
  .history-rename-form input {
    min-width: 0;
    width: 100%;
    border: 1px solid var(--lc-border);
    border-radius: 6px;
    color: var(--lc-text);
    background: var(--lc-bg);
    font: inherit;
    font-size: 12px;
    outline: none;
  }

  .history-search input {
    height: 18px;
    padding: 0;
    border: none;
    border-radius: 0;
    font-size: 14px;
    line-height: 18px;
  }

  /* Our own icon button replaces the native clear affordance (item 16a) */
  .history-search input[type="search"]::-webkit-search-cancel-button {
    -webkit-appearance: none;
    appearance: none;
    display: none;
  }

  .history-search input:focus,
  .history-rename-form input:focus {
    border-color: var(--border-strong);
  }

  .history-search-submit {
    width: 18px;
    height: 18px;
    flex: 0 0 18px;
  }

  .history-search-submit:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  .history-list-wrap {
    position: relative;
    flex: 1 1 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
    border-top: 1px solid var(--lc-border);
  }

  .history-list {
    /* Same scrollbar treatment as .lc-chatbot-messages: no custom styling,
       plain browser default. A custom-styled (narrower) scrollbar gutter is
       reserved by the browser independent of the visible thumb's own width,
       so row content can claim to extend into it via CSS width tricks but
       still gets clipped by the scrollport at the true reserved boundary —
       trying to make row backgrounds reach the edge fought that clipping
       and lost. Matching the messages area sidesteps the problem instead. */
    flex: 1 1 0;
    min-height: 0;
    overflow-y: auto;
    overflow-x: hidden;
    padding: 0;
  }

  .history-list-fade {
    position: absolute;
    inset-inline-start: 0;
    inset-block-end: 0;
    width: 100%;
    height: 43px;
    background: linear-gradient(to top, rgba(250, 250, 250, 0.7), rgba(250, 250, 250, 0.2));
    pointer-events: none;
  }

  .history-row-wrap {
    position: relative;
    min-width: 0;
  }

  .history-row {
    width: 100%;
    height: 53px;
    min-height: 53px;
    display: flex;
    flex-direction: column;
    gap: 1px;
    align-items: stretch;
    justify-content: flex-start;
    padding-block: 4px;
    padding-inline: 12px 6px;
    border: none;
    border-radius: 0;
    background: transparent;
    color: var(--lc-text);
    cursor: pointer;
    font-family: var(--lc-font);
    text-align: start;
    transition: padding 0.1s ease;
  }

  /* Only reserve room for the row-menu trigger once it's actually visible,
     so titles can use the full row width the rest of the time. */
  .history-row-wrap:hover .history-row,
  .history-row-wrap:has(.history-row-menu-trigger[aria-expanded="true"]) .history-row {
    padding-inline-end: 26px;
  }

  .history-row:hover:not(:disabled) {
    background: var(--surface-hover-accent);
  }

  .history-row.active {
    background: var(--surface-selected-accent);
  }

  /* Active + hover keeps the active background — only the kebab menu's own
     hover-visibility (handled elsewhere) changes on hover while active. */
  .history-row.active:hover:not(:disabled) {
    background: var(--surface-selected-accent);
  }

  .history-row:disabled {
    cursor: not-allowed;
    opacity: 0.7;
  }

  .history-row-title {
    display: block;
    min-width: 0;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 14px;
    font-weight: 600;
    line-height: 18px;
    color: var(--lc-text-secondary);
    padding: 3px 4px;
  }

  .history-row.active .history-row-title {
    color: #121212;
  }

  /* .history-row sets font-family: var(--lc-font) (a Latin stack), which
     overrides the Heebo inherited from .lc-chatbot-container.interface-hebrew */
  .interface-hebrew .history-row-title {
    font-family: Heebo, Arial, sans-serif;
    font-weight: 700;
  }

  .history-row-date {
    color: #999;
    font-size: 12px;
    line-height: 20px;
    white-space: nowrap;
    padding-inline-start: 4px;
  }

  .history-row.active .history-row-date {
    color: var(--lc-text-secondary);
  }

  .history-row-menu {
    position: absolute;
    inset-block-start: 10px;
    inset-inline-end: 7px;
    display: flex;
    align-items: center;
    z-index: 3;
  }

  /* Each row's menu is its own stacking context, so the open one must outrank the
     rows below it or their kebabs paint over its dropdown */
  .history-row-menu:has(.history-row-dropdown) {
    z-index: 4;
  }

  .history-row-menu-trigger {
    width: 18px;
    height: 18px;
    opacity: 0;
    color: var(--lc-icon-primary);
  }

  .history-row-wrap:hover .history-row-menu-trigger,
  .history-row-menu:focus-within .history-row-menu-trigger,
  .history-row-menu-trigger[aria-expanded="true"] {
    opacity: 1;
  }

  /* No hover on touch screens: keep rename/delete reachable */
  @media (hover: none) {
    .history-row {
      padding-inline-end: 26px;
    }

    .history-row-menu-trigger {
      opacity: 1;
    }
  }

  .history-row-dropdown {
    position: absolute;
    inset-block-start: 24px;
    inset-inline-end: 0;
    width: 110px;
    background: var(--lc-bg);
    border: 1px solid var(--lc-border);
    border-radius: 6px;
    box-shadow: 0 8px 18px rgba(13, 3, 32, 0.14);
    overflow: hidden;
    z-index: 20;
    font-family: var(--lc-font);
  }

  /* Opens upward instead of downward when there isn't room below within the panel */
  .history-row-dropdown.flip-up {
    inset-block-start: auto;
    inset-block-end: 24px;
  }

  .history-row-dropdown button {
    width: 100%;
    height: 39px;
    min-height: 39px;
    justify-content: flex-start;
    gap: 8px;
    padding: 0 12px;
    border-radius: 0;
    font-family: var(--lc-font);
    font-size: 12px !important;
    font-weight: 400;
    line-height: 21px;
    color: var(--lc-text);
  }

  .history-row-dropdown button span {
    font-size: 12px;
    line-height: 21px;
  }

  .history-row-dropdown button.danger {
    color: var(--lc-danger);
  }

  .history-rename-form {
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 4px;
    align-items: center;
    min-height: 50px;
    padding: 8px;
  }

  .history-rename-form input {
    height: 30px;
    padding: 5px 8px;
    font-size: 14px;
    line-height: 18px;
    font-weight: 600;
  }

  .history-rename-form button {
    width: 26px;
    height: 26px;
  }

  .history-empty,
  .history-loading,
  .history-error {
    color: var(--lc-text-muted);
    font-size: 14px;
    line-height: 20px;
    padding: 32px 16px;
    text-align: center;
  }

  .history-empty {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 8px;
    padding-top: 64px;
  }

  .history-empty-icon {
    width: 36px;
    height: 36px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border-radius: 999px;
    background: var(--core-neutral-gray-200, #ededec);
    color: var(--lc-text-secondary);
  }

  .history-empty-icon img {
    filter: brightness(0) saturate(100%) invert(41%) sepia(0%) saturate(2%) hue-rotate(150deg) brightness(92%) contrast(87%);
  }

  .history-empty strong {
    color: var(--lc-text-secondary);
    font-size: 14px;
    font-weight: 600;
    line-height: 18px;
  }

  .history-empty p {
    max-width: 170px;
    margin: 0 auto;
    color: var(--lc-text-muted);
    font-size: 12px;
    line-height: 16px;
  }

  .history-loading.inline {
    font-size: 12px;
    line-height: 18px;
    padding: 10px 8px;
  }

  .history-error {
    color: var(--lc-danger);
    border-bottom: 1px solid var(--lc-border);
  }

  /* Resize Handles */
  .resize-handle {
    position: absolute;
    background: transparent;
    z-index: 10;
  }

  .resize-n, .resize-s { height: 8px; left: 8px; right: 8px; cursor: ns-resize; }
  .resize-e, .resize-w { width: 12px; top: 8px; bottom: 8px; cursor: ew-resize; }
  .resize-n { top: 0; }
  .resize-s { bottom: 0; }
  .resize-e { right: 0; }
  .resize-w { left: 0; }

  .resize-ne, .resize-nw, .resize-se, .resize-sw { width: 16px; height: 16px; }
  .resize-ne { top: 0; right: 0; cursor: nesw-resize; }
  .resize-nw { top: 0; left: 0; cursor: nwse-resize; }
  .resize-se { bottom: 0; right: 0; cursor: nwse-resize; }
  .resize-sw { bottom: 0; left: 0; cursor: nesw-resize; }

  .lc-chatbot-dimmable {
    display: flex;
    flex-direction: column;
    flex: 1 1 auto;
    min-height: 0;
    transition: opacity 0.15s ease;
  }

  .lc-chatbot-dimmable.dimmed {
    opacity: 0.5;
    pointer-events: none;
  }

  /* Header */
  .lc-chatbot-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 16px 20px;
    background: var(--lc-bg-secondary);
    border-bottom: 1px solid var(--lc-border);
  }

  .header-left {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
    flex-shrink: 1;
  }

  .lc-chatbot-header h2 {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    min-width: 0;
    font-size: var(--lc-font-size-lg);
    white-space: nowrap;
    margin: 0;
    line-height: 1.1;
    color: var(--module-primary);
    font-family: Roboto, Arial, sans-serif;
    font-style: normal;
    font-weight: 600;
  }

  .report-back {
    display: inline-flex; align-items: center; gap: var(--spacing-small); min-height: 28px; margin-block: -5px; padding: 0;
    background: none; border: 0; cursor: pointer; color: var(--module-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size-lg); font-weight: 600; white-space: nowrap;
  }
  .report-back:focus-visible { outline: 2px solid var(--lc-primary); outline-offset: 2px; border-radius: var(--radius-xsmall); }
  .interface-hebrew .report-back :global(svg) { transform: scaleX(-1); }

  /* Research cards and the open report */
  :global(.research-text a:not(.cite:hover)), :global(.research-run a) { color: var(--text-link); text-underline-offset: 2px; }
  :global(.research-text .research-meta) { color: var(--text-secondary); font-size: var(--lc-font-size-sm); }
  :global(.research-info) {
    display: flex; gap: var(--spacing-small); align-items: flex-start;
    padding: var(--spacing-medium); border-radius: var(--radius-small);
    background: var(--feedback-info-background); color: var(--feedback-info-text);
  }
  :global(.research-info svg) { margin-block-start: 3px; }

  .header-title-text {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .interface-hebrew .lc-chatbot-header h2 {
    font-family: Heebo, Arial, sans-serif;
    line-height: normal;
  }


  /* Foundations icon-small (12px) */
  .header-sparkle {
    flex-shrink: 0;
    color: var(--module-primary);
  }

  .header-actions {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-inline-start: 15px;
    flex-shrink: 0;
  }

  .menu-container {
    position: relative;
  }

  .menu-dropdown {
    position: absolute;
    top: 100%;
    margin-top: 4px;
    width: max-content;
    min-width: 200px;
    max-width: 280px;
    background: var(--lc-bg);
    border: 1px solid var(--lc-border);
    border-radius: var(--lc-radius-sm);
    box-shadow: var(--lc-shadow);
    z-index: 100;
    overflow: hidden;
  }

  .menu-dropdown {
      right: auto;
      left: auto;
      inset-inline-start: auto;
      inset-inline-end: 0;
    }


  .menu-item {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 10px 14px;
    background: transparent;
    border: none;
    color: var(--lc-text);
    font-size: 13px;
    font-family: var(--lc-font);
    text-decoration: none;
    cursor: pointer;
    text-align: start;
    white-space: nowrap;
    transition: background 0.15s ease;
  }

  .menu-item:hover:not(:disabled, [aria-disabled="true"]) {
    background: var(--lc-bg-tertiary);
  }

  .menu-item:disabled,
  .menu-item[aria-disabled="true"] {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .menu-item[aria-disabled='true']:hover {
    background: transparent;
  }

  .menu-item svg {
    flex-shrink: 0;
    color: var(--lc-text-secondary);
  }

  /* Message List */
  .lc-chatbot-messages {
    flex: 1 1 0;
    min-height: 0;
    overflow-y: auto;
    /* Vertical scroll only. Without an explicit overflow-x, `overflow-y: auto`
       makes overflow-x compute to `auto` too (CSS spec), so any 1px-too-wide
       child shows a horizontal scrollbar. Clip horizontally so it can never. */
    overflow-x: hidden;
    padding: var(--spacing-medium, 12px) var(--global-dimension-300, 24px) var(--global-dimension-300, 24px) var(--global-dimension-300, 24px);
    display: flex;
    flex-direction: column;
    gap: var(--spacing-large, 16px);
    scroll-behavior: smooth;
  }

  /* Messages */
  .message {
    display: flex;
    flex-direction: column;
    animation: fadeInUp 0.2s ease;
  }

  /* Messages bulk-loaded from history (opening a past conversation, restoring
     on panel open, paginating older messages) shouldn't play the entrance
     animation meant for a newly-sent/streamed message — with 20 messages
     firing it at once, it reads as the whole conversation subtly scrolling. */
  .message.no-entry-animation {
    animation: none;
  }

  @keyframes fadeInUp {
    from {
      opacity: 0;
      transform: translateY(8px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  .message.user {
    max-width: 85%;
    align-self: flex-end;
  }

  .message.assistant {
    align-self: flex-start;
  }

  /* While streaming, the topics box fills the full content width (Figma spec):
     stretch the loading-state assistant message so the box isn't shrink-wrapped.
     Chat bubbles are unaffected — they cap via .message-content's max-width. */
  .message.assistant:has(.lc-loading-wrapper) {
    align-self: stretch;
  }

  /* Response package: stacks topics accordion → thought accordion → answer bubble.
     8px gap between accordions; answer bubble pulled flush (0px) via negative margin. */
  .lc-response-package {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  /* Pull the answer bubble flush against the last accordion (8px gap - 8px = 0px).
     When there are no accordions the bubble is the only child and the gap spec
     does not apply, so we scope this to :not(:first-child). */
  .lc-response-package > .message.assistant:not(:first-child) {
    margin-top: -8px;
  }

  .empty-state .message.assistant .message-content,
  .empty-state .message.assistant .message-content :global(a) {
    color: #575757;
  }

  .message.assistant .message-content :global(ul),
  .message.assistant .message-content :global(ol) {
    padding-inline-start: 20px;
  }

  .message.assistant .message-content :global(li) {
    margin-bottom: 5px;
  }
  .interface-hebrew .message.assistant .message-content :global(li) {
    margin-bottom: 10px;
  }

  .message.user .message-content {
    /* Answers fill the window's width; the user's own bubble keeps the Figma 560px cap. */
    max-width: 560px;
    padding: 12px 16px;
    font-size: var(--lc-font-size);
    word-wrap: break-word;
    color: var(--lc-user-text);
    /* Blue bubble lives on the bubble only — not the whole column — so the
       location tag below renders as a gray pill on the white chat background. */
    background-color: var(--lc-user-bg);
    border-radius: 0 16px 16px 16px;
    border-bottom-right-radius: 4px;
  }

  .message.failed .message-content {
    border: 1px solid var(--lc-error);
    background: #fef2f2;
  }

  .message.limit-message .message-content {
    color: var(--lc-text-secondary);
  }
  .message.limit-message .message-content .link-like {
    background: none;
    border: none;
    padding: 0;
    font: inherit;
    font-weight: bold;
    color: var(--lc-sefaria-blue);
    text-decoration: underline;
    cursor: pointer;
  }

  /* .message-meta (timestamp/retry row) and .message-location-tag (pin) share
     this wrapper's single fit-content column, so a left-aligned retry button
     lines up with the pin's own left edge (right on RTL) instead of the
     message column's full width — see .message-meta's :has(.retry-btn) rule. */
  .message-meta-row {
    display: grid;
    grid-template-columns: fit-content(min(560px, 100%));
    justify-content: end;
    width: 100%;
  }

  .message-meta {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    margin-top: 4px;
    padding: 0 4px;
  }

  /* height:0 + overflow:visible lets the timestamp paint below this box
     without the box itself contributing to the grid row's height — so the
     reserved timestamp space doesn't leave a permanent gap between the
     bubble and whatever comes next (see .message-location-tag below).
     Scoped to user messages only: assistant's .message-meta holds the
     retry button / feedback thumbs, which are never hover-only, so it
     keeps its real (auto) height and reserves space for them normally —
     otherwise they'd float, unreserved, into the next message below. A
     user message's retry button is just as permanent, so it gets the same
     real-height treatment via the :has() rule below. */
  .message.user .message-meta {
    justify-content: flex-end;
    height: 0;
    overflow: visible;
  }

  .message.user .message-meta:has(.retry-btn) {
    height: auto;
    justify-content: space-between;
  }

  .message-timestamp {
    font-size: 11px;
    line-height: 14px;
    color: var(--lc-text-muted);
    white-space: nowrap;
    opacity: 0;
    transition: opacity 0.15s ease;
  }

  /* Hover is scoped to the prompt bubble itself, and :focus-within to the
     retry/timestamp row specifically (not the whole message) — neither the
     pin nor its link should be a trigger. Focusing the pin to click or tab
     to it would otherwise also reveal the timestamp AND (below) shift the
     pin itself out from under the cursor mid-click, turning one click into
     two. */
  .message-content:hover ~ .message-meta-row .message-timestamp,
  .message-meta:focus-within .message-timestamp {
    opacity: 1;
  }

  /* Bubble and pin sit flush by default (no reserved timestamp gap). On
     hover the pin transforms down to make room for the timestamp fading in
     above it — a transform doesn't affect layout, so nothing below this
     message (the next one in the list) ever shifts. Skipped when a retry
     button is present: that row already reserves real height above, so the
     pin's natural (untransformed) position already sits below it. */
  .message-location-tag {
    display: flex;
    justify-content: flex-end;
    margin-top: 4px;
    transform: translateY(0);
    transition: transform 0.15s ease;
    /* Figma: max width = chat bubble width (560px), but never exceed the
       available message column so long refs truncate instead of overflowing. */
    max-width: min(560px, 100%);
  }

  .message-content:hover ~ .message-meta-row .message-meta:not(:has(.retry-btn)) ~ .message-location-tag,
  .message-meta:focus-within:not(:has(.retry-btn)) ~ .message-location-tag {
    transform: translateY(18px);
  }

  .message-status {
    font-size: 11px;
    color: var(--lc-text-muted);
  }

  .message-status.sending {
    color: var(--module-primary);
  }

  .retry-btn {
    font-size: 11px;
    color: var(--lc-error);
    background: none;
    border: none;
    cursor: pointer;
    text-decoration: underline;
    font-family: var(--lc-font);
  }

  .retry-btn:hover {
    color: #dc2626;
  }

  .feedback-buttons {
    display: inline-flex;
    gap: 4px;
    margin-left: 4px;
  }

  .feedback-btn {
    border: none;
    background: transparent;
    padding: 2px 6px;
    cursor: pointer;
    color: var(--lc-disabled-text);
  }

  .feedback-btn:hover,
  .feedback-btn.active {
    color: #666;
  }

  /* Live thinking message shown while the backend prepares the final response. */
  .lc-thinking-block {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    align-self: stretch;
    min-width: 0;
    width: 100%;
    overflow: hidden;
  }
  .lc-thinking-step {
    display: flex;
    align-items: center;
    gap: var(--global-dimension-100, 8px);
    min-height: 20px;
    direction: ltr;
    min-width: 0;
    width: 100%;
    max-width: 100%;
    overflow: hidden;
  }
  .interface-hebrew .lc-thinking-block {
    align-items: flex-end;
    text-align: end;
  }
  .interface-hebrew .lc-thinking-step {
    direction: ltr;
    justify-content: flex-end;
  }
  .interface-hebrew .lc-thinking-glyph {
    order: 2;
  }
  .interface-hebrew .lc-thinking-label-wrap {
    direction: rtl;
    order: 1;
    text-align: right;
  }
  .lc-thinking-glyph,
  .lc-thinking-label {
    font-family: var(--lc-font);
    font-size: 12px;
    line-height: var(--global-dimension-250, 20px);
  }
  .lc-thinking-glyph {
    color: var(--text-secondary, #575757);
  }
  .lc-thinking-glyph {
    flex-shrink: 0;
  }
  /* Hanukkah: a dreidel in the star's gray spins in place of the ✦. The body squashes
     to |cos θ| (min .12) at ~5.5 rad/s around its top centre, with a slow tilt wobble. */
  .lc-dreidel {
    display: inline-flex;
    align-items: center;
  }
  .lc-dreidel svg {
    display: block;
    overflow: visible;
    fill: currentColor;
  }
  .lc-dreidel-tilt {
    transform-origin: 20px 54px;
    animation: lc-dreidel-wobble 1.14s ease-in-out infinite alternate;
  }
  .lc-dreidel-body {
    transform-origin: 20px 0;
    animation: lc-dreidel-spin 0.57s linear infinite;
  }
  @keyframes lc-dreidel-spin {
    0%, 100% { transform: scaleX(1); }
    10%, 90% { transform: scaleX(0.951); }
    20%, 80% { transform: scaleX(0.809); }
    30%, 70% { transform: scaleX(0.588); }
    40%, 60% { transform: scaleX(0.309); }
    45%, 55% { transform: scaleX(0.156); }
    50% { transform: scaleX(0.12); }
  }
  @keyframes lc-dreidel-wobble {
    from { transform: rotate(-7deg); }
    to { transform: rotate(7deg); }
  }
  .lc-thinking-label-wrap {
    position: relative;
    display: inline-flex;
    align-items: center;
    max-width: 100%;
    min-width: 0;
    overflow: hidden;
    transition: opacity 0.6s ease-in-out;
  }
  .lc-thinking-label-wrap.is-fading {
    opacity: 0;
  }
  .lc-thinking-label {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }
  .lc-thinking-label-base {
    color: var(--text-secondary, #575757);
    background-image: linear-gradient(
      100deg,
      currentColor 38%,
      rgba(255,255,255,0.75) 47%,
      rgba(255,255,255,1) 50%,
      rgba(255,255,255,0.75) 53%,
      currentColor 62%
    );
    background-color: currentColor;
    background-size: 250% 100%;
    background-position: 100% 0;
    background-repeat: no-repeat;
    -webkit-background-clip: text;
    background-clip: text;
    -webkit-text-fill-color: transparent;
    animation: lc-thinking-shimmer-ltr 2.4s linear infinite;
  }
  .interface-hebrew .lc-thinking-label-base {
    animation-name: lc-thinking-shimmer-rtl;
  }
  @keyframes lc-thinking-shimmer-ltr {
    from { background-position: 100% 0; }
    to { background-position: 0% 0; }
  }
  @keyframes lc-thinking-shimmer-rtl {
    from { background-position: 0% 0; }
    to { background-position: 100% 0; }
  }
  @media (prefers-reduced-motion: reduce) {
    .lc-thinking-label-wrap {
      transition: none;
    }
    .lc-dreidel-tilt,
    .lc-dreidel-body {
      animation: none;
    }
    .lc-thinking-label-base {
      animation: none;
      background-image: none;
      -webkit-text-fill-color: currentColor;
    }
  }

  /* Streaming: "Synthesizing response" sits close under the text and only
     shimmers while playback is paused on a tool-wait marker (.is-paused) --
     still while real words are flowing. */
  .lc-streaming-content.is-writing :global(> :last-child) {
    margin-bottom: 0;
  }
  .lc-thinking-block.is-writing {
    margin-top: calc(var(--global-dimension-100, 8px) - var(--spacing-large, 16px));
  }
  .lc-thinking-block.is-writing:not(.is-paused) .lc-thinking-label-base {
    animation: none;
    background-image: none;
    -webkit-text-fill-color: currentColor;
  }

  /* Streaming: each new word fades in */
  .lc-streaming-content :global(.lc-word-fade) {
    animation: lc-word-fade 400ms ease-out both;
  }
  @keyframes lc-word-fade {
    from { opacity: 0; }
    to { opacity: 1; }
  }
  @media (prefers-reduced-motion: reduce) {
    .lc-streaming-content :global(.lc-word-fade) {
      animation: none;
    }
  }

  .lc-loading-wrapper {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: var(--spacing-large, 16px);
  }

  /* Loading Indicator */
  .loading-indicator {
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 12px;
    color: var(--lc-icon-muted);
  }

  /* The list's bottom padding is 12px deeper than its top: even it out to center on the canvas */
  .loading-indicator.centered {
    flex: 1;
    padding-block: var(--global-dimension-300) var(--global-dimension-150);
  }

  .loading-spinner {
    animation: spin 0.8s linear infinite;
  }

  @keyframes spin {
    to { transform: rotate(360deg); }
  }

  /* Input Footer */
  /* Shown in place of the text box once a logged-out visitor's free answers are used up. */
  /* Same frame as the input footer it replaces (.lc-chatbot-input). */
  .login-prompt {
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding: 16px 16px 16px 18px;
    border-top: 1px solid var(--lc-border);
    animation: loginPromptIn 0.2s ease;
  }

  .login-prompt-text {
    margin: 0;
    color: var(--text-primary);
    /* Font family is inherited: the widget's font in English, Heebo in Hebrew. */
    font-size: var(--lc-font-size);
    line-height: var(--global-dimension-250);
    text-align: center;
  }

  /* The host's sign-up options: 16px under the text (with the 12px gap), centred.
     Only when there are any, so an empty slot takes no space. Global, because the
     slot is created in code (hostSlot) and has no Svelte scoping class. */
  :global(.login-prompt > slot[name='signup-options']::slotted(*)) {
    margin-top: 4px;
    align-self: center;
  }

  /* Phones: bigger sign-up options. Sefaria sizes its round buttons with these variables
     (defaults 40px, 18px, 20px), which reach the slotted options through the slot. Apple's
     box is bigger because apple.svg has space around the logo: 25px draws it 21px. */
  .mode-fullscreen .login-prompt {
    --lc-signup-option-size: 48px;
    --lc-signup-icon-size: 22px;
    --lc-signup-apple-icon-size: 25px;
  }

  @keyframes loginPromptIn {
    from {
      opacity: 0;
      transform: translateY(6px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .login-prompt {
      animation: none;
    }
  }

  .lc-chatbot-input {
    position: relative;
    display: flex;
    flex-wrap: wrap;
    align-items: flex-end;
    gap: 8px;
    padding: 16px 16px 16px 18px;
    background: transparent;
    border-top: 1px solid var(--lc-border);
  }

  .lc-chatbot-input textarea {
    flex: 1;
    min-height: 40px;
    /* Three text lines, plus the existing vertical padding and borders. */
    max-height: calc(4.2em + 22px);
    overflow-y: auto;
    padding: 10px 14px;
    border: 1px solid var(--lc-border);
    border-radius: var(--lc-radius-sm);
    font-family: var(--lc-font);
    font-size: var(--lc-font-size);
    resize: none;
    outline: none;
    transition: border-color 0.15s ease;
    line-height: 1.4;
  }

  .lc-chatbot-input textarea:focus {
    border-color: var(--border-strong);
  }

  .lc-chatbot-input textarea::placeholder {
    color: var(--lc-text-muted);
  }

  /* Nothing to scroll in a disabled box: no inner scrollbar */
  .lc-chatbot-input textarea:disabled {
    background: var(--lc-bg-secondary);
    cursor: not-allowed;
    overflow: hidden;
  }

  /* With deep research, one bordered box: the text on top; under it the chip at the inline
     start and Send (or Stop) at the inline end. The help line goes below the box. */
  .lc-chatbot-input.with-research {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    align-items: center;
    gap: 0;
    container-type: inline-size;
  }

  .composer-box {
    grid-area: 1 / 1 / 3 / -1;
    align-self: stretch;
    border: 1px solid var(--lc-border);
    border-radius: calc(var(--lc-radius) - 4px);
    background: var(--surface-page);
    cursor: text;
    transition: border-color 0.15s ease;
  }

  .lc-chatbot-input.with-research textarea {
    grid-area: 1 / 1 / 2 / -1;
    position: relative;
    /* Part of the top space is margin, so scrolled text is cut off clear of the box's border */
    margin: 7px 1px 0;
    padding-top: 4px;
    max-height: calc(4.2em + 14px); /* three text lines and the padding; the border is the box's */
    border: 0;
    background: transparent;
  }

  .lc-chatbot-input textarea:focus ~ .composer-box {
    border-color: var(--border-strong);
  }

  .lc-chatbot-input textarea:disabled ~ .composer-box {
    background: var(--lc-bg-secondary);
    cursor: not-allowed;
  }

  .lc-chatbot-input.with-research > :global(.dictation-btn) {
    grid-area: 2 / 2;
    position: relative;
    margin-block: var(--spacing-2xsmall) 9px;
    margin-inline-end: 8px;
  }

  /* Send, or the tooltip around Stop */
  .lc-chatbot-input.with-research > :global(:last-child) {
    grid-area: 2 / 3;
    position: relative;
    margin-block: var(--spacing-2xsmall) 9px;
    margin-inline-end: 9px;
  }

  /* In the narrowest footers (the 300px panel, a 320px phone) the spacing gives way first, then
     the size of the chip's words: with its outline and padding it stays on one line, also in a
     fallback font wider than usual */
  @container (max-width: 300px) {
    .lc-chatbot-input.with-research > :global(.research-chip) {
      margin-inline-start: 4px;
      column-gap: 4px;
      font-size: var(--lc-font-size-sm);
    }
    .lc-chatbot-input.with-research > :global(.dictation-btn) {
      margin-inline-end: 4px;
    }
    /* With a pointer, the microphone's box closes in around its icon; a touch size stays */
    .lc-chatbot-container:not(.mode-fullscreen) .lc-chatbot-input.with-research > :global(.dictation-btn) {
      width: 36px;
    }
    .lc-chatbot-input.with-research > :global(:last-child) {
      margin-inline-end: 4px;
    }
  }

  .send-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    width: var(--lc-send-size);
    height: var(--lc-send-size);
    background: var(--action-primary);
    color: white;
    border: none;
    border-radius: var(--lc-radius-sm);
    cursor: pointer;
    transition: all 0.15s ease;
  }

  .send-btn:hover:not(:disabled) {
    background: var(--lc-primary-hover);
  }

  .send-btn:disabled {
    background: var(--lc-disabled-button);
    cursor: not-allowed;
  }

  .interface-hebrew .send-btn svg {
    transform: scaleX(-1);
  }

  .send-btn:active:not(:disabled) {
    transform: scale(0.95);
  }

  /* Settings Panel */
  .settings-panel {
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 16px 20px 20px;
    overflow: auto;
    flex: 1;
    background: transparent;
  }

  .settings-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .settings-title {
    font-size: var(--lc-font-size);
    font-weight: 600;
    color: var(--lc-text);
  }

  .settings-back {
    border: none;
    background: transparent;
    color: var(--action-primary);
    font-weight: 600;
    cursor: pointer;
    padding: 6px 0;
  }

  .settings-loading {
    font-size: var(--lc-font-size-sm);
    color: var(--lc-text-secondary);
  }

  .settings-error {
    font-size: var(--lc-font-size-sm);
    color: var(--lc-error);
  }

  .settings-fields {
    display: grid;
    gap: 12px;
  }

  .settings-field {
    display: grid;
    gap: 6px;
    font-size: var(--lc-font-size-sm);
    color: var(--lc-text-secondary);
  }

  .settings-field input {
    border: 1px solid var(--lc-border);
    border-radius: var(--lc-radius-sm);
    padding: 8px 10px;
    font-size: 13px;
    font-family: var(--lc-font);
    color: var(--lc-text);
    background: var(--lc-bg-secondary);
  }

  .settings-field input:disabled {
    opacity: 0.6;
  }

  .settings-toggle {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: var(--lc-font-size-sm);
    color: var(--lc-text-secondary);
  }

  .settings-toggle input {
    width: 16px;
    height: 16px;
    accent-color: var(--lc-primary);
  }

  .settings-toggle input:disabled {
    opacity: 0.6;
  }

  .settings-note {
    font-size: var(--lc-font-size-sm);
    color: var(--lc-text-muted);
  }

  .settings-actions {
    display: flex;
    gap: 10px;
    align-items: center;
  }

  .settings-save,
  .settings-reset {
    border: 1px solid var(--lc-border);
    border-radius: var(--lc-radius-sm);
    padding: 8px 12px;
    font-size: var(--lc-font-size-sm);
    font-weight: 600;
    font-family: var(--lc-font);
    cursor: pointer;
    transition: all 0.15s ease;
  }

  .settings-save {
    background: var(--action-primary);
    color: white;
    border-color: transparent;
  }

  .settings-save:hover:not(:disabled) {
    background: var(--lc-primary-hover);
  }

  .settings-reset {
    background: var(--lc-bg-tertiary);
    color: var(--lc-text-secondary);
  }

  .settings-reset:hover:not(:disabled) {
    background: var(--lc-bg-secondary);
    color: var(--lc-text);
  }

  .settings-save:disabled,
  .settings-reset:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  /* Personalization toast: a white card resting on the text box. Tokens from @sefaria/design-system;
     the shadow and corner radius have no semantic token yet. */
  /* A zero-height anchor between the message list and the text box: the toast hangs above it, over the list. */
  .p13n-toast-anchor {
    position: relative;
    z-index: 1;
    height: 0;
  }

  /* Room under the last message, so it can scroll clear of the toast (toast height plus its gap). */
  .lc-chatbot-messages.has-p13n-toast {
    padding-bottom: calc(var(--global-dimension-300, 24px) + var(--p13n-toast-h, 50px));
  }

  .mode-fullscreen .lc-chatbot-messages.has-p13n-toast {
    padding-bottom: calc(var(--global-dimension-300, 24px) + var(--p13n-toast-h, 62px));
  }

  .p13n-toast {
    /* One line: text, action, Dismiss. In a too-narrow panel the text wraps, the buttons stay put. */
    position: absolute;
    bottom: var(--spacing-small);
    /* The scrollbar's side of the list (the end side, in both directions) gives up its width */
    inset-inline: 0 var(--p13n-scrollbar, 0px);
    display: flex;
    align-items: center;
    column-gap: var(--spacing-xsmall);
    /* Desktop: 12px from the conversation's edges (the scrollbar's width is left free above) and 12px inside on both
       sides, so the toast reads roomy rather than the gaps around it (Penina, 2026-11-29). Inside, the space after
       the ✕ icon is the button's own 8px (32px - 16px icon) / 2 plus 4px of padding, matching the 12px before the
       text. Manage has no side padding, so "Answers are personalized." stays on one line in the 300px panel even
       beside a 15px scrollbar. Phones: below. */
    margin: 0 var(--spacing-medium);
    padding-block: var(--spacing-xsmall);
    padding-inline: var(--spacing-medium) var(--spacing-xsmall);
    background: var(--surface-page);
    border: var(--border-width-thin, 1px) solid var(--border-default);
    border-radius: var(--global-dimension-150);
    box-shadow: 0 2px 8px rgb(0 0 0 / 0.08);
    color: var(--text-primary);
    font-size: var(--lc-font-size-sm);
    line-height: 1.4;
  }

  .p13n-toast-text {
    /* Takes the spare width, so Manage and Dismiss sit at the end of the line */
    flex: 1 1 auto;
    min-width: 0;
    margin: 0;
  }

  /* Manage: Developer Settings' inline link (devE-inlineLink): underlined, no fill */
  .p13n-toast-action {
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    min-height: 32px;
    padding: 0;
    color: var(--text-link);
    font-weight: 600;
    text-decoration: underline;
    text-underline-offset: 2px;
    white-space: nowrap;
  }

  .p13n-toast-action:hover {
    /* As Developer Settings' inline link: navy-1000 */
    color: var(--action-primary-pressed);
  }

  /* Dismiss: Developer Settings' icon button, color only and never a background */
  .p13n-toast-close {
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    padding: 0;
    border: none;
    border-radius: var(--global-dimension-50);
    background: transparent;
    color: var(--icon-muted);
    cursor: pointer;
  }

  .p13n-toast-close:hover {
    color: var(--action-primary);
  }

  .p13n-toast-action:focus-visible,
  .p13n-toast-close:focus-visible {
    /* --border-focus (gray-300) is under 3:1 on white, so the primary action color, as the stop button */
    outline: 2px solid var(--action-primary);
    outline-offset: 1px;
  }

  /* Phones: 44px touch targets */
  .mode-fullscreen .p13n-toast-action {
    min-height: 44px;
  }

  .mode-fullscreen .p13n-toast-close {
    width: 44px;
    height: 44px;
  }

  /* Phones: 16px from the screen's edges. The ✕ button is 44px, so its icon sits 14px in with no padding after it;
     the text starts 14px in to match. */
  .mode-fullscreen .p13n-toast {
    margin: 0 var(--spacing-large);
    padding-inline: calc((44px - 16px) / 2) 0;
  }

  /* The two answers stack (Personalized, then Plain) and sit side by side only when the panel,
     not the viewport, has room for two readable columns. */
  .lab-compare-wrap {
    container-type: inline-size;
  }

  .lab-compare {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
  }

  @container (min-width: 640px) {
    .lab-compare {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }

  .lab-compare-col {
    min-width: 0;
  }

  .lab-compare-label {
    font-size: var(--lc-font-size-sm);
    font-weight: 600;
    color: var(--lc-text-secondary);
    padding: 0 0 4px;
  }

  /* Clearing animation for message list */
  .lc-chatbot-messages.clearing {
    opacity: 0.5;
    transition: opacity 0.15s ease;
  }

  /* Feedback Modal */
  .feedback-modal-overlay {
    position: absolute;
    inset: 8px;
    background: rgba(0, 0, 0, 0.4);
    display: flex;
    align-items: center;
    justify-content: center;
    z-index: 10001;
    animation: fadeIn 0.15s ease;
    border-radius: calc(var(--lc-radius) - 4px);
  }

  /* Delete confirmation dims the whole widget (see .lc-chatbot-dimmable) rather
     than painting a dark scrim, so this overlay is just a full-bleed click-catcher. */
  .delete-modal-overlay {
    inset: 0;
    background: transparent;
    border-radius: var(--lc-radius);
  }

  @keyframes fadeIn {
    from { opacity: 0; }
    to { opacity: 1; }
  }

  .feedback-modal {
    background: var(--lc-bg);
    border-radius: var(--lc-radius);
    padding: 24px;
    width: 320px;
    max-width: calc(100% - 32px);
    box-shadow: var(--lc-shadow);
    animation: slideUp 0.2s ease;
  }

  .delete-modal {
    width: 260px;
    padding: 16px;
    border-radius: 8px;
  }

  .delete-modal .feedback-modal-title {
    color: #121212;
    font-size: 14px;
    font-weight: 600;
    line-height: 18px;
    margin-bottom: 4px;
  }

  .delete-modal-subtext {
    color: var(--lc-text-secondary);
    font-size: 12px;
    line-height: 16px;
    margin: 0 0 16px;
  }

  .delete-modal .feedback-modal-actions {
    flex-direction: row-reverse;
    justify-content: center;
    gap: 20px;
    margin-top: 0;
  }

  .delete-modal .feedback-modal-btn.skip {
    border: 1px solid var(--core-neutral-gray-300, #ccc);
    color: var(--lc-text-secondary);
    background: var(--core-base-white, #fff);
  }

  .delete-modal .feedback-modal-btn.skip:hover {
    background: var(--surface-hover, #eee);
  }

  .delete-modal .feedback-modal-btn {
    flex: 0 0 auto;
    min-width: 65px;
    height: 34px;
    padding: 0 12px;
    font-size: 12px;
    border-radius: 4px;
  }

  @keyframes slideUp {
    from {
      opacity: 0;
      transform: translateY(10px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  .floating-button-modal .feedback-modal-title {
    font-size: var(--lc-font-size-lg);
    margin-bottom: var(--global-dimension-200);
  }

  .floating-button-toggle {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--global-dimension-200);
    min-height: 44px;
    margin-bottom: var(--global-dimension-200);
    font-size: var(--lc-font-size);
    color: var(--lc-text);
    cursor: pointer;
  }

  /* A switch: a 44×24 track with a 20px knob */
  .floating-button-toggle input {
    appearance: none;
    flex: 0 0 auto;
    position: relative;
    width: 44px;
    height: 24px;
    margin: 0;
    border-radius: 12px;
    background: var(--core-neutral-gray-300, #ccc);
    cursor: pointer;
    transition: background 0.15s ease;
  }

  .floating-button-toggle input::after {
    content: '';
    position: absolute;
    top: 2px;
    inset-inline-start: 2px;
    width: 20px;
    height: 20px;
    border-radius: 50%;
    background: var(--core-base-white, #fff);
    transition: transform 0.15s ease;
  }

  .floating-button-toggle input:checked {
    background: var(--action-primary);
  }

  .floating-button-toggle input:checked::after {
    transform: translateX(20px);
  }

  .interface-hebrew .floating-button-toggle input:checked::after {
    transform: translateX(-20px);
  }

  .floating-button-toggle input:focus-visible {
    outline: 2px solid var(--action-primary);
    outline-offset: 2px;
  }

  .floating-button-modal-text {
    font-size: var(--lc-font-size);
    line-height: 1.45;
    color: var(--lc-text-secondary);
    margin: 0 0 var(--global-dimension-150);
  }

  .floating-button-modal-text a {
    color: var(--text-link);
    text-decoration: underline;
  }

  .floating-button-modal .feedback-modal-actions {
    margin-top: var(--global-dimension-300);
  }

  .feedback-modal-title {
    font-size: var(--lc-font-size);
    font-weight: 600;
    color: var(--lc-sefaria-blue);
    margin: 0 0 8px 0;
  }

  .feedback-modal-subtitle {
    font-size: var(--lc-font-size);
    font-weight: 400;
    color: var(--lc-sefaria-blue);
    margin: 0 0 16px 0;
  }

  .interface-hebrew .feedback-modal-subtitle {
    font-size: var(--lc-font-size-sm);
    font-weight: 400px;
  }

  .feedback-modal-field {
    display: flex;
    flex-direction: column;
    height: 67px;
    justify-content: space-between;
    margin-bottom: 12px;
  }

  .feedback-modal-select-label {
    font-size: var(--lc-font-size);
    font-weight: 400;
  }

  .feedback-modal-select,
  .feedback-modal-input {
    width: 100%;
    padding: 10px 12px;
    border: 1px solid var(--lc-border);
    border-radius: var(--lc-radius-sm);
    font-family: var(--lc-font);
    font-size: var(--lc-font-size);
    background: var(--lc-bg-secondary);
    outline: none;
    transition: border-color 0.15s ease;
    box-sizing: border-box;
  }

  .feedback-modal-input {
    min-height: 80px;
  }

  .feedback-modal-select {
    cursor: pointer;
    appearance: none;
    background-image: url("data:image/svg+xml,...");
    background-repeat: no-repeat;
    background-position: right 12px center;
  }

  .feedback-modal-select:focus {
    border-color: var(--border-strong);
  }

  .feedback-modal-select.is-placeholder {
    color: var(--lc-disabled-text);
  }

  .feedback-modal-input:focus {
    border-color: var(--border-strong);
  }

  .feedback-modal-input::placeholder {
    color: var(--lc-disabled-text);
  }

  .feedback-modal-actions {
    display: flex;
    flex-direction: column;
    gap: 10px;
    margin-top: 16px;
  }

  .feedback-modal-btn {
    flex: 1;
    padding: 10px 16px;
    border-radius: var(--lc-radius-sm);
    font-family: var(--lc-font);
    font-size: var(--lc-font-size);
    font-weight: 600;
    cursor: pointer;
    transition: all 0.15s ease;
  }

  .feedback-modal-btn.submit {
    background: var(--lc-sefaria-blue);
    color: var(--lc-submit-white);
  }

  .feedback-modal-btn.submit:hover:not(:disabled) {
    background: var(--lc-primary-hover);
  }

  .feedback-modal-btn.submit.danger {
    background: var(--lc-danger);
    border: none;
  }

  .feedback-modal-btn.submit.danger:hover:not(:disabled) {
    background: var(--lc-danger-hover);
  }

  .feedback-modal-btn.submit:disabled {
    background: var(--lc-disabled-button);
    color: var(--lc-disabled-text);
    cursor: not-allowed;
  }

  .feedback-modal-btn.skip {
    background: transparent;
    color: var(--lc-sefaria-blue);
    border: none;
  }

  .feedback-thanks {
    font-size: var(--lc-font-size-sm);
    color: var(--lc-sefaria-blue);
  }

  .message.assistant .message-content,
  .message.assistant .message-content :global(a) {
    color: var(--lc-sefaria-blue);
    font-size: var(--lc-font-size);
  }

  /* css for classes that come directly from server (via @html) —
     must use :global() so Svelte doesn't strip them */
  .message-content :global(.response-title) {
    font-size: var(--lc-font-size-lg);
    font-weight: 600;
    color: var(--module-primary);
    font-style: normal;
    line-height: normal;
  }
  .interface-hebrew .message-content :global(.response-title) {
    font-weight: 700;
  }

  .message-content :global(.response-generic) {
    color: var(--module-primary);
    font-size: var(--lc-font-size);
    font-style: normal;
    font-weight: 400;
    line-height: normal;
  }

  .message-content :global(.response-section) {
    color: var(--module-primary);
    font-size: var(--lc-font-size);
    font-style: normal;
    font-weight: 700;
    line-height: normal;
  }

  /* On phones, headings sit close to the text they introduce. Without margins set, browser
     defaults (h3 1em, h4 1.33em, top and bottom) leave a ~20px gap under each. */
  .mode-fullscreen .message-content :global(.response-title) {
    margin-block: var(--global-dimension-200) 6px;
  }

  .mode-fullscreen .message-content :global(.response-section) {
    margin-block: 14px var(--spacing-xsmall);
  }

  .mode-fullscreen .message-content :global(.response-title + .response-section) {
    margin-top: var(--global-dimension-100);
  }

  /* The text under a heading drops its own top margin, which would otherwise win
     over the heading's smaller bottom margin when the two collapse */
  .mode-fullscreen .message-content :global(:is(.response-title, .response-section) + :is(p, ul, ol)) {
    margin-top: 0;
  }

  .message-content :global(.response-list) {
    color: var(--module-primary);
    font-size: var(--lc-font-size);
    font-style: normal;
    font-weight: 400;
    line-height: normal;
  }

  .message-content :global(.response-link) {
    width: 239px;
    text-decoration-line: underline;
    text-decoration-style: solid;
    text-decoration-skip-ink: none;
    text-decoration-thickness: auto;
    text-underline-offset: auto;
    text-underline-position: from-font;
    color: var(--text-link);
    font-size: var(--lc-font-size);
    font-style: normal;
    font-weight: 700;
    line-height: normal;
  }

  .message-content :global(.response-signoff) {
    font-style: italic;
    line-height: 21px;
  }

  .interface-hebrew .message-content :global(.response-signoff) {
    font-style: normal;
  }

  .message-content :global(.response-quote) {
    /*  place holder */
  }

  :global(.progress-trail-toggle) {
    display: flex;
    align-items: center;
    gap: 4px;
    background: none;
    border: none;
    cursor: pointer;
    color: #888;
    font-size: 11px;
    padding: 4px 12px;
    font-family: inherit;
  }
  :global(.progress-trail-toggle:hover) {
    color: #555;
  }
  :global(.progress-trail-list) {
    list-style: none;
    margin: 0;
    padding: 4px 12px;
    display: flex;
    flex-direction: column;
    gap: 3px;
  }
  :global(.progress-trail-entry) {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    line-height: 1.4;
    color: #777;
  }
  :global(.progress-trail-entry--error) {
    color: #c62828;
  }
  :global(.progress-trail-entry--complete) {
    color: #666;
  }
  :global(.progress-trail-icon) {
    flex-shrink: 0;
    width: 14px;
    height: 14px;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  :global(.progress-trail-spinner) {
    width: 10px;
    height: 10px;
    border: 1.5px solid #ccc;
    border-top-color: #888;
    border-radius: 50%;
    animation: trail-spin 0.8s linear infinite;
  }
  @keyframes trail-spin {
    to { transform: rotate(360deg); }
  }
  :global(.progress-trail-text) {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  :global(.trail-ref-link) {
    color: var(--text-link);
    font-weight: 600;
    text-decoration: underline;
    text-decoration-color: color-mix(in srgb, currentColor 30%, transparent);
    text-underline-offset: 2px;
  }
  :global(.trail-ref-link:hover) {
    color: var(--lc-primary-hover);
    text-decoration-color: color-mix(in srgb, currentColor 60%, transparent);
  }
  :global(.trail-ref-icon) {
    display: inline-block;
    vertical-align: middle;
    margin-inline-end: 2px;
    color: var(--text-link);
    opacity: 0.6;
  }


  .stop-btn {
    display: flex; align-items: center; justify-content: center;
    width: var(--lc-send-size); height: var(--lc-send-size); padding: 0;
    background: var(--lc-bg); color: var(--lc-icon-primary);
    border: 1px solid var(--lc-border-strong); border-radius: var(--lc-radius-sm);
    cursor: pointer; flex-shrink: 0;
  }
  @media (hover: hover) {
    .stop-btn:hover:not(:disabled) { background: var(--lc-bg-hover); }
  }
  .stop-btn:active:not(:disabled) { background: var(--lc-bg-hover); transform: scale(0.95); }
  .stop-btn:focus-visible { outline: 2px solid var(--lc-primary); outline-offset: 2px; }
  .stop-btn:disabled { cursor: default; }
  .stop-btn.primary { background: var(--action-primary); border-color: var(--action-primary); }
  .stop-btn.primary img { filter: brightness(0) invert(1); }
  .stop-btn.primary:disabled { opacity: 0.6; }
  @media (hover: hover) { .stop-btn.primary:hover:not(:disabled) { background: var(--action-primary-hover); } }
  .message.assistant.stopped-message { align-self: stretch; }
  .stop-notice { color: var(--lc-text-secondary); font-family: var(--lc-font); font-size: var(--lc-font-size-sm); line-height: 20px; margin: var(--global-dimension-200) 0 0; }
  .stop-error { color: var(--lc-text-secondary); margin: 4px var(--global-dimension-200); font-size: var(--lc-font-size-sm); }

  /* A stop notice right after a partial answer already gets the message list's
     own gap from it -- its own top margin would stack a second gap on top. */
  .lc-response-package + .stopped-message .stop-notice {
    margin-top: 0;
  }
  /* Descendant (not child) combinator: zeroes the trailing margin all the way
     down the "last child of last child..." chain -- e.g. a <ul>'s own margin
     and its last <li>'s -- not just the top-level block. */
  .lc-response-package:has(+ .stopped-message) .message-content :global(*:last-child) {
    margin-bottom: 0;
  }

</style>
