/**
 * A pretend AI Wallet: `window.aiwallet` as the extension puts it on the page. No model and no
 * account. A test reads what the page asked it (`calls`) and answers each `chat` itself.
 * Call before the page is opened; a reload starts it again as it was set.
 */
export async function fakeWallet(page, settings = {}) {
  await page.addInitScript((set) => {
    const state = { providerName: 'Claude', connected: true, locked: false, ...set };
    const calls = [];
    let open = null;
    const link = () => (state.connected && !state.locked
      ? { connected: true, providerName: state.providerName, model: 'claude-sonnet-5-6' }
      : { connected: false });
    window.__wallet = {
      state,
      calls,
      /** The `chat` under way gets this answer, or fails with this error. */
      answer: (response) => open.resolve(response),
      fail: (error) => open.reject(Object.assign(new Error(error.code), error))
    };
    window.aiwallet = {
      isAIWallet: true,
      onLink: () => () => {},
      request(method, params, onEvent, signal) {
        const call = { method, params, aborted: false, clicked: navigator.userActivation?.isActive ?? null };
        calls.push(call);
        if (method === 'status') return Promise.resolve(link());
        if (method === 'connect') {
          state.connected = true;
          state.locked = false;
          return Promise.resolve(link());
        }
        if (state.locked) {
          return Promise.reject(Object.assign(new Error('locked'), { code: 'wallet_locked', status: 403 }));
        }
        return new Promise((resolve, reject) => {
          open = { resolve, reject };
          onEvent({ kind: 'start', providerName: state.providerName, model: 'claude-sonnet-5-6' });
          signal?.addEventListener('abort', () => {
            call.aborted = true;
            reject(signal.reason);
          });
        });
      }
    };
  }, settings);

  const calls = () => page.evaluate(() => window.__wallet.calls);
  return {
    calls,
    methods: async () => (await calls()).map((call) => call.method),
    chats: async () => (await calls()).filter((call) => call.method === 'chat'),
    set: (changes) => page.evaluate((c) => Object.assign(window.__wallet.state, c), changes),
    answer: (response) => page.evaluate((r) => window.__wallet.answer(r), response),
    fail: (error) => page.evaluate((e) => window.__wallet.fail(e), error)
  };
}
