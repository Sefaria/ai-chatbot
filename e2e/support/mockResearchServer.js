/**
 * Mock of the research API (/api/v2/research/) over the server's own contract examples.
 * Call after mockChatServer: the later route wins for research paths.
 *
 * The test decides what the run is now (`server.now('running')`); every request about it
 * answers with that, events after `after` only, as the real server does.
 */
import { readFileSync } from 'node:fs';

export const contract = (name) => JSON.parse(readFileSync(
  new URL(`../../server/research/tests/fixtures/contract/${name}.json`, import.meta.url), 'utf-8'
));

export async function mockResearchServer(context, { capability = {} } = {}) {
  const server = {
    /** [path, body] of every research request */
    requests: [],
    capability: { enabled: true, available: true, runs_left: 2, runs_total: 3, minutes: [3, 8],
      sources: { pageindex: true, semantic: true, topics: true, dictionaries: true }, ...capability },
    /** Path suffix → { status, json }: answer that request with an error */
    errors: {},
    run: null,
    ids: null,
    /** The model turn that waits for the page of a wallet run (`turn` sends it), or null */
    turn: null,
    /** What a request's answer changes the run to: create, answer, start, stop. A name or [name, changes] */
    after: { create: 'plan_ready', answer: 'plan_ready', start: 'running', stop: 'stopping' },

    now(name, changes = {}) {
      this.run = { ...contract(name), ...this.ids, ...changes };
    },
    paths() {
      return this.requests.map(([path]) => path);
    },
    bodies(path) {
      return this.requests.filter(([p]) => p === path).map(([, body]) => body);
    }
  };

  await context.route('**/api/v2/research/**', (route) => {
    const path = new URL(route.request().url()).pathname.split('/api/v2/research/')[1];
    const body = route.request().postDataJSON();
    const [first, , ...rest] = path.split('/');
    const action = path === 'runs' ? 'create' : rest.join('/') || (path.includes('/') ? 'runs' : first);
    server.requests.push([action === 'runs' ? 'status' : action, body]);

    const error = server.errors[action === 'runs' ? 'status' : action];
    if (error) return route.fulfill({ status: error.status, json: error.json ?? {} });

    if (action === 'capability') return route.fulfill({ json: server.capability });
    if (action === 'preferences') {
      // As the real server: what was sent is kept, and both are told
      const { capability } = server;
      if (body.sources) {
        capability.sources = Object.fromEntries(Object.keys(capability.sources).map((name) => [name, body.sources.includes(name)]));
      }
      if (body.model) capability.model = body.model;
      return route.fulfill({ json: { sources: capability.sources, models: capability.models, model: capability.model } });
    }
    // A wallet run's page, as wallet_fixtures.py has these messages
    if (action === 'turn') {
      const { status, account } = server.run;
      let turn = null;
      if (server.turn) {
        const { conversation, messages } = server.turn;
        const from = body.conversation === conversation && body.have <= messages.length ? body.have : 0;
        turn = { ...server.turn, from, messages: messages.slice(from) };
      }
      return route.fulfill({ json: { status, account, turn } });
    }
    if (action === 'turn/alive') {
      return route.fulfill({ json: { status: server.run.status, turn: server.turn?.id ?? null } });
    }
    if (action === 'turn/answer') {
      server.turn = null;
      return route.fulfill({ json: server.run });
    }
    if (action === 'create') {
      server.ids = { sessionId: body.sessionId, messageId: body.messageId, question: body.text };
    }
    if (action === 'active') {
      const run = server.run?.sessionId === body.sessionId ? server.run : null;
      return route.fulfill({ json: { run } });
    }
    // A name, or [name, changes]
    if (server.after[action]) server.now(...[server.after[action]].flat());
    // As the real server: newer events, and any completed since that one was the newest
    const after = body.after ?? 0;
    const events = server.run.events.filter((event) => event.seq > after || event.args.doneSeq >= after);
    return route.fulfill({ status: action === 'create' ? 201 : 200, json: { ...server.run, events } });
  });

  return server;
}
