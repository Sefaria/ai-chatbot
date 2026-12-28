/**
 * The widget's research state, apart from chat's sending state: whether the feature is offered,
 * the mode switch, each run shown in a conversation, and the poller of the unfinished ones.
 * A conversation holds `research` items (lib/research.js); the run behind each is kept here.
 */
import { tick, untrack } from 'svelte';
import { get } from 'svelte/store';
import { _ } from '../i18n/index.js';
import { generateMessageId } from './session.js';
import {
  announcementFor, isEnded, isSefariaUrl, lastSeq, mergeRun, modelChoice, pollRun, researchApi, researchItem, viewOf,
  withResearchRuns
} from './research.js';
import { hasMap } from './researchMap.js';
import { driveWalletRun, findWallet, forgetRun, rememberedRuns, rememberRun } from './researchWallet.js';

const SOURCES_ANNOUNCE_MS = 30_000;
// While another click is making a source sheet: how often to ask, and for how long
const SHEET_RETRY_MS = 3000;
const SHEET_WAIT_MS = 60_000;

/**
 * `host` is what the widget lends: api() → [apiBaseUrl, userId]; sessionId(); messages();
 * update(sessionId, change); draft() / setDraft(sessionId, text); started(sessionId, text);
 * keepFocus(apply); showReport(); setStopError(sessionId, failed); sefariaBase().
 */
export function createResearch(host) {
  let capability = $state(null);
  let modeSession = $state(null);
  let runs = $state({});
  let pending = $state({});
  let announcement = $state('');
  // The source sheet of each report, shared by its card and the report: busy, failed or its url
  let sheets = $state({});
  // Conversations the server says have had their one research
  let refused = $state({});
  // The run whose report is open over the chat, and where each report was left
  let reading = $state(null);
  const places = new Map();
  // The run whose research map is open, and what opened it
  let mapping = $state(null);
  // Where to search and the lead model: each as last asked, and as the server last had it
  let asked = {};
  let saved = {};
  let saving = null;
  let requested = '';
  let followed = null;
  let user;
  // Counts changes of user: an answer to the previous user's request is dropped
  let epoch = 0;
  const pollers = new Map();
  // The person's own AI account: whether its wallet is here, and the account it names
  let own = $state({ found: null, account: null });
  let ownWallet = null;
  let unlisten = null;
  // For each wallet run this page answers: what it does, and its driver. Apart from the
  // pollers, which stop when another chat is opened; these go on
  let relay = $state({});
  const drivers = new Map();
  const looked = new Set();

  const api = () => researchApi(...host.api());
  const announce = (name, values) => {
    announcement = get(_)(`assistant.research.announce.${name}`, { values });
  };

  const currentItem = () => host.messages().findLast((m) => m.role === 'research');
  const currentRun = () => runs[currentItem()?.runId]?.run;

  /** What the text box is for in the open conversation: open, answer, plan or busy. */
  function composer() {
    const item = currentItem();
    if (!capability || !item) return 'open';
    if (pending[item.messageId]) return 'busy';
    const entry = runs[item.runId];
    return entry?.run && !entry.gone ? viewOf(entry.run).composer : 'open';
  }

  /** One deep research to a chat: the open one already has its full report. */
  const researched = () => !!refused[host.sessionId()]
    || host.messages().some((m) => m.role === 'research' && runs[m.runId]?.run?.status === 'done');

  const modeOn = () => composer() === 'answer' || (modeSession === host.sessionId() && !researched());

  function setMode(on) {
    modeSession = on ? host.sessionId() : null;
  }

  /** Another user, or none, without a page load: nothing of the previous one's stays. */
  function setUser(next) {
    if (next === user) return;
    const first = user === undefined;
    user = next;
    if (first) return;
    epoch += 1;
    stopPolling();
    stopDriving();
    relay = {};
    capability = null;
    modeSession = null;
    runs = {};
    pending = {};
    announcement = '';
    reading = null;
    mapping = null;
    places.clear();
    requested = '';
    followed = null;
    looked.clear();
    sheets = {};
    refused = {};
    // The next user never waits behind a save of this one
    asked = {};
    saved = {};
    saving = null;
  }

  /** Once per user. A failure, or anything but `enabled`, means no chip. */
  async function loadCapability() {
    const user = host.api()[1];
    if (requested === user) return;
    requested = user;
    const mine = epoch;
    try {
      const result = await api().capability();
      if (mine === epoch && result.enabled === true) {
        capability = result;
        saved = { sources: result.sources, model: result.model };
        asked = { ...saved };
        // Staff only. A run this tab answered before a reload goes on, whatever chat is open
        if (result.wallet) rememberedRuns().forEach(drive);
      }
    } catch {
      // Not offered
    }
  }

  /** Put the run, as the server now has it, on screen; say what changed. */
  function apply(runId, next, { restored = false } = {}) {
    const entry = runs[runId];
    const previous = entry?.run ?? null;
    const run = mergeRun(previous, next);
    const shown = run.sessionId === host.sessionId();
    const seen = {
      run,
      restored: entry?.restored ?? restored,
      receivedAt: Date.now(),
      offline: false,
      queuedSince: run.status === 'queued' ? entry?.queuedSince ?? Date.now() : null,
      countedAt: entry?.countedAt ?? Date.now(),
      counted: entry?.counted ?? 0,
      // What a request in flight or refused left on the block, until the status moves on
      stopping: entry?.stopping,
      error: previous?.status === run.status ? entry?.error : null
    };

    const line = announcementFor(previous?.status ?? null, run.status, restored);
    if (shown && line) announce(line);
    else if (shown && run.status === 'running' && run.sourcesRead !== seen.counted
      && Date.now() - seen.countedAt >= SOURCES_ANNOUNCE_MS) {
      announce('sources', { count: run.sourcesRead });
      seen.counted = run.sourcesRead;
      seen.countedAt = Date.now();
    }

    const changed = previous?.status !== run.status;
    if (shown && changed) host.keepFocus(() => { runs[runId] = seen; });
    else runs[runId] = seen;

    if (run.provider === 'wallet') {
      if (run.status === 'queued' || run.status === 'running') drive(runId);
      else undrive(runId);
    }

    const arrived = changed && previous && viewOf(run).kind === 'report';
    if (arrived && !seen.restored) host.showReport(run.sessionId);
    return run;
  }

  function drive(runId) {
    if (drivers.has(runId)) return;
    rememberRun(runId);
    drivers.set(runId, driveWalletRun({
      api: api(),
      runId,
      onState: (state) => {
        if (relay[runId] === state) return;
        relay[runId] = state;
        if (state === 'locked' && runs[runId]?.run.sessionId === host.sessionId()) announce('locked');
      },
      onEnd: () => undrive(runId)
    }));
  }

  function undrive(runId) {
    drivers.get(runId)?.stop();
    drivers.delete(runId);
    forgetRun(runId);
    delete relay[runId];
  }

  /** Without forgetting them: after a reload they go on. */
  function stopDriving() {
    drivers.forEach((driver) => driver.stop());
    drivers.clear();
    unlisten?.();
    unlisten = ownWallet = null;
    own = { found: null, account: null };
  }

  /** Ask the wallet which account it would use. It opens nothing and sends nothing of ours. */
  async function lookForWallet() {
    const mine = epoch;
    const wallet = await findWallet();
    if (mine !== epoch) return;
    own.found = !!wallet;
    if (!wallet) return;
    if (ownWallet !== wallet) {
      unlisten?.();
      ownWallet = wallet;
      unlisten = wallet.onLink?.((link) => { own.account = link.connected ? link.providerName : null; });
    }
    const link = await wallet.request('status').catch(() => null);
    if (mine === epoch) own.account = link?.connected ? link.providerName : null;
  }

  /** From a click only: the account the wallet now uses here, or null when it gave none. */
  async function connectWallet() {
    try {
      // First thing in the click, as the wallet opens its window only then
      const link = await ownWallet.request('connect');
      own.account = link?.connected ? link.providerName : null;
      return own.account;
    } catch {
      return null;
    }
  }

  /** Poll the unfinished runs of the open conversation, and only those. */
  function follow() {
    const sessionId = host.sessionId();
    const messages = host.messages();
    if (!capability || !sessionId) return;
    untrack(() => {
      if (sessionId !== followed) {
        stopPolling();
        followed = sessionId;
        announcement = '';
        reading = null;
        mapping = null;
      }
      const shown = withResearchRuns(messages);
      if (shown !== messages) {
        host.update(sessionId, () => shown);
        return;
      }
      for (const item of messages) {
        if (item.role === 'research' && item.runId) poll(item.runId);
      }
      lookForActiveRun(sessionId, messages);
    });
  }

  function poll(runId) {
    const known = runs[runId];
    if (pollers.has(runId) || known?.gone || (known?.run && isEnded(known.run.status))) return;
    const restored = !known;
    let first = true;
    pollers.set(runId, pollRun({
      load: (signal) => api().status(runId, lastSeq(runs[runId]?.run), signal),
      onRun: (run) => {
        const shown = apply(runId, run, { restored: restored && first });
        first = false;
        return shown;
      },
      onError: (error, gone) => {
        runs[runId] = { ...runs[runId], gone, offline: !gone };
      },
      onEnd: () => pollers.delete(runId)
    }));
  }

  /** A run under way that this browser doesn't know of (another device, cleared storage). */
  async function lookForActiveRun(sessionId, messages) {
    if (looked.has(sessionId) || !messages.some((m) => m.role === 'user')
      || messages.some((m) => m.role === 'research')) return;
    looked.add(sessionId);
    const mine = epoch;
    try {
      const { run } = await api().active(sessionId);
      if (run && mine === epoch) {
        apply(run.id, run, { restored: true });
        host.update(sessionId, (list) => [...list, researchItem(run.messageId, sessionId, run.id)]);
      }
    } catch {
      // Nothing to show; ordinary chat carries on
    }
  }

  function stopPolling() {
    pollers.forEach((stop) => stop());
    pollers.clear();
  }

  /** Questions that were refused leave the conversation when the person moves on. */
  function dropRefused(list) {
    const refused = new Set(list.filter((m) => m.error).flatMap((m) => [m.messageId, m.questionId]));
    return refused.size ? list.filter((m) => !refused.has(m.messageId)) : list;
  }

  async function create(text, locale) {
    const sessionId = host.sessionId();
    const messageId = generateMessageId();
    const item = { ...researchItem(messageId, sessionId), questionId: messageId };
    const timestamp = new Date().toISOString();
    setMode(false);
    looked.add(sessionId);
    host.keepFocus(() => {
      pending[item.messageId] = true;
      host.setDraft(sessionId, '');
      host.update(sessionId, (list) => [
        ...dropRefused(list),
        { messageId, sessionId, role: 'user', content: text, timestamp, status: 'sent' },
        item
      ]);
    });
    host.started(sessionId, text);
    const mine = epoch;
    const setItem = (fields) => host.update(sessionId, (list) =>
      list.map((m) => (m.messageId === item.messageId ? { ...m, ...fields } : m)));
    try {
      const run = await api().create({ sessionId, messageId, text, locale });
      if (mine !== epoch) return;
      apply(run.id, run);
      setItem({ runId: run.id });
    } catch (error) {
      if (mine !== epoch) return;
      if (error.code === 'wrong_state') {
        host.update(sessionId, (list) => list.filter((m) => ![messageId, item.messageId].includes(m.messageId)));
        looked.delete(sessionId);
      } else {
        if (error.code === 'already_researched') refused[sessionId] = true;
        setItem({ error: error.code || 'research_unavailable' });
      }
      host.setDraft(sessionId, text);
    } finally {
      host.keepFocus(() => { delete pending[item.messageId]; });
    }
  }

  /** A request about a run. Returns the error code, or null. */
  async function act(runId, request) {
    const mine = epoch;
    try {
      const run = await request();
      if (mine !== epoch) return null;
      apply(runId, run);
      // The poller may be in a long wait: ask again now
      pollers.get(runId)?.();
      pollers.delete(runId);
      poll(runId);
      return null;
    } catch (error) {
      if (mine !== epoch) return null;
      // Changed meanwhile (another tab, expiry): ask what it is now
      if (error.code === 'wrong_state') {
        api().status(runId, lastSeq(runs[runId]?.run))
          .then((run) => { if (mine === epoch) apply(runId, run); }, () => {});
      }
      return error.code || 'network';
    }
  }

  /** The run's source sheet, made if need be. Its address, or null when it was not made. */
  async function makeSheet(runId) {
    if (sheets[runId]?.busy) return null;
    const mine = epoch;
    sheets[runId] = { busy: true };
    const until = Date.now() + SHEET_WAIT_MS;
    let made = null;
    while (!made) {
      try {
        made = await api().sheet(runId);
      } catch (error) {
        if (error.code !== 'sheet_pending' || Date.now() >= until) break;
        await new Promise((resolve) => setTimeout(resolve, SHEET_RETRY_MS));
      }
      // Never asked for as another user
      if (mine !== epoch) return null;
    }
    // Followed only to Sefaria
    const url = made && isSefariaUrl(made.url, host.sefariaBase()) ? made.url : null;
    sheets[runId] = url ? { url, skipped: made.skipped } : { failed: true };
    return url;
  }

  /**
   * Show `value` as this person's `field` and save it with `body`. False when it could not be
   * saved: what the server still has is then shown again, or `before`.
   */
  async function keep(field, value, body, before) {
    const mine = epoch;
    const show = (next) => {
      asked[field] = next;
      capability[field] = next && typeof next === 'object' ? { ...next } : next;
    };
    show(value);
    const chosen = asked[field];
    // One after another, so that the last choice is also the last one saved
    // Still unsent when the user changes: never sent, as api() would send it as the new one
    const request = Promise.resolve(saving).then(() => (mine !== epoch ? {} : api().preferences(body)));
    saving = request.then(() => {}, () => {});
    let kept;
    try {
      kept = (await request)[field];
    } catch {
      // Kept as it was: what is on the server now is what to show
    }
    if (mine !== epoch) return true;
    if (kept !== undefined) saved[field] = kept;
    if (asked[field] === chosen) show(saved[field] ?? before);
    return kept !== undefined;
  }

  const answer = async (runId, body) => {
    const sessionId = host.sessionId();
    if (body.text) host.setDraft(sessionId, '');
    const error = await act(runId, () => api().answer(runId, body));
    if (error && body.text) host.setDraft(sessionId, body.text);
    if (runs[runId]) runs[runId].error = error === 'wrong_state' ? null : error;
  };

  return {
    get enabled() { return !!capability; },
    get available() { return !!capability?.available; },
    get total() { return capability?.runs_total; },
    get researched() { return researched(); },
    get announcement() { return announcement; },
    get sefariaBase() { return host.sefariaBase(); },
    run: (runId) => runs[runId],
    composer,
    isPending: (messageId) => !!pending[messageId],
    modeOn,
    setMode,
    setUser,
    loadCapability,
    follow,
    /** The saved report as an ordinary answer, when its run can't be shown. */
    asShown: (item) => (item.saved && (!capability || runs[item.runId]?.gone) ? item.saved : item),
    destroy() {
      stopPolling();
      stopDriving();
    },

    /** Start on one's own account: offered by the server, to staff only. Else null. */
    get wallet() { return capability?.wallet?.available ? own : null; },
    lookForWallet,
    connectWallet,
    /** What this page does for a wallet run, or null. */
    walletState: (runId) => relay[runId] ?? null,
    unlockWallet: (runId) => drivers.get(runId)?.unlock(),

    /** Send was pressed. True when research took the text (or the box is closed to it). */
    send(text, locale) {
      const state = composer();
      if (state === 'plan' || state === 'busy') return true;
      if (state === 'answer') {
        if (text) answer(currentItem().runId, { text });
        return true;
      }
      if (modeSession !== host.sessionId() || !capability?.available || researched()) {
        if (text && host.messages().some((m) => m.error)) host.update(host.sessionId(), dropRefused);
        return false;
      }
      if (text) create(text, locale);
      return true;
    },

    /** The entry whose report is open, or null. */
    get reading() {
      const entry = runs[reading];
      return entry?.run?.report && !entry.gone ? entry : null;
    },
    read: (runId) => { reading = runId; },
    closeReport() { reading = null; },
    place: (runId) => places.get(runId),

    /** The open map: { entry, opener }, or null. */
    get mapped() {
      const entry = runs[mapping?.runId];
      return entry && !entry.gone && hasMap(entry.run) ? { entry, opener: mapping.opener } : null;
    },
    showMap: (runId, opener) => { mapping = { runId, opener }; },
    closeMap() { mapping = null; },
    setPlace: (runId, place) => places.set(runId, place),

    makeSheet,
    sheet(runId) {
      const made = runs[runId]?.run?.report?.sheet;
      return sheets[runId] ?? (made && isSefariaUrl(made.url, host.sefariaBase()) ? made : {});
    },
    /** A report is the last thing in the conversation: what is typed now is about it. */
    get afterReport() {
      const item = host.messages().at(-1);
      const run = item?.role === 'research' && runs[item.runId]?.run;
      return !!run && viewOf(run).kind === 'report';
    },

    skip: (runId) => answer(runId, { skip: true }),
    // After a choice of sources still on its way: the run takes them when it starts
    start: async (runId, changes) => {
      const mine = epoch;
      await saving;
      // Not sent as another user
      if (mine !== epoch) return null;
      return act(runId, () => api().start(runId, changes));
    },
    /** Where research searches: { name: on }, or null when the server gives no choice. */
    get sources() { return capability?.sources ?? null; },
    /** Switch one on or off, for this person from now on. False when it could not be saved. */
    setSource(name, on) {
      const next = { ...(asked.sources ?? capability.sources), [name]: on };
      return keep('sources', next, { sources: Object.keys(next).filter((key) => next[key]) }, { ...next, [name]: !on });
    },
    /** The choice of the lead model (lib/research.js modelChoice), or null. */
    get models() { return modelChoice(capability ?? {}); },
    setModel: (id) => keep('model', id, { model: id }, capability.model),

    /** Stop, or Cancel before it started: the question then goes back to the text box. */
    async stop(runId = currentItem()?.runId) {
      const sessionId = host.sessionId();
      if (!runId || runs[runId].stopping) return;
      // The Stop button is disabled meanwhile
      host.keepFocus(() => { runs[runId].stopping = true; });
      host.setStopError(sessionId, false);
      const error = await act(runId, () => api().stop(runId));
      if (!runs[runId]) return;
      runs[runId].stopping = false;
      if (error) host.setStopError(sessionId, true);
      else if (runs[runId].run.status === 'cancelled') host.setDraft(sessionId, runs[runId].run.question);
      await tick();
    },

    get stopping() {
      const entry = runs[currentItem()?.runId];
      return !!entry?.stopping || currentRun()?.status === 'stopping';
    },
    /** Not before the run has an id to stop. */
    get canStop() {
      return composer() === 'busy' && !!currentItem().runId;
    },

    again(run) {
      setMode(true);
      host.setDraft(run.sessionId, run.question);
    },

    /** Take a refused question out of the conversation and return it, to be asked as ordinary chat or `again`. */
    withdraw(item, again = false) {
      const question = host.messages().find((m) => m.messageId === item.questionId)?.content;
      setMode(again);
      host.update(host.sessionId(), dropRefused);
      return question;
    },

    /** The status a history row should word: what was seen here, else what the server says. */
    statusOf(conversation) {
      const seen = Object.values(runs).findLast((entry) => entry.run?.sessionId === conversation.sessionId);
      return seen?.run.status ?? conversation.researchStatus;
    }
  };
}
