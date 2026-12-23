import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { researchMap } from '../src/lib/researchMap.js';
import { drawResearch, workOf } from '../src/lib/researchDrawing.js';

const json = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf-8'));
const mapped = json('../e2e/support/mapRun.json');

/** 5 plan lines, 40 searches, 60 passages of 12 works. */
function large() {
  const events = [];
  let seq = 0;
  for (let i = 0; i < 40; i += 1) {
    const search = { seq: ++seq, type: 'search', args: { planLine: (i % 5) + 1, query: `search number ${i}`, searches: [{ name: 'words', hits: 3 }, { name: 'meaning', hits: 2 }], results: [] } };
    events.push(search);
    if (i < 20) {
      for (let n = 0; n < 3; n += 1) {
        const ref = `Work ${String.fromCharCode(65 + (i % 12))} ${seq}:${n + 1}`;
        events.push({ seq: ++seq, type: 'read', args: { ref, planLine: (i % 5) + 1, from: { seq: search.seq, type: 'search' } } });
      }
    }
  }
  return { question: 'q', plan: ['a', 'b', 'c', 'd', 'e'], events, report: { sources: [{ ref: 'Work A 1:1' }, { ref: 'Work B 5:2' }] } };
}

const inside = (inner, outer) => inner.x >= outer.x && inner.y >= outer.y && inner.x + inner.w <= outer.x + outer.w && inner.y + inner.h <= outer.y + outer.h;
const meet = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** No two nodes meet, but for a box and what it holds; all are inside the frame. */
function sound(drawing) {
  const frame = { x: 0, y: 0, w: drawing.width, h: drawing.height };
  for (const node of drawing.nodes) assert.ok(inside(node, frame), `${node.id} inside`);
  for (const [i, a] of drawing.nodes.entries()) {
    for (const b of drawing.nodes.slice(i + 1)) {
      const holds = (a.box && inside(b, a)) || (b.box && inside(a, b));
      if (!holds) assert.ok(!meet(a, b), `${a.id} meets ${b.id}`);
    }
  }
  const ids = new Set(drawing.nodes.map((node) => node.id));
  for (const edge of drawing.edges) assert.ok(ids.has(edge.from) && ids.has(edge.to), `${edge.from}-${edge.to}`);
}

const ids = (drawing) => drawing.nodes.map((node) => node.id);
const node = (drawing, id) => drawing.nodes.find((item) => item.id === id);

test('a passage is of the work its ref names', () => {
  assert.equal(workOf('Mishneh Torah, Torah Study 1:7'), 'Mishneh Torah, Torah Study');
  assert.equal(workOf('Nedarim 37a'), 'Nedarim');
  assert.equal(workOf('Sefer HaTashbetz, Part I 142:1-3'), 'Sefer HaTashbetz, Part I');
  assert.equal(workOf('נדרים ל״ז א'), 'נדרים');
  assert.equal(workOf('משנה אבות ד׳:ה׳'), 'משנה אבות');
  assert.equal(workOf('BDB, x'), 'BDB, x');
});

test('one connected picture from the question through plan, searches and passages to the report', () => {
  const drawing = drawResearch(researchMap(mapped));
  sound(drawing);
  for (const id of ['q', 'l1', 'l2', 'l3', 's1', 's4', 's6', 's10', 'p2', 'p3', 'p7', 'p8', 'r']) assert.ok(node(drawing, id), id);
  const joined = new Set(['q']);
  for (let i = 0; i < 6; i += 1) for (const edge of drawing.edges) if (joined.has(edge.from)) joined.add(edge.to);
  for (const item of drawing.nodes.filter((n) => n.kind !== 'capsule')) assert.ok(joined.has(item.id), `${item.id} is joined`);
  // Cited passages lead to the report, strongly
  assert.ok(drawing.edges.some((e) => e.from === 'p2' && e.to === 'r' && e.strong));
  assert.ok(!drawing.edges.some((e) => e.from === 'p7' && e.to === 'r'));
  // A search that opened nothing is a small mark in its line's box, with its tools
  assert.equal(node(drawing, 's4').kind, 'capsule');
  assert.deepEqual(node(drawing, 's4').icons, ['words', 'meaning']);
  assert.equal(node(drawing, 's4').failed, true);
  assert.deepEqual(node(drawing, 's1').icons, ['words', 'meaning']);
  assert.deepEqual(node(drawing, 's6').icons, ['links']);
  // The question is at the start and the report at the end
  assert.ok(node(drawing, 'q').x < node(drawing, 'l1').x && node(drawing, 'l1').x < node(drawing, 's1').x);
  assert.ok(node(drawing, 'p2').x < node(drawing, 'r').x);
});

test('right to left is the mirror', () => {
  const left = drawResearch(researchMap(mapped));
  const right = drawResearch(researchMap(mapped), { rtl: true });
  assert.equal(right.width, left.width);
  for (const item of left.nodes) {
    const mirrored = node(right, item.id);
    assert.equal(mirrored.x, left.width - item.x - item.w, item.id);
    assert.equal(mirrored.y, item.y);
  }
  sound(right);
});

test('the same run is drawn the same way, in the order it was researched', () => {
  const map = researchMap(mapped);
  assert.deepEqual(drawResearch(map), drawResearch(map));
  const drawing = drawResearch(map);
  assert.ok(node(drawing, 's1').y < node(drawing, 's6').y);
  assert.ok(node(drawing, 'l1').y < node(drawing, 'l2').y && node(drawing, 'l2').y < node(drawing, 'l3').y);
});

test('passages of one work are one node with their number, opened on request', () => {
  const map = researchMap(large());
  const folded = drawResearch(map);
  sound(folded);
  const group = folded.nodes.find((item) => item.kind === 'group');
  assert.equal(group.count, 3);
  assert.equal(folded.nodes.filter((item) => item.kind === 'group').length, 20);
  assert.equal(folded.nodes.filter((item) => item.kind === 'passage').length, 0);
  assert.equal(folded.nodes.filter((item) => item.kind === 'capsule').length, 20);
  const open = drawResearch(map, { open: new Set([group.id]) });
  sound(open);
  assert.equal(node(open, group.id).box, true);
  assert.equal(open.nodes.filter((item) => item.kind === 'passage').length, 3);
  assert.deepEqual(node(open, group.id).members, node(folded, group.id).members);
});

test('a wider place gets a wider picture, not a taller one', () => {
  const narrow = drawResearch(researchMap(mapped), { aspect: 0.6 });
  const wide = drawResearch(researchMap(mapped), { aspect: 1.8 });
  assert.ok(wide.width > narrow.width);
  assert.equal(wide.height, narrow.height);
  sound(wide);
});

test('an old run draws no line it has no record of', () => {
  const drawing = drawResearch(researchMap(json('../server/research/tests/fixtures/contract/done.json')));
  sound(drawing);
  assert.ok(!drawing.nodes.some((item) => item.kind === 'plan'));
  assert.ok(!drawing.edges.some((edge) => edge.from.startsWith('s') && edge.to.startsWith('p')));
  assert.ok(ids(drawing).includes('o2'));
});
