/**
 * Deep research: the API calls, the poller, and what a run object means for the view.
 * The run object is the server's; see server/research/tests/fixtures/contract/.
 */

const BUSY = ['planning', 'queued', 'running', 'stopping'];
const ENDED = ['done', 'partial', 'stopped', 'failed', 'cancelled', 'expired'];
// Statuses that only move forward: a late answer must not take a run back.
const ORDER = { queued: 1, running: 2, stopping: 3 };
const SEFARIA_URL = 'https://www.sefaria.org';
const SEFARIA_ORIGINS = [SEFARIA_URL, 'https://www.sefaria.org.il'];
// As the server has them (serializers.py)
export const MAX_PLAN_STEPS = 8;
export const MAX_STEP_CHARS = 760;
export const MAX_REPORT_CHARS = 600;

export const isEnded = (status) => ENDED.includes(status);

export function researchApi(apiBaseUrl, userId) {
  async function post(path, body = {}, signal) {
    const response = await fetch(`${apiBaseUrl}/v2/research/${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ userId, ...body }),
      signal
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      const error = new Error(`Research request failed: ${response.status}`);
      error.status = response.status;
      error.code = data?.error;
      throw error;
    }
    return data;
  }

  return {
    capability: () => post('capability'),
    // { sources } or { model }
    preferences: (body) => post('preferences', body),
    create: (body) => post('runs', body),
    status: (runId, after, signal) => post(`runs/${runId}`, { after }, signal),
    answer: (runId, body) => post(`runs/${runId}/answer`, body),
    // `changes`: { plan, plan_report } of an edited plan
    start: (runId, changes = {}) => post(`runs/${runId}/start`, changes),
    stop: (runId) => post(`runs/${runId}/stop`),
    sheet: (runId) => post(`runs/${runId}/sheet`),
    // A run on the person's own account: the page answers its model turns
    turn: (runId, body) => post(`runs/${runId}/turn`, body),
    alive: (runId, body) => post(`runs/${runId}/turn/alive`, body),
    answerTurn: (runId, body) => post(`runs/${runId}/turn/answer`, body),
    active: (sessionId) => post('active', { sessionId })
  };
}

/** How long to wait before asking again. */
export function pollDelay({ status, errors = 0, hidden = false }) {
  if (errors) return Math.min(2000 * 2 ** errors, 30_000);
  // Waiting for the person: only expiry can change it.
  return hidden || status === 'needs_answer' || status === 'plan_ready' ? 10_000 : 2000;
}

/**
 * Ask for one run until it ends. `load(signal)` fetches it; `onRun` returns the run as now known.
 * `onError(error, gone)`: gone when the server no longer has it for this user.
 * @returns {() => void} stop, aborting a request in flight
 */
export function pollRun({ load, onRun, onError, onEnd, delay = pollDelay }) {
  const controller = new AbortController();
  let timer = null;
  let errors = 0;
  let status = null;

  async function ask() {
    try {
      const run = await load(controller.signal);
      if (controller.signal.aborted) return;
      errors = 0;
      status = onRun(run).status;
    } catch (error) {
      if (controller.signal.aborted) return;
      errors += 1;
      const gone = error.status === 404;
      onError?.(error, gone);
      if (gone) return onEnd?.();
    }
    if (isEnded(status)) return onEnd?.();
    timer = setTimeout(ask, delay({ status, errors, hidden: !!globalThis.document?.hidden }));
  }

  ask();
  return () => {
    controller.abort();
    clearTimeout(timer);
  };
}

export const lastSeq = (run) => run?.events.at(-1)?.seq ?? 0;

/**
 * The run as now known: `next` carries the events after those already seen, and again any that
 * was completed since. Each replaces the one of its number; a late answer never undoes that.
 */
export function mergeRun(previous, next) {
  if (!previous || previous.id !== next.id) return next;
  if (isEnded(previous.status) && !isEnded(next.status)) return previous;
  if (ORDER[next.status] < ORDER[previous.status]) return previous;
  const events = new Map(previous.events.map((event) => [event.seq, event]));
  for (const event of next.events) {
    if (!events.get(event.seq)?.args?.doneSeq || event.args?.doneSeq) events.set(event.seq, event);
  }
  return { ...next, events: [...events.values()].sort((a, b) => a.seq - b.seq) };
}

const KINDS = {
  needs_answer: 'question',
  plan_ready: 'plan',
  done: 'report',
  partial: 'report'
};

const LIMITS = ['time_limit', 'tool_limit', 'cost_limit'];
// Why only a run on the person's own account ends
export const WALLET_REASONS = ['page_gone', 'wallet_limit', 'wallet_error'];

/** Why a report is partial, by the name of its `partial.*` string: which limit, when that is known. */
function bannerOf({ report, stopReason }) {
  if (!report?.partial) return null;
  if (WALLET_REASONS.includes(stopReason)) return stopReason;
  return report.partial_reason === 'limit' && LIMITS.includes(stopReason) ? stopReason : report.partial_reason;
}

/** What to show for a run, and what the text box is for meanwhile. */
export function viewOf(run) {
  const { status } = run;
  let composer = 'open';
  if (BUSY.includes(status)) composer = 'busy';
  if (status === 'needs_answer') composer = 'answer';
  if (status === 'plan_ready') composer = 'plan';
  return {
    kind: KINDS[status] ?? status,
    composer,
    banner: bannerOf(run)
  };
}

/** What a report searched with PageIndex links to. */
export const PAGEINDEX_GUIDE = 'https://github.com/Sefaria/sefaria-pageindex/blob/main/docs/connect-to-claude.md';

// Sefaria's main categories in the library's order, each with its design-system colour
const CATEGORIES = [
  ['Tanakh', 'tanakh', '--category-tanakh-teal'],
  ['Targum', 'targum', '--category-essay-links-green'],
  ['Mishnah', 'mishnah', '--category-mishnah-blue'],
  ['Tosefta', 'tosefta', '--category-taanitic-green'],
  ['Talmud', 'talmud', '--category-talmud-gold'],
  ['Midrash', 'midrash', '--category-midrash-green'],
  ['Halakhah', 'halakhah', '--category-halakhah-red'],
  ['Responsa', 'responsa', '--category-responsa-red'],
  ['Kabbalah', 'kabbalah', '--category-kabbalah-purple'],
  ['Liturgy', 'liturgy', '--category-liturgy-rose'],
  ['Jewish Thought', 'thought', '--category-philosophy-purple'],
  ['Chasidut', 'chasidut', '--category-chasidut-green'],
  ['Musar', 'musar', '--category-mussar-purple'],
  ['Second Temple', 'second_temple', '--category-apocrypha-pink'],
  ['Commentary', 'commentary', '--category-commentary-blue'],
  ['Quoting Commentary', 'quoting', '--category-commentary-blue'],
  ['Modern Commentary', 'modern', '--category-modern-works-blue'],
  ['Reference', 'reference', '--category-reference-orange']
].map(([name, key, token]) => ({ name, key, color: `var(${token})` }));
const OTHER = { name: '', key: 'other', color: 'var(--text-muted)' };

/** How a source's category is worded and coloured; a missing or unknown one is "other". */
export const categoryOf = (name) => CATEGORIES.find((category) => category.name === name) ?? OTHER;

const HEBREW_NUMBERS = [[400, 'ת'], [300, 'ש'], [200, 'ר'], [100, 'ק'], [90, 'צ'], [80, 'פ'], [70, 'ע'], [60, 'ס'], [50, 'נ'],
  [40, 'מ'], [30, 'ל'], [20, 'כ'], [10, 'י'], [9, 'ט'], [8, 'ח'], [7, 'ז'], [6, 'ו'], [5, 'ה'], [4, 'ד'], [3, 'ג'], [2, 'ב'], [1, 'א']];

/** 7 → ז׳, 26 → כ״ו, 15 → ט״ו */
export function hebrewNumber(number) {
  let left = number;
  let letters = '';
  for (const [value, letter] of HEBREW_NUMBERS) {
    while (left >= value) {
      letters += letter;
      left -= value;
    }
  }
  letters = letters.replace('יה', 'טו').replace('יו', 'טז');
  return letters.length > 1 ? `${letters.slice(0, -1)}״${letters.at(-1)}` : `${letters}׳`;
}

/**
 * A source's name in the reader's language. A line of a page has the page's Hebrew name, so the
 * parts it lacks come from the ref: "Ketubot 105a:7" is כתובות ק״ה א:ז׳.
 */
export function labelOf(source, lang) {
  if (lang !== 'he' || !source.he) return source.ref;
  const place = source.ref.match(/ (\d+[ab]?(?::\d+[ab]?)*(?:-\d+[ab]?)?)$/)?.[1].split(':') ?? [];
  const missing = place.slice(source.he.split(':').length);
  // A folio is its number and its amud: 15a is ט״ו א
  const hebrew = (part) => part.split('-').map((number) => {
    const amud = { a: ' א', b: ' ב' }[number.at(-1)];
    return amud ? hebrewNumber(+number.slice(0, -1)) + amud : hebrewNumber(+number);
  }).join('-');
  return [source.he, ...missing.map(hebrew)].join(':');
}

/** Each source once by the name it is shown under. */
export function distinct(sources, lang) {
  const seen = new Set();
  return sources.filter((source) => !seen.has(labelOf(source, lang)) && seen.add(labelOf(source, lang)));
}

/** Sources under their categories, in the library's order. */
export function groupSources(sources, lang) {
  const unique = distinct(sources, lang);
  return [...CATEGORIES, OTHER]
    .map((category) => ({ category, items: unique.filter((source) => categoryOf(source.category) === category) }))
    .filter(({ items }) => items.length);
}

/** The refs of a report in the order they are read, each name numbered once: name -> number. */
export function numberSources(report, sources, lang) {
  const items = [
    ...report.short_answer,
    ...report.findings.flatMap((finding) => finding.items),
    ...report.disagreements.flatMap((dispute) => dispute.positions)
  ];
  const cited = items.flatMap((item) => (item.kind === 'quote' ? [item.ref] : item.refs ?? []));
  const find = (ref) => sources.find((source) => source.ref === ref) ?? { ref };
  const names = [...cited.map(find), ...sources].map((source) => labelOf(source, lang));
  return new Map([...new Set(names)].map((name, index) => [name, index + 1]));
}

/** What a run has read so far, as sources. */
export const readSoFar = (run, base = SEFARIA_URL) =>
  run.events.filter(({ type, args }) => type === 'read' && args.ref)
    .map(({ args }) => ({ ref: args.ref, he: args.he, category: args.category, href: `${base}/${urlRef(args.ref)}` }));

// One of these must stay on: without a search there is nothing to read
const SEARCHES = ['pageindex', 'semantic'];

/** Whether a source is the last search left, which can't be switched off. */
export const isLastSearch = (sources, name) =>
  SEARCHES.includes(name) && sources[name] && SEARCHES.filter((search) => sources[search]).length === 1;

const FAILED_STEPS = ['search', 'read', 'links', 'browse', 'check', 'write'];

/** The i18n key and values that word one event, and the ref it names. Null for unknown events. */
export function stepOf({ type, args }, hebrew = false) {
  const step = (name, values = {}, ref = null) => ({ key: `assistant.research.step.${name}`, values, ref });
  const named = (en, he) => (hebrew && he) || en;
  switch (type) {
    case 'search':
      return step('search', { query: args.query });
    case 'read':
    case 'links':
      return step(type, { ref: named(args.ref, args.he) }, { en: args.ref, he: args.he, url_ref: urlRef(args.ref) });
    case 'browse':
      return step('browse', { title: named(args.title, args.he) });
    case 'check':
    case 'write':
      return step(type);
    case 'failed':
      return step(`failed.${FAILED_STEPS.includes(args.type) ? args.type : 'other'}`);
    default:
      return null;
  }
}

const ANNOUNCED = {
  needs_answer: 'question',
  plan_ready: 'plan',
  running: 'started',
  stopping: 'stopping',
  stopped: 'stopped',
  failed: 'failed',
  done: 'ready',
  partial: 'ready'
};

/** Which `announce.*` line a change of status earns. `restored`: seen again, not watched. */
export function announcementFor(previous, status, restored = false) {
  if (previous === status) return null;
  if (restored && previous === null) return status === 'running' ? 'inProgress' : null;
  return ANNOUNCED[status] ?? null;
}

// What starts a question under a step, in the edit box and in a stored step
const POINT = /^[-–•]\s*/;

/** A step is one string: its title, then a "- " line for each question under it. */
export function splitStep(step) {
  const [title, ...points] = step.split('\n');
  return { title, points: points.map((point) => point.replace(POINT, '')) };
}

/** What a step is called wherever it is one line: progress, the map. */
export const firstLine = (step) => step.split('\n', 1)[0];

/** The edit box's text, with an empty line between steps. */
export const planText = (plan) => plan.join('\n\n');

const linesOf = (text) => text.split('\n').map((line) => line.trim()).filter(Boolean);

/**
 * The two edit boxes as what is sent: { lines, report }. A line starts a step, unless it starts
 * with a dash or a bullet. Else { error }, with the step and the count that passed a limit.
 */
export function parsePlan(text, reportText = '') {
  const steps = [];
  for (const line of linesOf(text)) {
    const under = POINT.test(line);
    const words = line.replace(POINT, '');
    if (!words) continue;
    // A question with no step above it is one, so that nothing typed is lost
    if (under && steps.length) steps.at(-1).push(`- ${words}`);
    else steps.push([words]);
  }
  const lines = steps.map((step) => step.join('\n'));
  if (!lines.length) return { error: 'empty' };
  if (lines.length > MAX_PLAN_STEPS) return { error: 'many', count: lines.length };
  const long = lines.findIndex((line) => line.length > MAX_STEP_CHARS);
  if (long >= 0) return { error: 'long', step: long + 1, count: lines[long].length };
  const report = linesOf(reportText).join('\n');
  if (report.length > MAX_REPORT_CHARS) return { error: 'report', count: report.length };
  return { lines, report };
}

/** "claude-opus-5-6" → "Opus 5.6"; anything else as it is. */
export function modelName(id) {
  const [, family, major, minor] = id.match(/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?/) ?? [];
  return family ? `${family[0].toUpperCase()}${family.slice(1)} ${[major, minor].filter(Boolean).join('.')}` : id;
}

/**
 * The server's choice of the lead model as { models: [{ id, name, family }], model: id }, or null
 * when there is none to make. The one place that reads its shape: `models` holds ids.
 */
export function modelChoice({ models, model } = {}) {
  if (!models || models.length < 2) return null;
  return {
    models: models.map((entry) => {
      const { id, name } = typeof entry === 'string' ? { id: entry } : entry;
      return { id, name: name ?? modelName(id), family: id.match(/opus|sonnet|haiku/)?.[0] ?? null };
    }),
    model
  };
}

/** What will lead this run: the choice as it stands, unless that model was refused while planning. */
export const leadModel = (run, chosen) => (!chosen || chosen === run.modelFallbackFrom ? run.model : chosen);

export const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

function urlRef(ref) {
  return ref.trim().replace(/ (?=\d[^ ]*$)/, '.').replace(/ /g, '_').replace(/:/g, '.');
}

const originOf = (url) => {
  try {
    return new URL(url).origin;
  } catch {
    return null;
  }
};

/**
 * Where a ref of a report leads, and how it reads in the report's language. A source's url is
 * followed only to Sefaria or to `base`, the Sefaria the widget is on.
 */
export const isSefariaUrl = (url, base = SEFARIA_URL) =>
  [...SEFARIA_ORIGINS, originOf(base)].includes(originOf(url));

export function refLink(ref, sources = [], lang = 'en', base = SEFARIA_URL) {
  const source = sources.find((item) => item.ref === ref);
  const href = isSefariaUrl(source?.url, base) ? source.url : `${SEFARIA_URL}/${urlRef(ref)}`;
  return { href, label: (lang === 'he' && source?.he) || ref };
}

export const researchItem = (messageId, sessionId, runId = null) =>
  ({ messageId: `${messageId}_research`, sessionId, role: 'research', runId });

/**
 * History messages that carry `researchRunId` get the run's block: in place of the saved report,
 * or after the question when there is none. Returns `messages` itself when nothing changes.
 */
export function withResearchRuns(messages) {
  const shown = new Set(messages.filter((m) => m.role === 'research').map((m) => m.runId));
  const reported = new Set(messages.filter((m) => m.role === 'assistant').map((m) => m.researchRunId));
  let changed = false;
  const result = messages.flatMap((message) => {
    const runId = message.researchRunId;
    if (!runId || shown.has(runId) || (message.role === 'user' && reported.has(runId))) return [message];
    shown.add(runId);
    changed = true;
    const item = researchItem(message.messageId, message.sessionId, runId);
    // The saved report stays behind the block, for when the run is purged
    return message.role === 'assistant' ? [{ ...item, saved: message }] : [message, item];
  });
  return changed ? result : messages;
}

// No word for a run that ended with nothing, or that is waiting for the person
const UNWORDED = ['cancelled', 'expired', 'failed', 'needs_answer', 'plan_ready'];

export function historyStatusKey(status) {
  if (!status || UNWORDED.includes(status)) return null;
  const word = !isEnded(status) ? 'running' : status === 'stopped' ? 'stopped' : 'ready';
  return `assistant.research.history.${word}`;
}
