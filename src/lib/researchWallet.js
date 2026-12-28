/**
 * A research on the person's own AI account, through the AI Wallet extension (`window.aiwallet`).
 * The research stays on the server: the page only answers its model turns. The addresses are
 * described in server/research/tests/wallet_fixtures.py.
 */

// How long the wallet has to announce itself before it counts as not installed
const ANNOUNCE_WAIT_MS = 300;
// How long to wait for a page that is going away to let go of its id
const HOLD_WAIT_MS = 500;
// How often the server hears that the page is there while the model answers
const ALIVE_MS = 10_000;
// Between two looks for a turn: the first, and the most
const LOOK_MS = 500;
const LOOK_MAX_MS = 2000;
const LOOK_QUEUED_MS = 5000;
const ELSEWHERE_MS = 10_000;
const BUSY_TRIES = 3;
const BUSY_MS = 2000;
// The wallet waits for a click of the person
const NEEDS_CLICK = ['wallet_locked', 'approval_needed', 'site_not_connected', 'site_declined', 'wallet_window_closed'];
const UNFINISHED = ['planning', 'needs_answer', 'plan_ready', 'queued', 'running', 'stopping'];
const CLIENT_KEY = 'lc_research:wallet_client';
const RUNS_KEY = 'lc_research:wallet_runs';

export function findWallet() {
  if (window.aiwallet?.isAIWallet) return Promise.resolve(window.aiwallet);
  return new Promise((resolve) => {
    const done = (wallet) => {
      window.removeEventListener('aiwallet:announce', onAnnounce);
      clearTimeout(timer);
      resolve(wallet);
    };
    const onAnnounce = (event) => done(event.detail?.isAIWallet ? event.detail : null);
    const timer = setTimeout(() => done(null), ANNOUNCE_WAIT_MS);
    window.addEventListener('aiwallet:announce', onAnnounce);
    window.dispatchEvent(new Event('aiwallet:request'));
  });
}

// Kept for the tab, so that a reload is still the same page to the server
function stored(key) {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function store(key, value) {
  try {
    sessionStorage.setItem(key, value);
  } catch {
    // Without storage a reload is a new page, which the server takes after a quiet time
  }
}

const newId = () => globalThis.crypto?.randomUUID?.() || `tab-${Math.random().toString(36).slice(2, 14)}`;

/** False when another live page has this id, or when that cannot be known. Held until this page goes. */
function hold(id) {
  // Without locks each page load gets an id of its own: a reload then waits for the server's quiet time
  if (!navigator.locks) return Promise.resolve(false);
  return new Promise((resolve) => {
    // A short wait: after a reload the old page may not have let go yet
    navigator.locks.request(`${CLIENT_KEY}:${id}`, { signal: AbortSignal.timeout(HOLD_WAIT_MS) }, () => {
      resolve(true);
      return new Promise(() => {});
    }).catch(() => resolve(false));
  });
}

// A duplicated tab starts with a copy of sessionStorage, so the stored id may be another's
async function claimId() {
  let id = stored(CLIENT_KEY) || newId();
  if (!(await hold(id))) {
    id = newId();
    await hold(id);
  }
  store(CLIENT_KEY, id);
  return id;
}

let ownId = null;
const clientId = () => (ownId ??= claimId());

/** The wallet runs this tab answers, to go on with after a reload, whatever chat is open then. */
export function rememberedRuns() {
  try {
    const ids = JSON.parse(stored(RUNS_KEY));
    return Array.isArray(ids) ? ids : [];
  } catch {
    return [];
  }
}

export const rememberRun = (id) => store(RUNS_KEY, JSON.stringify([...new Set([...rememberedRuns(), id])]));
export const forgetRun = (id) => store(RUNS_KEY, JSON.stringify(rememberedRuns().filter((other) => other !== id)));

const sleep = (ms, signal) => new Promise((resolve) => {
  const done = () => {
    clearTimeout(timer);
    signal.removeEventListener('abort', done);
    resolve();
  };
  const timer = setTimeout(done, ms);
  signal.addEventListener('abort', done);
  if (signal.aborted) done();
});

/** What the server takes of the wallet's answer (serializers.py). */
function answerOf({ message, finishReason, model, usage }, provider) {
  return {
    message: {
      content: message.content ?? '',
      toolCalls: (message.toolCalls ?? []).map(({ id, name, arguments: args }) => ({ id, name, arguments: args }))
    },
    finishReason,
    model: model ?? '',
    provider,
    ...(usage && {
      usage: {
        inputTokens: usage.inputTokens,
        outputTokens: usage.outputTokens,
        cachedInputTokens: usage.cachedInputTokens ?? 0
      }
    })
  };
}

function errorOf({ code, status }) {
  return {
    code: /^[a-z0-9_]{1,60}$/.test(code) ? code : 'wallet_error',
    ...(Number.isInteger(status) && status >= 0 && status <= 999 && { status })
  };
}

/**
 * Answer the turns of one run until it ends, whatever chat is open. `onState` says what the
 * page does: here, answering, locked, elsewhere or missing. `onEnd`: there is no more to do.
 * @returns {{ stop: () => void, unlock: () => Promise<void> }} `unlock` is for a click
 */
export function driveWalletRun({ api, runId, onState, onEnd }) {
  const stopped = new AbortController();
  let client = null;
  let wallet = null;
  // The messages of the conversation, as the server sent them
  let held = { conversation: '', messages: [] };
  // Set while the wallet waits for a click: go on
  let resume = null;

  const click = (signal) => new Promise((resolve) => {
    const done = () => {
      resume = null;
      signal.removeEventListener('abort', done);
      resolve();
    };
    resume = done;
    signal.addEventListener('abort', done);
  });

  /** One model call. Null when it was called off. */
  async function ask(turn, account, signal) {
    let busy = 0;
    while (!signal.aborted) {
      try {
        const link = await wallet.request('status').catch(() => null);
        // Never sent to another account than the one the person started with
        if (link?.connected && link.providerName !== account) return { error: { code: 'account_changed' } };
        if (signal.aborted) break;
        onState('answering');
        let provider = null;
        const response = await wallet.request(
          'chat',
          { messages: held.messages, tools: turn.tools, options: turn.options },
          (event) => { if (event.kind === 'start') provider = event.providerName; },
          signal
        );
        return { response: answerOf(response, provider ?? link?.providerName ?? account) };
      } catch (error) {
        if (signal.aborted) break;
        if (NEEDS_CLICK.includes(error.code)) {
          onState('locked');
          await click(signal);
        } else if (error.code === 'site_busy' && busy < BUSY_TRIES) {
          busy += 1;
          await sleep(BUSY_MS * busy, signal);
        } else {
          return { error: errorOf(error) };
        }
      }
    }
    return null;
  }

  /** Send the answer; kept over a lost connection, so the model is not asked twice. */
  async function send(turnId, result, signal) {
    let body = result;
    while (!signal.aborted) {
      try {
        await api.answerTurn(runId, { clientId: client, turn: turnId, ...body });
        return;
      } catch (error) {
        if (error.status === 400 && body.response) body = { error: { code: 'answer_refused' } };
        else if (error.status && error.status < 500 && error.status !== 429) return;
        else await sleep(BUSY_MS, signal);
      }
    }
  }

  async function answer(turn, account) {
    held = { conversation: turn.conversation, messages: [...held.messages.slice(0, turn.from), ...turn.messages] };
    const call = new AbortController();
    const off = () => call.abort();
    stopped.signal.addEventListener('abort', off);
    const beat = setInterval(async () => {
      try {
        const alive = await api.alive(runId, { clientId: client });
        if (alive.turn !== turn.id) call.abort();
      } catch (error) {
        if (error.status === 404 || error.status === 409) call.abort();
      }
    }, ALIVE_MS);
    try {
      const result = await ask(turn, account, call.signal);
      if (result) await send(turn.id, result, call.signal);
    } finally {
      clearInterval(beat);
      stopped.signal.removeEventListener('abort', off);
    }
  }

  async function run() {
    wallet = await findWallet();
    // A browser with no wallet must not hold the run: it would keep it from ending
    if (!wallet) return onState('missing');
    client = await clientId();
    // Unlocked in the wallet itself, with no click here
    const unlisten = wallet.onLink?.((link) => { if (link.connected) resume?.(); });
    let wait = LOOK_MS;
    let errors = 0;
    while (!stopped.signal.aborted) {
      try {
        const body = await api.turn(runId, {
          clientId: client, conversation: held.conversation, have: held.messages.length
        });
        errors = 0;
        if (stopped.signal.aborted) break;
        if (!UNFINISHED.includes(body.status)) break;
        if (body.turn) {
          await answer(body.turn, body.account);
          wait = LOOK_MS;
          if (!stopped.signal.aborted) onState('here');
          continue;
        }
        onState('here');
        await sleep(body.status === 'running' ? wait : LOOK_QUEUED_MS, stopped.signal);
        wait = Math.min(wait * 2, LOOK_MAX_MS);
      } catch (error) {
        if (error.status === 404 || error.code === 'wrong_state') break;
        if (error.code === 'held_elsewhere') {
          onState('elsewhere');
          await sleep(ELSEWHERE_MS, stopped.signal);
        } else {
          errors += 1;
          await sleep(Math.min(LOOK_MAX_MS * errors, ELSEWHERE_MS), stopped.signal);
        }
      }
    }
    unlisten?.();
    if (!stopped.signal.aborted) onEnd();
  }

  run();

  return {
    stop: () => stopped.abort(),
    async unlock() {
      try {
        // First thing in the click, as the wallet opens its window only then
        await wallet.request('connect');
        resume?.();
      } catch {
        // Still locked: the button stays
      }
    }
  };
}
