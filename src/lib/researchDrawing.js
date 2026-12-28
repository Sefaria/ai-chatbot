/**
 * Where everything goes in the drawn research map (ResearchDrawing.svelte): the question at the
 * start, a lane for each plan line with its searches and what they opened, the report at the
 * end. A pure function of the model (researchMap.js): no measuring, the same run always the same
 * picture, and right to left its mirror.
 */

// Units of the drawing; the screen scales them
const WIDTH = { end: 40, plan: 26, search: 92, passage: 104 };
const GAPS = [10, 12, 18, 18];
const MAX_EXTRA = 420;
const HEADING = 15;
const PILL = 20;
const ROW = 18;
const GAP = 3;
const LANE = 6;
export const ICON = 13;
// The question and the report: a mark with its caption under it
const END_HEIGHT = 52;
export const END_ANCHOR = 18;

const PLACE = /[\s,:]+\d+[ab]?(?:[:-]\d+[ab]?)*$/;
// A Hebrew number has a geresh or gershayim: ל״ז א, ד׳:ה׳
const HEBREW_PLACE = /\s+[א-ת]*[״׳][א-ת״׳]*(?:[:-][א-ת״׳]+)*(?:\s[אב])?$/;

/** A ref without the place in it: the work. */
export const workOf = (ref) => ref.replace(PLACE, '').replace(HEBREW_PLACE, '');

const iconsOf = (step) => {
  if (step.tools.length) return step.tools.map((tool) => tool.name);
  if (step.kind === 'links') return ['links'];
  if (step.kind === 'failed') return ['failed'];
  return ['contents'];
};
const failedOf = (step) => step.kind === 'failed' || step.tools.some((tool) => tool.failed);
const citedIn = (passages) => passages.filter((passage) => passage.cited).length;

/** One item for each work a step opened: the passage itself when it is the only one. */
function works(step) {
  const byWork = new Map();
  for (const passage of step.passages) {
    const work = workOf(passage.ref);
    byWork.set(work, [...(byWork.get(work) ?? []), passage]);
  }
  return [...byWork.values()].map((passages, index) => ({ id: `g:${step.id}:${index}`, passages }));
}

const passageNode = (passage, y, inset = 0) => ({
  id: passage.id, kind: 'passage', column: 'passage', inset, y, h: ROW, members: [passage.id], passage, cited: passage.cited
});

/** What a step opened, stacked from `top`. Returns the nodes and the height they take. */
function stack(step, top, open) {
  const nodes = [];
  let y = top;
  for (const { id, passages } of works(step)) {
    if (passages.length === 1) {
      nodes.push(passageNode(passages[0], y));
      y += ROW + GAP;
      continue;
    }
    const group = {
      id, kind: 'group', column: 'passage', y, h: ROW, members: passages.map((passage) => passage.id),
      passage: passages[0], count: passages.length, citedCount: citedIn(passages), cited: citedIn(passages) > 0
    };
    nodes.push(group);
    if (open.has(id)) {
      // Opened, it is a box: its name on top, which closes it, and its passages inside
      group.box = true;
      let inner = y + ROW;
      for (const passage of passages) {
        nodes.push(passageNode(passage, inner, 3));
        inner += ROW + GAP;
      }
      group.h = inner - GAP + 3 - y;
    }
    y += group.h + GAP;
  }
  return { nodes, height: Math.max(0, y - GAP - top) };
}

/** Searches that opened nothing: small marks, wrapped inside one box for the lane. */
function cluster(steps, lane, top, width) {
  const inner = width - 2 * GAP;
  let x = 0;
  let row = 0;
  const marks = steps.map((step) => {
    const icons = iconsOf(step);
    const w = Math.min(inner, 6 + ICON * icons.length);
    if (x && x + w > inner) {
      x = 0;
      row += 1;
    }
    const mark = {
      id: step.id, kind: 'capsule', column: 'search', inset: GAP + x, w, y: top + GAP + row * (ROW + GAP), h: ROW,
      members: [step.id], icons, failed: failedOf(step), step
    };
    x += w + GAP;
    return mark;
  });
  const h = (row + 1) * (ROW + GAP) + GAP;
  return [{ id: `c:${lane}`, kind: 'cluster', column: 'search', box: true, y: top, h, members: steps.map((step) => step.id) }, ...marks];
}

/** The lanes, top to bottom, with searches wrapped to `searchWidth`. */
function lanes(map, open, searchWidth) {
  const nodes = [];
  const edges = [];
  const headings = [];
  const join = (from, to, strong = false) => edges.push({ from, to, strong });
  let top = 0;

  for (const group of map.lines) {
    const content = top + (map.grouped ? HEADING : 0);
    const head = map.grouped ? group.id : 'q';
    const cited = group.steps.some((step) => citedIn(step.passages));
    if (map.grouped) {
      headings.push({ id: group.id, number: group.number, text: group.text, y: top });
      join('q', group.id, cited);
    }
    let y = content;
    for (const step of group.steps.filter((item) => item.passages.length)) {
      const opened = stack(step, y, open);
      const height = Math.max(PILL, opened.height);
      nodes.push({
        id: step.id, kind: 'step', column: 'search', y: y + (height - PILL) / 2, h: PILL, members: [step.id],
        icons: iconsOf(step), failed: failedOf(step), step
      }, ...opened.nodes);
      join(head, step.id, citedIn(step.passages) > 0);
      for (const item of opened.nodes.filter((node) => !node.box)) {
        join(step.id, item.id, !!item.cited);
        if (item.cited) join(item.id, 'r', true);
      }
      y += height + GAP;
    }
    const rest = group.steps.filter((item) => !item.passages.length);
    if (rest.length) {
      const marks = cluster(rest, group.id, y, searchWidth);
      nodes.push(...marks);
      join(head, marks[0].id);
      y += marks[0].h + GAP;
    }
    const height = Math.max(WIDTH.plan, y - GAP - content);
    if (map.grouped) {
      nodes.push({
        id: group.id, kind: 'plan', column: 'plan', y: content + (height - WIDTH.plan) / 2, h: WIDTH.plan,
        members: [group.id], number: group.number, text: group.text
      });
    }
    top = content + height + LANE;
  }

  return { nodes, edges, headings, height: Math.max(END_HEIGHT, top - LANE) };
}

/**
 * `map` is researchMap(run). `rtl` mirrors. `open`: ids of the works shown passage by passage.
 * `aspect`: width over height of the place it is shown in, which a wider picture fills.
 * @returns {{ width, height, nodes, edges, headings }}
 */
export function drawResearch(map, { rtl = false, open = new Set(), aspect = 0 } = {}) {
  // Across: the columns take what the place has to spare, so longer names cost no size
  const flat = map.grouped ? 0 : WIDTH.plan + GAPS[1];
  const base = 2 * WIDTH.end + WIDTH.plan + WIDTH.search + WIDTH.passage + GAPS.reduce((a, b) => a + b) - flat;
  const extra = Math.round(Math.min(MAX_EXTRA, Math.max(0, aspect * lanes(map, open, WIDTH.search).height - base)));
  const search = WIDTH.search + Math.round(extra * 0.45);
  const passage = WIDTH.passage + Math.round(extra * 0.45);
  const spare = Math.floor((base + extra - (base - WIDTH.search - WIDTH.passage) - search - passage) / 2);
  const { nodes, edges, headings, height } = lanes(map, open, search);
  const middle = (height - END_HEIGHT) / 2;
  nodes.push(
    { id: 'q', kind: 'question', column: 'start', y: middle, h: END_HEIGHT, members: ['q'] },
    { id: 'r', kind: 'report', column: 'finish', y: middle, h: END_HEIGHT, members: ['r'] }
  );

  const column = { start: { x: 0, w: WIDTH.end } };
  column.plan = { x: WIDTH.end + GAPS[0], w: WIDTH.plan };
  column.search = { x: column.plan.x + (map.grouped ? WIDTH.plan + GAPS[1] : 0) + spare, w: search };
  column.passage = { x: column.search.x + search + GAPS[2] + spare, w: passage };
  column.finish = { x: column.passage.x + passage + GAPS[3], w: WIDTH.end };
  const width = column.finish.x + WIDTH.end;

  for (const node of nodes) {
    const at = column[node.column];
    const inset = node.inset ?? 0;
    node.w ??= at.w - 2 * inset;
    node.x = at.x + inset;
    delete node.inset;
    delete node.column;
  }
  for (const heading of headings) {
    heading.x = column.plan.x;
    heading.w = column.finish.x - GAP - heading.x;
  }
  if (rtl) {
    for (const item of [...nodes, ...headings]) item.x = width - item.x - item.w;
  }

  const byId = new Map(nodes.map((node) => [node.id, node]));
  const anchor = (node) => node.y + (node.kind === 'question' || node.kind === 'report' ? END_ANCHOR : node.h / 2);
  for (const edge of edges) {
    const from = byId.get(edge.from);
    const to = byId.get(edge.to);
    const x1 = rtl ? from.x : from.x + from.w;
    const x2 = rtl ? to.x + to.w : to.x;
    const bend = (x1 + x2) / 2;
    edge.d = `M${x1} ${anchor(from)}C${bend} ${anchor(from)} ${bend} ${anchor(to)} ${x2} ${anchor(to)}`;
    edge.members = [from.members, to.members];
  }
  return { width, height, nodes, edges, headings };
}
