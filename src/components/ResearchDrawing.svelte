<script>
  import { tick, untrack } from 'svelte';
  import { _ } from '../i18n/index.js';
  import { END_ANCHOR, ICON, drawResearch, workOf } from '../lib/researchDrawing.js';
  import { exportFileName } from '../lib/researchExport.js';
  import ResearchMapIcon from './ResearchMapIcon.svelte';

  // The research as one drawn picture, moved and zoomed in its place. All text of the run is
  // rendered as text. `path`: the nodes of the chosen one's path, the rest faint. `names`: how
  // the map words a step and a passage. `onList`: to the list, for who can't see a picture.
  let { model, lang, names, selected = null, path = null, onChoose, onList } = $props();

  const PAD = 6;
  const MAX_FIT = 1.5;
  const MAX_ZOOM = 4;
  // About the width of one letter of the node labels, in the drawing's units
  const LETTER = 5.4;
  const ARROWS = { ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };

  let viewport = $state(null);
  let layer = $state(null);
  let size = $state({ width: 0, height: 0 });
  let view = $state({ k: 1, x: 0, y: 0 });
  // Once the person moves it, it is no longer fitted for them
  let moved = $state(false);
  let open = $state.raw(new Set());
  let aspect = $state(0);
  // While the picture is taken, nothing is chosen or faint
  let plain = $state(false);
  let saved = $state('');

  let rtl = $derived(lang === 'he');
  let drawing = $derived(drawResearch(model, { rtl, open, aspect }));
  let shown = $derived(plain ? null : path);

  const t = (key, values) => $_(`assistant.research.map.${key}`, { values });
  const lit = (members) => !shown || members.some((id) => shown.has(id));
  const dirOf = (text) => (/^[^A-Za-z\u0590-\u05ff]*[\u0590-\u05ff]/.test(text) ? 'rtl' : 'ltr');
  const short = (text, room) => {
    const fits = Math.max(2, Math.floor(room / LETTER));
    return text.length > fits ? `${text.slice(0, fits - 1).trimEnd()}…` : text;
  };
  // A text that starts at the interface's start, whatever its own direction
  const anchor = (text) => (dirOf(text) === (rtl ? 'rtl' : 'ltr') ? 'start' : 'end');
  const stateOf = (passage) => t(passage.cited ? 'cited' : 'notcited');

  /** A passage's name; inside its opened work only what the work's name doesn't say. */
  function passageName(node) {
    const name = names.passage(node.passage);
    const inside = drawing.nodes.some((box) => box.box && box.kind === 'group' && box.members.includes(node.id));
    return (inside && name.slice(workOf(name).length).replace(/^[\s,:]+/, '')) || name;
  }
  const workName = (node) => workOf(names.passage(node.passage));
  const badge = (node) => (node.citedCount && node.citedCount < node.count ? `${node.citedCount}/${node.count}` : `×${node.count}`);

  function label(node) {
    if (node.kind === 'question') return `${t('question')}: ${model.question}`;
    if (node.kind === 'report') return t('report');
    if (node.kind === 'plan') return `${t('line', { number: node.number })}: ${node.text}`;
    if (node.kind === 'passage') return `${names.passage(node.passage)}, ${stateOf(node.passage)}`;
    if (node.kind === 'group') return t('draw.group', { name: workName(node), count: node.count, cited: node.citedCount });
    return `${names.step(node.step)}${names.tools(node.step)}`;
  }

  function activate(node) {
    if (node.kind !== 'group') return onChoose(node.id);
    const next = new Set(open);
    if (!next.delete(node.id)) next.add(node.id);
    open = next;
  }

  // The fitted view

  function fitted() {
    const k = Math.min((size.width - 2 * PAD) / drawing.width, (size.height - 2 * PAD) / drawing.height, MAX_FIT);
    return { k: Math.max(k, 0.05), x: (size.width - drawing.width * k) / 2, y: (size.height - drawing.height * k) / 2 };
  }

  function fit() {
    moved = false;
    view = fitted();
  }

  function zoom(factor, x = size.width / 2, y = size.height / 2) {
    const k = Math.min(MAX_ZOOM, Math.max(fitted().k / 2, view.k * factor));
    view = { k, x: x - (x - view.x) * (k / view.k), y: y - (y - view.y) * (k / view.k) };
    moved = true;
  }

  function pan(dx, dy) {
    view = { k: view.k, x: view.x + dx, y: view.y + dy };
    moved = true;
  }

  /** Move as little as it takes for a node to be seen. The person didn't move it: a fitted
   * drawing is fitted again when its place changes, as when the details close. */
  function reveal(node) {
    const by = (start, length, room) => {
      if (start < PAD) return PAD - start;
      return start + length > room - PAD ? Math.min(room - PAD - start - length, 0) : 0;
    };
    const dx = by(view.x + node.x * view.k, node.w * view.k, size.width);
    const dy = by(view.y + node.y * view.k, node.h * view.k, size.height);
    if (!dx && !dy) return;
    const kept = moved;
    pan(dx, dy);
    moved = kept;
  }

  $effect(() => {
    void [drawing, size.width, size.height];
    untrack(() => {
      if (!size.width) return;
      // While a node's details take part of the place, the picture keeps its size and moves
      // only as far as it takes to show the node
      const node = selected && drawing.nodes.find((item) => item.id === selected);
      if (node) reveal(node);
      else if (!moved) view = fitted();
    });
  });

  // The details take part of the place: the picture is not laid out again for that
  $effect(() => {
    const next = size.height ? Math.round((size.width / size.height) * 10) / 10 : 0;
    if (!untrack(() => selected)) aspect = next;
  });

  // Fingers and mouse: one drags, two pinch

  const pointers = new Map();
  let travelled = 0;

  const at = (e) => {
    const box = viewport.getBoundingClientRect();
    return { x: e.clientX - box.left, y: e.clientY - box.top };
  };
  const spread = () => {
    const [a, b] = [...pointers.values()];
    return { distance: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  };

  function down(e) {
    if (e.button > 0) return;
    if (!pointers.size) travelled = 0;
    pointers.set(e.pointerId, at(e));
  }

  function move(e) {
    const from = pointers.get(e.pointerId);
    if (!from) return;
    // Released outside before the pointer was taken: no pointerup came here
    if (e.pointerType === 'mouse' && !e.buttons) return up(e);
    const to = at(e);
    if (pointers.size === 2) {
      const before = spread();
      pointers.set(e.pointerId, to);
      const after = spread();
      pan(after.x - before.x, after.y - before.y);
      if (before.distance) zoom(after.distance / before.distance, after.x, after.y);
      travelled = Infinity;
      return;
    }
    travelled += Math.hypot(to.x - from.x, to.y - from.y);
    pointers.set(e.pointerId, to);
    // A tap stays a tap: the pointer is taken only once it has clearly moved
    if (travelled > 6) {
      viewport.setPointerCapture(e.pointerId);
      pan(to.x - from.x, to.y - from.y);
    }
  }

  const up = (e) => pointers.delete(e.pointerId);

  /** The click that ends a drag opens nothing. */
  function clicked(e) {
    if (travelled > 6) e.stopPropagation();
    travelled = 0;
  }

  function keydown(e) {
    if (ARROWS[e.key]) pan(ARROWS[e.key][0] * 40, ARROWS[e.key][1] * 40);
    else if (e.key === '+' || e.key === '=') zoom(1.25);
    else if (e.key === '-') zoom(0.8);
    else if (e.key === '0') fit();
    else return;
    e.preventDefault();
  }

  function pressed(e, node) {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    e.preventDefault();
    activate(node);
  }

  function watch(element) {
    const observer = new ResizeObserver(() => {
      size = { width: element.clientWidth, height: element.clientHeight };
    });
    observer.observe(element);
    // Not passive: a pinch on a trackpad (a wheel with Ctrl) must not zoom the page
    const wheel = (e) => {
      e.preventDefault();
      const point = at(e);
      if (e.ctrlKey || e.metaKey) zoom(Math.exp(-e.deltaY / 200), point.x, point.y);
      else pan(-e.deltaX, -e.deltaY);
    };
    element.addEventListener('wheel', wheel, { passive: false });
    return {
      destroy() {
        observer.disconnect();
        element.removeEventListener('wheel', wheel);
      }
    };
  }

  // The picture to keep

  const SVG = 'http://www.w3.org/2000/svg';
  const KEPT = ['fill', 'stroke', 'stroke-width', 'stroke-dasharray', 'stroke-linecap', 'stroke-linejoin',
    'opacity', 'font-family', 'font-size', 'font-weight', 'color'];

  /** The drawing as a file of its own: styles written in, the question above it. */
  function standalone() {
    const margin = 16;
    const width = Math.ceil(drawing.width) + 2 * margin;
    const words = model.question.split(/\s+/);
    const fits = Math.floor((width - 2 * margin) / 6.6);
    const rows = words.reduce((all, word) => {
      if (all.length && `${all.at(-1)} ${word}`.length <= fits) all[all.length - 1] += ` ${word}`;
      else all.push(word);
      return all;
    }, []);
    if (rows.length > 3) rows.splice(2, rows.length, `${rows[2]}…`);
    const band = margin + rows.length * 18 + 8;
    const height = Math.ceil(drawing.height) + band + margin;
    const make = (name, attributes) => {
      const element = document.createElementNS(SVG, name);
      for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
      return element;
    };
    const style = getComputedStyle(viewport);
    const file = make('svg', { xmlns: SVG, width, height, viewBox: `0 0 ${width} ${height}` });
    file.append(make('rect', { width, height, fill: style.backgroundColor }));
    rows.forEach((row, index) => {
      const direction = dirOf(model.question);
      const line = make('text', {
        x: rtl ? width - margin : margin, y: margin + 12 + index * 18, direction,
        'text-anchor': anchor(model.question), fill: style.color, 'font-family': style.fontFamily,
        'font-size': 13, 'font-weight': 700
      });
      line.textContent = row;
      file.append(line);
    });
    const copy = layer.cloneNode(true);
    const originals = [layer, ...layer.querySelectorAll('*')];
    [copy, ...copy.querySelectorAll('*')].forEach((element, index) => {
      const own = getComputedStyle(originals[index]);
      element.setAttribute('style', KEPT.map((key) => `${key}:${own.getPropertyValue(key)}`).join(';'));
    });
    copy.setAttribute('transform', `translate(${margin} ${band})`);
    file.append(copy);
    return { file, width, height };
  }

  async function save() {
    saved = '';
    plain = true;
    await tick();
    try {
      const { file, width, height } = standalone();
      const image = new Image();
      await new Promise((resolve, reject) => {
        image.onload = resolve;
        image.onerror = reject;
        image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(new XMLSerializer().serializeToString(file))}`;
      });
      // Sharp, and still within what a canvas can hold
      const scale = Math.min(3, 6000 / Math.max(width, height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
      canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
      const url = URL.createObjectURL(blob);
      // Not added to the page, so the host's link handling never sees it
      const link = document.createElement('a');
      link.href = url;
      link.download = exportFileName(model.question, 'png');
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      saved = 'draw.saved';
    } catch {
      saved = 'draw.failed';
    } finally {
      plain = false;
    }
  }
</script>

{#snippet words(text, x, y, width, classes = '')}
  <!-- Its own box, so that a wide font can't run past the node -->
  <svg x={rtl ? x.rtl : x.ltr} {y} width={Math.max(0, width)} height="14" overflow="hidden">
    <text class={classes} x={rtl ? Math.max(0, width) : 0} y="10.5" direction={dirOf(text)} text-anchor={anchor(text)}>{short(text, width)}</text>
  </svg>
{/snippet}

{#snippet icon(name, x, y, side = 12)}
  <g transform={`translate(${x} ${y})`}><ResearchMapIcon {name} size={side} /></g>
{/snippet}

{#snippet shape(node)}
  {#if node.kind === 'question' || node.kind === 'report'}
    <circle class="disc" cx={node.w / 2} cy={END_ANCHOR} r="17" />
    {#if node.kind === 'report'}{@render icon('document', node.w / 2 - 9, END_ANCHOR - 9, 18)}
    {:else}<text class="mark" x={node.w / 2} y={END_ANCHOR + 6} text-anchor="middle">?</text>{/if}
    <text class="caption" x={node.w / 2} y="48" text-anchor="middle">{t(`draw.${node.kind}`)}</text>
  {:else if node.kind === 'plan'}
    <circle class="disc" cx={node.w / 2} cy={node.h / 2} r="12" />
    <text class="mark small" x={node.w / 2} y={node.h / 2 + 4} text-anchor="middle">{node.number}</text>
  {:else if node.kind === 'capsule'}
    <rect class="box" width={node.w} height={node.h} rx={node.h / 2} />
    {#each node.icons as name, index (index)}
      {@render icon(node.failed && index === node.icons.length - 1 ? 'failed' : name, 3.5 + index * ICON, 3.5, 11)}
    {/each}
  {:else if node.kind === 'step'}
    {@const icons = node.icons.length * ICON}
    <rect class="box" width={node.w} height={node.h} rx="8" />
    {#each node.icons as name, index (index)}
      {@render icon(name, rtl ? node.w - 16 - index * ICON : 5 + index * ICON, 4.5, 11)}
    {/each}
    {@render words(names.step(node.step), { ltr: 8 + icons, rtl: 5 }, 3, node.w - icons - 13)}
  {:else}
    {@const group = node.kind === 'group'}
    <rect class="box" width={node.w} height={node.h} rx="6" />
    {@render icon(node.cited ? 'cited' : 'notcited', rtl ? node.w - 15 : 4, 3.5, 11)}
    {#if group}
      {@render words(workName(node), { ltr: 18, rtl: 28 }, 2, node.w - 46)}
      <text class="count" x={rtl ? 6 : node.w - 6} y="12.5" text-anchor={rtl ? 'start' : 'end'} direction="ltr">{badge(node)}</text>
    {:else}
      {@render words(passageName(node), { ltr: 18, rtl: 4 }, 2, node.w - 22)}
    {/if}
  {/if}
{/snippet}

<figure class="drawn" aria-label={t('draw.figure')}>
  <button type="button" class="aslist" onclick={onList}>{t('draw.aslist')}</button>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions, a11y_click_events_have_key_events -->
  <div class="stage">
  <div class="viewport" role="group" tabindex="0" aria-label={t('draw.figure')} bind:this={viewport} use:watch
    onpointerdown={down} onpointermove={move} onpointerup={up} onpointercancel={up} onclickcapture={clicked} onkeydown={keydown}>
    <svg class="canvas" width="100%" height="100%">
      <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
        <g bind:this={layer}>
          {#each drawing.edges as edge (`${edge.from} ${edge.to}`)}
            {@const on = shown && lit(edge.members[0]) && lit(edge.members[1])}
            <path class="edge" d={edge.d} class:strong={!shown && edge.strong} class:chosen={on} class:faint={shown && !on} />
          {/each}
          {#each drawing.headings as heading (heading.id)}
            {@const text = `${heading.number ? `${heading.number}. ${heading.text}` : t('untied')}`}
            <g class:faint={!lit([heading.id])}>
              {@render words(text, { ltr: heading.x, rtl: heading.x }, heading.y, heading.w, 'heading')}
            </g>
          {/each}
          {#each drawing.nodes as node (node.id)}
            {#if node.kind === 'cluster'}
              <rect class="cluster" x={node.x} y={node.y} width={node.w} height={node.h} rx="12" class:faint={!lit(node.members)} />
            {:else}
              <g class="node {node.kind}" class:cited={node.cited === true} class:uncited={node.cited === false}
                class:bad={node.failed} class:faint={!lit(node.members)} class:selected={!plain && selected === node.id}
                transform={`translate(${node.x} ${node.y})`} role="button" tabindex="0" data-node={node.id} aria-label={label(node)}
                aria-expanded={node.kind === 'group' ? !!node.box : selected === node.id}
                onclick={(e) => { e.stopPropagation(); activate(node); }} onkeydown={(e) => pressed(e, node)}
                onfocus={(e) => e.currentTarget.matches(':focus-visible') && reveal(node)}>
                <title>{label(node)}</title>
                {@render shape(node)}
              </g>
            {/if}
          {/each}
        </g>
      </g>
    </svg>
  </div>
  <div class="tools">
    <button type="button" aria-label={t('draw.zoomin')} title={t('draw.zoomin')} onclick={() => zoom(1.4)}><ResearchMapIcon name="plus" size={18} /></button>
    <button type="button" aria-label={t('draw.zoomout')} title={t('draw.zoomout')} onclick={() => zoom(1 / 1.4)}><ResearchMapIcon name="minus" size={18} /></button>
    <button type="button" aria-label={t('draw.fit')} title={t('draw.fit')} onclick={fit}><ResearchMapIcon name="fit" size={18} /></button>
    <button type="button" aria-label={t('draw.save')} title={t('draw.save')} onclick={save}><ResearchMapIcon name="download" size={18} /></button>
  </div>
  </div>
  <p role="status">{saved ? t(saved) : ''}</p>
</figure>

<style>
  .drawn { position: relative; display: flex; flex: 1 1 0; flex-direction: column; min-height: 0; margin: 0; container-type: size; }
  /* The buttons stand beside the drawing and cover none of it; where the place is narrow or tall, under it */
  .stage { display: flex; flex: 1 1 0; min-height: 0; }
  .aslist {
    position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; padding: 0;
  }
  .aslist:focus-visible {
    z-index: 2; width: auto; height: auto; clip: auto; inset-block-start: var(--spacing-xsmall); inset-inline-start: var(--spacing-xsmall);
    padding: var(--spacing-small) var(--spacing-medium); background: var(--surface-page); border: var(--border-width-thin) solid var(--action-primary);
    border-radius: var(--lc-radius-sm); font-family: var(--lc-font); color: var(--action-primary); cursor: pointer;
  }
  /* Clipped, not hidden: focusing a node must never scroll the box under the drawing */
  .viewport { flex: 1 1 0; min-width: 0; min-height: 0; overflow: clip; touch-action: none; cursor: grab; background: var(--surface-page); color: var(--text-primary); font-family: var(--lc-font); user-select: none; }
  .viewport:active { cursor: grabbing; }
  .viewport:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: calc(-1 * var(--border-width-thick)); }
  .canvas { display: block; }
  text { font-size: 10px; fill: var(--text-primary); }
  text.heading { font-size: 11px; font-weight: 700; fill: var(--module-primary); }
  .caption { font-size: 10px; font-weight: 600; fill: var(--text-secondary); }
  .mark { font-size: 17px; font-weight: 700; fill: var(--text-inverse); }
  .mark.small { font-size: 12px; }
  .count { font-weight: 700; fill: var(--text-secondary); }
  .edge { fill: none; stroke: var(--core-navy-400); stroke-width: 1.3; }
  .edge.strong { stroke: var(--core-navy-600); stroke-width: 2.2; }
  .edge.chosen { stroke: var(--action-primary); stroke-width: 3; }
  .node { cursor: pointer; outline: none; }
  .box { fill: var(--surface-highlighted); stroke: var(--core-navy-500); stroke-width: 1.2; }
  .cluster { fill: none; stroke: var(--core-navy-400); stroke-width: 1; }
  .capsule .box { fill: var(--surface-page); }
  .disc { fill: var(--module-primary); stroke: var(--module-primary); stroke-width: 1.5; }
  .report .disc { fill: var(--feedback-success-background); stroke: var(--feedback-success-border); stroke-width: 2.5; }
  .report { color: var(--feedback-success-text); }
  .cited .box { fill: var(--feedback-success-background); stroke: var(--feedback-success-border); stroke-width: 2; }
  .cited { color: var(--feedback-success-text); }
  .uncited .box { fill: var(--surface-page); stroke: var(--text-muted); stroke-dasharray: 4 3; }
  .uncited { color: var(--text-muted); }
  .bad .box { stroke: var(--feedback-error-border); stroke-dasharray: 4 3; }
  .bad { color: var(--feedback-error-text); }
  .node.selected :is(.box, .disc), .node:focus-visible :is(.box, .disc) { stroke: var(--action-primary); stroke-width: 3; stroke-dasharray: none; }
  .faint { opacity: 0.25; }
  .tools { display: flex; flex: none; flex-direction: column; justify-content: flex-end; gap: var(--spacing-2xsmall); padding: var(--spacing-2xsmall); }
  .tools button {
    display: grid; place-items: center; width: 40px; height: 40px; padding: 0; cursor: pointer; color: var(--action-primary);
    background: var(--surface-page); border: var(--border-width-thin) solid var(--border-focus); border-radius: var(--lc-radius-sm);
  }
  :global(.mode-fullscreen) .tools button { width: 44px; height: 44px; }
  .tools button:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  /* A column would take a fifth of a narrow panel's width, or of a phone's */
  @container (max-width: 480px) or (max-aspect-ratio: 3/4) {
    .stage { flex-direction: column; }
    .tools { flex-direction: row; justify-content: flex-end; }
  }
  p[role='status'] { flex: none; margin: 0; text-align: end; font-family: var(--lc-font); font-size: var(--lc-font-size-sm); }
  p[role='status']:not(:empty) { padding: var(--spacing-xsmall) var(--spacing-small); background: var(--surface-highlighted); }
  /* Forced colours leave SVG fills and strokes as they were */
  @media (forced-colors: active) {
    .box, .disc, .cluster { fill: Canvas; stroke: CanvasText; }
    text, .mark, .count, .caption, text.heading { fill: CanvasText; }
    .node { color: CanvasText; }
    .edge, .edge.strong { stroke: CanvasText; }
    .edge.chosen, .node.selected :is(.box, .disc), .node:focus-visible :is(.box, .disc) { stroke: Highlight; }
  }
</style>
