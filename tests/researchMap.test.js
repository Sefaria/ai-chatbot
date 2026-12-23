import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { mergeRun, lastSeq } from '../src/lib/research.js';
import { citedBy, hasMap, mapEdges, pathThrough, researchMap } from '../src/lib/researchMap.js';

const contract = (name) => JSON.parse(readFileSync(
  new URL(`../server/research/tests/fixtures/contract/${name}.json`, import.meta.url), 'utf-8'
));
const mapped = JSON.parse(readFileSync(new URL('../e2e/support/mapRun.json', import.meta.url), 'utf-8'));
const line = (map, id) => map.lines.find((group) => group.id === id);
const step = (map, id) => map.lines.flatMap((group) => group.steps).find((s) => s.id === id);

test('a cited segment or range counts for the passage that was opened around it', () => {
  assert.equal(citedBy('Berakhot 2a', ['Berakhot 2a:3']), true);
  assert.equal(citedBy('Berakhot 2a', ['Berakhot.2a.1-2']), true);
  assert.equal(citedBy('Berakhot 2a:1-4', ['Berakhot 2a:3']), true);
  assert.equal(citedBy('Berakhot 2a:3', ['Berakhot 2a:3']), true);
  assert.equal(citedBy('Berakhot 2a:5', ['Berakhot 2a:1–4']), false);
  // Another page, and a book is not every place in it
  assert.equal(citedBy('Berakhot 2b', ['Berakhot 2a:3']), false);
  assert.equal(citedBy('Ruth', ['Ruth 1:1']), false);
  // A line that was opened is not cited by a citation of more than it
  assert.equal(citedBy('Berakhot 2a:3', ['Berakhot 2a']), false);
});

test('steps are grouped under their plan lines, with what was opened under the step that gave it', () => {
  const map = researchMap(mapped);
  assert.equal(map.recorded, true);
  assert.deepEqual(map.lines.map((g) => [g.id, g.steps.map((s) => s.id)]), [
    ['l1', ['s1', 's4']], ['l2', ['s6', 'd2']], ['l3', []], ['l0', ['s10']]
  ]);
  assert.deepEqual(step(map, 's1').passages.map((p) => [p.ref, p.cited]), [
    ['Mishnah Berakhot 1:1', true], ['Berakhot 2a', true]
  ]);
  assert.deepEqual(step(map, 's6').passages.map((p) => [p.ref, p.cited]), [['Berakhot 3a', false]]);
  // Opened by name, by no search
  assert.equal(step(map, 'd2').kind, 'direct');
  assert.deepEqual(step(map, 'd2').passages.map((p) => p.ref), ['Exodus 2:2']);
  assert.deepEqual(map.totals, { searches: 3, found: 14, opened: 4, cited: 2 });
});

test('a search says what ran, where it was held and what failed or found nothing', () => {
  const map = researchMap(mapped);
  assert.deepEqual(step(map, 's1').tools, [
    { name: 'words', engine: 'pageindex', hits: 10 }, { name: 'meaning', hits: 1 }
  ]);
  assert.equal(step(map, 's4').tools[1].failed, 'slow');
  assert.equal(step(map, 's6').kind, 'links');
  assert.deepEqual(step(map, 's10').heldTo, { en: 'Ruth', he: 'רות', kind: 'book' });
  assert.equal(step(map, 's10').passages.length, 0);
  assert.equal(step(map, 's10').tools[0].hits, 0);
  // The `failed` event after a failed search is the search itself, not another step
  assert.equal(map.lines.flatMap((g) => g.steps).filter((s) => s.kind === 'failed').length, 0);
});

test('without any plan line the steps are one list, and the plan is beside it', () => {
  const run = { ...mapped, events: mapped.events.map((e) => ({ ...e, args: { ...e.args, planLine: undefined } })) };
  const map = researchMap(run);
  assert.equal(map.grouped, false);
  assert.deepEqual(map.lines.map((g) => g.id), ['all']);
});

test('an old run is shown in the order of time: no links and no counts', () => {
  const run = contract('done');
  const map = researchMap(run);
  assert.equal(map.recorded, false);
  assert.equal(map.totals, null);
  assert.deepEqual(map.lines.map((g) => g.id), ['all']);
  assert.deepEqual(map.lines[0].steps.map((s) => [s.kind, s.passages.length]), [
    ['search', 0], ['opened', 1], ['links', 0], ['browse', 0]
  ]);
  assert.equal(map.lines[0].steps[1].passages[0].cited, true);
});

test('a read with no record of where it came from is not called direct', () => {
  const run = { ...mapped, events: [mapped.events[0], { seq: 2, type: 'read', args: { ref: 'Genesis 1:1', planLine: 1 } }] };
  assert.deepEqual(line(researchMap(run), 'l1').steps.map((s) => s.kind), ['search', 'unrecorded']);
});

test('a passage opened twice is one passage, and a run without steps has no map', () => {
  const read = mapped.events.find((e) => e.type === 'read');
  const run = { ...mapped, events: [...mapped.events, { ...read, seq: 30 }] };
  assert.equal(researchMap(run).totals.opened, 4);
  assert.equal(hasMap(run), true);
  assert.equal(hasMap({ ...run, events: [{ seq: 1, type: 'check', args: {} }] }), false);
});

test('the lines lead from the question to the report, and a choice keeps its whole path', () => {
  const map = researchMap(mapped);
  const edges = mapEdges(map);
  const has = (a, b) => edges.find(([x, y]) => x === a && y === b);
  assert.ok(has('q', 'l1') && has('l1', 's1') && has('s1', 'p2') && has('p2', 'r'));
  assert.equal(has('p7', 'r'), undefined);
  assert.equal(has('s1', 'p2')[2], true);
  assert.equal(has('l2', 's6')[2], false);
  // A line with no search still leads on
  assert.ok(has('l3', 'r'));
  assert.deepEqual([...pathThrough(edges, 'p2')].sort(), ['l1', 'p2', 'q', 'r', 's1']);
});

test('an event sent again once completed replaces the one seen before', () => {
  const run = contract('running');
  const first = { ...run, events: [{ seq: 1, type: 'search', args: { query: 'a' } }, { seq: 2, type: 'check', args: {} }] };
  const done = { seq: 1, type: 'search', args: { query: 'a', results: [], doneSeq: 2 } };
  const merged = mergeRun(first, { ...run, events: [done] });
  assert.deepEqual(merged.events.map((e) => e.seq), [1, 2]);
  assert.deepEqual(merged.events[0], done);
  assert.equal(lastSeq(merged), 2);
  // A late answer from before it was completed does not undo it
  assert.deepEqual(mergeRun(merged, first).events[0], done);
});

test('a result or a link that was opened takes the Hebrew name the passage came with', () => {
  const events = [
    { seq: 1, type: 'search', args: { query: 'a', searches: [], results: [
      { ref: 'Taanit 7a:2' }, { ref: 'Ruth 1:1', he: 'רות א׳:א׳' }, { ref: 'Ruth 2:2' }] } },
    { seq: 2, type: 'links', args: { ref: 'Taanit 7a:2', he: '', results: [], from: null } },
    { seq: 3, type: 'read', args: { ref: 'Taanit 7a:2', he: 'תענית ז׳ א:ב׳', from: { seq: 1 } } }
  ];
  const map = researchMap({ events });
  assert.deepEqual(step(map, 's1').results.map((result) => result.he), ['תענית ז׳ א:ב׳', 'רות א׳:א׳', undefined]);
  assert.equal(step(map, 's2').he, 'תענית ז׳ א:ב׳');
  // The run's own events are left as they came
  assert.equal(events[0].args.results[0].he, undefined);
});

test('the map words a plan line by its first line', () => {
  const plan = mapped.plan.map((step) => `${step}\n- a question under it`);
  const map = researchMap({ ...mapped, plan });
  assert.deepEqual(map.plan, mapped.plan);
  assert.equal(line(map, 'l1').text, mapped.plan[0]);
});
