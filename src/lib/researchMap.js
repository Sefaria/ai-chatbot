/**
 * The research map: a run's plan, events and report as steps and the passages each opened.
 * Only what the events record is linked (server/research/trail.py); a run from before it
 * recorded that is laid out in the order of time.
 */
import { firstLine } from './research.js';

const STEPS = ['search', 'read', 'links', 'browse'];

/** Whether there is anything to draw. */
export const hasMap = (run) => !!run?.events?.some((event) => STEPS.includes(event.type));

// As the server compares refs (ledger.ref_key, trail._keys)
const refKey = (ref) => ref.replace(/–/g, '-').replace(/[_.:]/g, ' ').toLowerCase().split(/\s+/).filter(Boolean).join(' ');

/** The ref's key, or the key of each segment of a range. */
function keysOf(ref) {
  const span = ref.trim().match(/^(.*[ :.])(\d+)[-–](\d+)$/);
  if (!span) return [refKey(ref)];
  const count = Math.min(200, Math.max(0, span[3] - span[2] + 1));
  return Array.from({ length: count }, (_, i) => refKey(`${span[1]}${+span[2] + i}`));
}

// Without a number `whole` is a book, and a book is not every place in it
const within = (part, whole) => part.startsWith(`${whole} `) && /\d/.test(whole);

/** Whether the report cites this opened passage: itself, or a segment or range inside it. */
export function citedBy(ref, cited) {
  const passage = keysOf(ref);
  return cited.some((other) => keysOf(other).some((c) => passage.some((p) => c === p || within(c, p))));
}

const searchTools = (args) => (args.searches ?? []).map(({ name, engine, hits, failed, everywhere }) => ({
  name,
  ...(engine && { engine }),
  ...(hits !== undefined && { hits }),
  ...(failed && { failed }),
  ...(everywhere && { everywhere })
}));

/** Gives a ref with no Hebrew name the one its passage came with, when that very ref was opened. */
function hebrewNames(events) {
  const known = new Map(events.filter(({ type, args }) => type === 'read' && args?.he)
    .map(({ args }) => [refKey(args.ref), args.he]));
  return (ref, he) => he || known.get(refKey(ref));
}

function stepFrom({ seq, type, args }, named) {
  const step = { id: `s${seq}`, seq, kind: type, tools: [], results: [], passages: [] };
  step.results = (args.results ?? []).map((result) => {
    const he = named(result.ref, result.he);
    return he ? { ...result, he } : result;
  });
  if (type === 'search') {
    return { ...step, query: args.query, tools: searchTools(args), heldTo: args.in ?? null };
  }
  if (type === 'links') return { ...step, title: args.ref, he: named(args.ref, args.he), hits: args.hits, from: args.from };
  // A topic page is browsed too, and says so by its search
  if (args.searches) return { ...step, kind: 'topic', title: args.title, he: args.he, query: args.query, tools: searchTools(args) };
  return { ...step, title: args.title, he: args.he, hits: args.hits, from: args.from };
}

/** Plan line of a step, 0 for none. */
const lineOf = (args, plan) => (args.planLine >= 1 && args.planLine <= plan.length ? args.planLine : 0);

export function researchMap(run) {
  const events = [...run.events].sort((a, b) => a.seq - b.seq);
  // A plan line is a step's title; its questions are read on the plan
  const plan = (run.plan ?? []).map(firstLine);
  // An old run's events hold the query, or the ref, and nothing about what led to what
  const recorded = events.some(({ args = {} }) => args.searches || args.results || args.from !== undefined);
  const grouped = recorded && events.some(({ args = {} }) => lineOf(args, plan));
  const cited = run.report?.sources?.map((source) => source.ref) ?? null;

  const named = hebrewNames(events);

  const groups = new Map();
  const group = (number) => {
    const key = grouped ? number : 'all';
    if (!groups.has(key)) {
      const id = !grouped ? 'all' : `l${number}`;
      groups.set(key, { id, number: grouped && number ? number : null, text: grouped ? plan[number - 1] ?? '' : '', steps: [] });
    }
    return groups.get(key);
  };
  if (grouped) plan.forEach((_, index) => group(index + 1));

  const bySeq = new Map();
  const seen = new Set();
  // Passages that no recorded step gave share one card a line
  const blocks = new Map();
  let openedBlock = null;

  function block(kind, id, number) {
    if (!blocks.has(id)) {
      const step = { id, kind, seq: null, tools: [], results: [], passages: [] };
      blocks.set(id, step);
      group(number).steps.push(step);
    }
    return blocks.get(id);
  }

  for (const event of events) {
    const { seq, type, args = {} } = event;
    const number = lineOf(args, plan);
    if (type === 'read' && args.ref) {
      if (seen.has(refKey(args.ref))) continue;
      seen.add(refKey(args.ref));
      const passage = {
        id: `p${seq}`, seq, ref: args.ref, he: args.he ?? '', category: args.category ?? '',
        cited: cited && citedBy(args.ref, cited), from: args.from, line: number || null
      };
      let step = bySeq.get(args.from?.seq);
      if (!recorded) {
        // Reads that followed each other, as one card: after what, never because of what
        if (!openedBlock) {
          openedBlock = { id: `o${seq}`, kind: 'opened', seq, tools: [], results: [], passages: [] };
          group(0).steps.push(openedBlock);
        }
        step = openedBlock;
      } else {
        step ??= args.from === null ? block('direct', `d${number}`, number) : block('unrecorded', `u${number}`, number);
      }
      step.passages.push(passage);
      continue;
    }
    // A search that failed is already on its own card, with which of its tools did
    const failed = type === 'failed' && ['read', 'links', 'browse', ...(recorded ? [] : ['search'])].includes(args.type);
    if (!failed && !['search', 'links', 'browse'].includes(type)) continue;
    openedBlock = null;
    const step = failed
      ? { id: `s${seq}`, seq, kind: 'failed', what: args.type, tools: [], results: [], passages: [] }
      : stepFrom(event, named);
    bySeq.set(seq, step);
    group(number).steps.push(step);
  }

  // Steps with no plan line come after the lines
  const lines = [...groups.values()].sort((a, b) => (a.number ?? Infinity) - (b.number ?? Infinity));
  const steps = lines.flatMap((g) => g.steps);
  const passages = steps.flatMap((step) => step.passages);
  const searches = steps.filter((step) => step.kind === 'search' || step.kind === 'topic');
  const hits = searches.flatMap((step) => step.tools).filter((tool) => tool.hits !== undefined);
  const opened = passages.length;
  const citedCount = cited && passages.filter((passage) => passage.cited).length;

  return {
    recorded,
    grouped,
    plan,
    question: run.question,
    lines,
    opened,
    cited: citedCount,
    totals: recorded
      ? { searches: searches.length, found: hits.length ? hits.reduce((n, tool) => n + tool.hits, 0) : null, opened, cited: citedCount }
      : null
  };
}

/**
 * The lines of the map as [from, to, leads to something cited]. Question, plan lines, steps,
 * passages, report; a list without plan lines leaves those out.
 */
export function mapEdges(map) {
  const edges = [];
  for (const group of map.lines) {
    const head = map.grouped ? group.id : 'q';
    const any = (steps) => steps.some((step) => step.passages.some((passage) => passage.cited));
    if (map.grouped) edges.push(['q', head, any(group.steps)]);
    if (map.grouped && !group.steps.length) edges.push([head, 'r', false]);
    for (const step of group.steps) {
      edges.push([head, step.id, any([step])]);
      for (const passage of step.passages) {
        edges.push([step.id, passage.id, !!passage.cited]);
        if (passage.cited) edges.push([passage.id, 'r', true]);
      }
    }
  }
  return edges;
}

/** Everything that leads to a node, the node, and everything it leads to. */
export function pathThrough(edges, id) {
  const path = new Set([id]);
  for (const [near, far] of [[0, 1], [1, 0]]) {
    const queue = [id];
    const seen = new Set(queue);
    while (queue.length) {
      const at = queue.pop();
      for (const edge of edges) {
        if (edge[near] !== at || seen.has(edge[far])) continue;
        seen.add(edge[far]);
        path.add(edge[far]);
        queue.push(edge[far]);
      }
    }
  }
  return path;
}
