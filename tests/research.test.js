import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  researchApi, pollRun, pollDelay, mergeRun, lastSeq, viewOf, stepOf, announcementFor,
  parsePlan, planText, splitStep, firstLine, leadModel, modelChoice, modelName, clock, refLink, groupSources, hebrewNumber, isLastSearch, labelOf, numberSources, readSoFar, withResearchRuns, historyStatusKey
} from '../src/lib/research.js';

const contract = (name) => JSON.parse(readFileSync(
  new URL(`../server/research/tests/fixtures/contract/${name}.json`, import.meta.url), 'utf-8'
));

test('every contract run object has a view, with the composer the state needs', () => {
  const expected = {
    planning: ['planning', 'busy'], needs_answer: ['question', 'answer'], plan_ready: ['plan', 'plan'],
    queued: ['queued', 'busy'], running: ['running', 'busy'], stopping: ['stopping', 'busy'],
    done: ['report', 'open'], partial: ['report', 'open'], stopped: ['stopped', 'open'],
    failed: ['failed', 'open'], cancelled: ['cancelled', 'open'], expired: ['expired', 'open']
  };
  for (const [name, [kind, composer]] of Object.entries(expected)) {
    const view = viewOf(contract(name));
    assert.deepEqual([name, view.kind, view.composer], [name, kind, composer]);
  }
  for (const reason of ['time_limit', 'tool_limit', 'cost_limit']) {
    assert.equal(viewOf({ ...contract('partial'), stopReason: reason }).banner, reason);
  }
  assert.equal(viewOf({ ...contract('partial'), stopReason: 'other' }).banner, 'limit');
  assert.equal(viewOf(contract('stopped')).banner, 'stopped');
  assert.equal(viewOf(contract('done')).banner, null);
});

test('new events are added to the ones already seen', () => {
  const run = contract('running');
  const next = { ...run, events: [run.events.at(-1), { seq: 5, type: 'check', args: {} }] };
  const merged = mergeRun(run, next);
  assert.deepEqual(merged.events.map(e => e.seq), [1, 2, 3, 4, 5]);
  assert.equal(lastSeq(merged), 5);
  assert.equal(lastSeq(null), 0);
});

test('a late answer never takes a run back', () => {
  const running = contract('running');
  const stopping = contract('stopping');
  const stopped = contract('stopped');
  assert.equal(mergeRun(stopping, running).status, 'stopping');
  assert.equal(mergeRun(stopped, running).status, 'stopped');
  assert.equal(mergeRun(running, contract('queued')).status, 'running');
  assert.equal(mergeRun(contract('needs_answer'), contract('planning')).status, 'planning');
});

test('steps are worded from their type, with the ref in the interface language', () => {
  const [search, read] = contract('running').events;
  assert.deepEqual(stepOf(search), { key: 'assistant.research.step.search', values: { query: 'evening Shema time' }, ref: null });
  const step = stepOf(read, true);
  assert.equal(step.key, 'assistant.research.step.read');
  assert.equal(step.values.ref, 'משנה ברכות א׳:א׳');
  assert.deepEqual(step.ref, { en: 'Mishnah Berakhot 1:1', he: 'משנה ברכות א׳:א׳', url_ref: 'Mishnah_Berakhot.1.1' });
  assert.equal(stepOf({ type: 'failed', args: { type: 'read' } }).key, 'assistant.research.step.failed.read');
  assert.equal(stepOf({ type: 'failed', args: { type: 'other' } }).key, 'assistant.research.step.failed.other');
  assert.equal(stepOf({ type: 'unheard_of', args: {} }), null);
});

test('only changes of state are announced', () => {
  assert.equal(announcementFor(null, 'needs_answer'), 'question');
  assert.equal(announcementFor('planning', 'plan_ready'), 'plan');
  assert.equal(announcementFor('queued', 'running'), 'started');
  assert.equal(announcementFor('running', 'running'), null);
  assert.equal(announcementFor('running', 'partial'), 'ready');
  assert.equal(announcementFor('running', 'failed'), 'failed');
  // Reopened: only that it is still going, and nothing about old results
  assert.equal(announcementFor(null, 'running', true), 'inProgress');
  assert.equal(announcementFor(null, 'done', true), null);
});

const depth = JSON.parse(readFileSync(new URL('../e2e/support/depthPlans.json', import.meta.url), 'utf-8'));

test('a step is its title and the questions under it; an old step is its title alone', () => {
  assert.deepEqual(splitStep('Title\n- one\n- two'), { title: 'Title', points: ['one', 'two'] });
  assert.deepEqual(splitStep('When the Shema may be said'), { title: 'When the Shema may be said', points: [] });
  assert.equal(firstLine('Title\n- one'), 'Title');
  assert.equal(firstLine('Title'), 'Title');
});

test('the edit text reads back as the steps it was written from', () => {
  for (const { plan, planReport } of Object.values(depth)) {
    assert.deepEqual(parsePlan(planText(plan), planReport), { lines: plan, report: planReport });
  }
  const old = contract('plan_ready').plan;
  assert.deepEqual(parsePlan(planText(old)), { lines: old, report: '' });
});

test('a line that starts with a dash or a bullet belongs to the step above it', () => {
  assert.deepEqual(parsePlan(' one \n\n - a\n–b\n  • c\ntwo ', ' x \n\n y '),
    { lines: ['one\n- a\n- b\n- c', 'two'], report: 'x\ny' });
  // With no step above it, it is one, so that nothing typed is lost
  assert.deepEqual(parsePlan('- alone\n- under'), { lines: ['alone\n- under'], report: '' });
  // A dash alone is nothing yet
  assert.deepEqual(parsePlan('one\n- '), { lines: ['one'], report: '' });
});

test('the edited plan has the limits of the server, and says which was passed', () => {
  assert.deepEqual(parsePlan(' \n '), { error: 'empty' });
  const steps = (count) => Array.from({ length: count }, (_, i) => `s${i}`).join('\n');
  assert.equal(parsePlan(steps(8)).lines.length, 8);
  assert.deepEqual(parsePlan(steps(9)), { error: 'many', count: 9 });
  // The title, a line break and "- " count, as the server counts them
  const step = (length) => `ok\n${'t'.repeat(10)}\n- ${'x'.repeat(length - 13)}`;
  assert.equal(parsePlan(step(760)).lines[1].length, 760);
  assert.deepEqual(parsePlan(step(761)), { error: 'long', step: 2, count: 761 });
  assert.equal(parsePlan('a', 'x'.repeat(600)).report.length, 600);
  assert.deepEqual(parsePlan('a', 'x'.repeat(601)), { error: 'report', count: 601 });
});

test('the models to choose from come with names, and none without a choice', () => {
  const two = { models: ['claude-opus-5-6', 'claude-sonnet-5-6'], model: 'claude-opus-5-6' };
  assert.deepEqual(modelChoice(two), {
    models: [{ id: 'claude-opus-5-6', name: 'Opus 5.6', family: 'opus' }, { id: 'claude-sonnet-5-6', name: 'Sonnet 5.6', family: 'sonnet' }],
    model: 'claude-opus-5-6'
  });
  assert.equal(modelChoice({ models: [{ id: 'm1', name: 'One' }, { id: 'm2', name: 'Two' }], model: 'm2' }).models[1].name, 'Two');
  assert.equal(modelChoice({}), null);
  assert.equal(modelChoice({ models: ['claude-opus-5-6'], model: 'claude-opus-5-6' }), null);
  assert.equal(modelName('claude-haiku-5-5'), 'Haiku 5.5');
  assert.equal(modelName('something-else'), 'something-else');
});

test('the model chosen now leads, unless it was refused while planning', () => {
  assert.equal(leadModel({ model: 'opus' }, 'sonnet'), 'sonnet');
  assert.equal(leadModel({ model: 'sonnet', modelFallbackFrom: 'opus' }, 'opus'), 'sonnet');
  assert.equal(leadModel({ model: 'sonnet', modelFallbackFrom: 'opus' }, 'haiku'), 'haiku');
  // No choice of model: the run's own, when the server says it
  assert.equal(leadModel({ model: 'opus' }, undefined), 'opus');
  assert.equal(leadModel({}, undefined), undefined);
});

test('elapsed time and ref links', () => {
  assert.equal(clock(134), '2:14');
  assert.equal(clock(5), '0:05');
  const sources = contract('done').report.sources;
  assert.deepEqual(refLink('Mishnah Berakhot 1:1', sources, 'he'), {
    href: 'https://www.sefaria.org/Mishnah_Berakhot.1.1', label: 'משנה ברכות א׳:א׳'
  });
  assert.deepEqual(refLink('Genesis 1:1', [{ ref: 'Genesis 1:1', url: 'javascript:alert(1)' }], 'en'), {
    href: 'https://www.sefaria.org/Genesis.1.1', label: 'Genesis 1:1'
  });
});

test('a source url is followed only to Sefaria and to the Sefaria the widget is on', () => {
  const to = (url, base) => refLink('Genesis 1:1', [{ ref: 'Genesis 1:1', url }], 'en', base).href;
  const fromRef = 'https://www.sefaria.org/Genesis.1.1';
  for (const url of [
    'https://example.com/Genesis.1.1', 'https://www.sefaria.org.example.com/Genesis.1.1',
    'https://www.sefaria.org@example.com/x', 'http://www.sefaria.org/Genesis.1.1', 'not a url'
  ]) assert.equal(to(url), fromRef, url);
  for (const url of ['https://www.sefaria.org/Genesis.1.1?lang=he', 'https://www.sefaria.org.il/Genesis.1.1']) {
    assert.equal(to(url), url);
  }
  const staging = 'https://staging.example.org/Genesis.1.1';
  assert.equal(to(staging, 'https://staging.example.org'), staging);
});

test('history messages that carry a run get its block, once', () => {
  const plain = [{ messageId: 'a', role: 'user' }, { messageId: 'b', role: 'assistant' }];
  assert.equal(withResearchRuns(plain), plain);
  const history = [
    { messageId: 'q1', role: 'user', researchRunId: 'r1' },
    { messageId: 'a1', role: 'assistant', researchRunId: 'r1' },
    { messageId: 'q2', role: 'user', researchRunId: 'r2' }
  ];
  const shown = withResearchRuns(history);
  assert.deepEqual(shown.map(m => [m.role, m.runId ?? m.messageId]), [['user', 'q1'], ['research', 'r1'], ['user', 'q2'], ['research', 'r2']]);
  assert.equal(withResearchRuns(shown), shown);
});

test('history rows say where a research stands', () => {
  assert.equal(historyStatusKey('running'), 'assistant.research.history.running');
  assert.equal(historyStatusKey('partial'), 'assistant.research.history.ready');
  assert.equal(historyStatusKey('stopped'), 'assistant.research.history.stopped');
  assert.equal(historyStatusKey('cancelled'), null);
  assert.equal(historyStatusKey('needs_answer'), null);
  assert.equal(historyStatusKey('plan_ready'), null);
  assert.equal(historyStatusKey(undefined), null);
});

test('calls send the user token in the body and report the error code', async (t) => {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push([url, JSON.parse(init.body)]);
    return url.endsWith('/start')
      ? new Response(JSON.stringify({ error: 'busy' }), { status: 429 })
      : new Response(JSON.stringify(contract('running')), { status: 200 });
  });
  const api = researchApi('/api', 'token');
  await api.status('run1', 3);
  assert.deepEqual(calls[0], ['/api/v2/research/runs/run1', { userId: 'token', after: 3 }]);
  await assert.rejects(api.start('run1'), { code: 'busy', status: 429 });
  assert.deepEqual(calls[1][1], { userId: 'token' });
});

test('polls are slower when hidden, while waiting for the person, and after errors', () => {
  assert.equal(pollDelay({ status: 'running' }), 2000);
  assert.equal(pollDelay({ status: 'plan_ready' }), 10000);
  assert.equal(pollDelay({ status: 'running', hidden: true }), 10000);
  assert.equal(pollDelay({ status: 'running', errors: 2 }), 8000);
  assert.equal(pollDelay({ status: 'running', errors: 9 }), 30000);
});

test('one poller: it stops at an end status', async () => {
  const seen = [];
  const answers = [contract('running'), contract('done'), contract('running')];
  await new Promise(resolve => {
    pollRun({
      load: async () => answers.shift(),
      onRun: run => { seen.push(run.status); if (run.status === 'done') resolve(); return run; },
      delay: () => 0
    });
  });
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(seen, ['running', 'done']);
});

test('one poller: errors are retried, a gone run ends it, and stopping aborts the request', async () => {
  let calls = 0;
  const errors = [];
  await new Promise(resolve => {
    pollRun({
      load: async () => {
        calls += 1;
        throw Object.assign(new Error('no'), { status: calls === 1 ? 500 : 404 });
      },
      onRun: run => run,
      onError: (error, gone) => { errors.push(gone); if (gone) resolve(); },
      delay: () => 0
    });
  });
  assert.deepEqual(errors, [false, true]);

  let signal;
  const stop = pollRun({ load: (s) => { signal = s; return new Promise(() => {}); }, onRun: run => run });
  await new Promise(resolve => setTimeout(resolve, 10));
  stop();
  assert.equal(signal.aborted, true);
});

test('the saved report is kept behind its block, to show when the run is gone', () => {
  const report = { messageId: 'a1', role: 'assistant', content: 'As text', researchRunId: 'r1' };
  const [block] = withResearchRuns([report]);
  assert.equal(block.saved, report);
});

test('sources are grouped by category in the library\'s order, each name once', () => {
  const at = (ref, category, he = '') => ({ ref, he, category });
  const sources = [
    at('Rashi on Berakhot 2a:1', 'Commentary'), at('Ketubot 105a:7', 'Talmud', 'כתובות ק״ה א'),
    at('Ketubot 105a:11', 'Talmud', 'כתובות ק״ה א'), at('Pirkei Avot 4:5', 'Mishnah'), at('Somewhere 1'), at('Else 2', 'New')
  ];
  const shape = (lang) => groupSources(sources, lang).map(({ category, items }) => [category.key, items.length]);
  assert.deepEqual(shape('en'), [['mishnah', 1], ['talmud', 2], ['commentary', 1], ['other', 2]]);
  assert.deepEqual(shape('he'), [['mishnah', 1], ['talmud', 2], ['commentary', 1], ['other', 2]]);
});

test('what a run has read links to the Sefaria the widget is on', () => {
  const [source, ...rest] = readSoFar(contract('running'), 'https://www.sefaria.org.il');
  assert.deepEqual(rest, []);
  assert.deepEqual([source.ref, source.category, source.href],
    ['Mishnah Berakhot 1:1', 'Mishnah', 'https://www.sefaria.org.il/Mishnah_Berakhot.1.1']);
});

test('a report numbers its sources in the order they are read, one number a name', () => {
  const sources = [
    { ref: 'Never cited 1' }, { ref: 'Ketubot 105a:7', he: 'כתובות ק״ה א' }, { ref: 'Ketubot 105a:11', he: 'כתובות ק״ה א' },
    { ref: 'Avot 4:5', he: 'אבות ד׳:ה׳' }
  ];
  const report = {
    short_answer: [{ kind: 'claim', refs: ['Avot 4:5'] }],
    findings: [{ items: [{ kind: 'quote', ref: 'Ketubot 105a:11' }, { kind: 'synthesis', refs: ['Avot 4:5', 'Ketubot 105a:7'] }] }],
    disagreements: [{ positions: [{ refs: ['Unlisted 3'] }] }]
  };
  assert.deepEqual([...numberSources(report, sources, 'en')],
    [['Avot 4:5', 1], ['Ketubot 105a:11', 2], ['Ketubot 105a:7', 3], ['Unlisted 3', 4], ['Never cited 1', 5]]);
  assert.deepEqual([...numberSources(report, sources, 'he')],
    [['אבות ד׳:ה׳', 1], ['כתובות ק״ה א:י״א', 2], ['כתובות ק״ה א:ז׳', 3], ['Unlisted 3', 4], ['Never cited 1', 5]]);
});

test('the last search left cannot be switched off', () => {
  const sources = { pageindex: true, semantic: true, topics: true };
  assert.equal(isLastSearch(sources, 'semantic'), false);
  assert.equal(isLastSearch({ ...sources, pageindex: false }, 'semantic'), true);
  assert.equal(isLastSearch({ ...sources, pageindex: false }, 'topics'), false);
});

test('a line of a page has its own Hebrew name', () => {
  const name = (ref, he) => labelOf({ ref, he }, 'he');
  assert.equal(name('Ketubot 105a:7', 'כתובות ק״ה א'), 'כתובות ק״ה א:ז׳');
  assert.equal(name('Genesis 1:26', 'בראשית א׳'), 'בראשית א׳:כ״ו');
  assert.equal(name('Ran on Nedarim 37a:5:1', 'ר״ן על נדרים ל״ז א'), 'ר״ן על נדרים ל״ז א:ה׳:א׳');
  assert.equal(name('Genesis 1:1-3', 'בראשית א׳'), 'בראשית א׳:א׳-ג׳');
  // Named in full already, or not by numbers
  assert.equal(name("Shulchan Arukh, Yoreh De'ah 246:5", 'שולחן ערוך, יורה דעה רמ״ו:ה׳'), 'שולחן ערוך, יורה דעה רמ״ו:ה׳');
  assert.equal(name('Sefer HaTashbetz, Part I 142', 'ספר התשב״ץ, חלק ראשון קמ״ב'), 'ספר התשב״ץ, חלק ראשון קמ״ב');
  assert.equal(name('Kuzari, Introduction', 'כוזרי, הקדמה'), 'כוזרי, הקדמה');
  assert.equal(labelOf({ ref: 'Genesis 1:26', he: 'בראשית א׳' }, 'en'), 'Genesis 1:26');
  assert.deepEqual([15, 16, 115, 246, 7, 500].map(hebrewNumber), ['ט״ו', 'ט״ז', 'קט״ו', 'רמ״ו', 'ז׳', 'ת״ק']);
});

test('a line of a Zohar page is not merged with the page\'s other lines', () => {
  const name = (ref) => labelOf({ ref, he: 'זוהר א׳:ט״ו א' }, 'he');
  assert.equal(name('Zohar 1:15a:5'), 'זוהר א׳:ט״ו א:ה׳');
});

test('a folio the Hebrew name lacks is written as its number and amud', () => {
  const name = (ref) => labelOf({ ref, he: 'זוהר א׳' }, 'he');
  assert.equal(name('Zohar 1:15a:5'), 'זוהר א׳:ט״ו א:ה׳');
  assert.equal(name('Zohar 1:15b'), 'זוהר א׳:ט״ו ב');
  assert.equal(name('Zohar 1:15a-15b'), 'זוהר א׳:ט״ו א-ט״ו ב');
});
