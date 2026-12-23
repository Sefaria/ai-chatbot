<script>
  import { onMount, tick, untrack } from 'svelte';
  import { _, locale } from '../i18n/index.js';
  import { labelOf, refLink } from '../lib/research.js';
  import { mapEdges, pathThrough, researchMap } from '../lib/researchMap.js';
  import ResearchDrawing from './ResearchDrawing.svelte';
  import ResearchMapIcon from './ResearchMapIcon.svelte';

  // How a research was done, over the chat: cards from the question to the report, or the same
  // as a list. All text of the run is rendered as text. `opener`: what gets focus back.
  // `onLink`: a click on a link, which opens the source beside the chat where the page can.
  let { run, base = undefined, opener = null, onClose, onLink } = $props();

  const SHOWN_STEPS = 8;
  const SHOWN_PASSAGES = 5;
  // Above these many searches, only the first plan line starts open
  const FOLD_PANEL = 8;
  const FOLD_COLUMNS = 20;
  const WIDE = '(min-width: 1000px)';

  let uid = $props.id();
  let dialog = $state(null);
  let board = $state(null);
  // The drawn map, its steps as cards, or the list
  const VIEWS = ['map', 'steps', 'list'];
  let view = $state(VIEWS[0]);
  let full = $state(false);
  let wide = $state(window.matchMedia(WIDE).matches);
  let folds = $state({});
  let more = $state({});
  let selected = $state(null);
  let wires = $state.raw([]);

  let lang = $derived($locale === 'he' ? 'he' : 'en');
  let model = $derived(researchMap(run));
  let columns = $derived(full && wide && view === 'steps');
  let edges = $derived(mapEdges(model));
  // The drawing, and the cards in columns: the chosen path stays strong and the rest faint
  let path = $derived((columns || view === 'map') && selected ? pathThrough(edges, selected) : null);
  let steps = $derived(model.lines.flatMap((group) => group.steps));
  let firstLine = $derived(model.lines.find((group) => group.steps.length));
  let middle = $derived(model.grouped ? model.lines.length : steps.length);
  let totals = $derived(model.totals
    ? ['searches', 'found', 'opened', 'cited'].filter((key) => model.totals[key] != null)
    : []);

  const t = (key, values) => $_(`assistant.research.map.${key}`, { values });
  const href = (ref) => refLink(ref, run.report?.sources, lang, base).href;
  const nameOf = (source) => labelOf(source, lang);
  const titled = (step) => (lang === 'he' && step.he) || step.title;
  const isOpen = (group) => folds[group.id] ?? (group === firstLine
    || (model.totals?.searches ?? 0) <= (columns ? FOLD_COLUMNS : FOLD_PANEL));
  const toolName = (tool) => t(`tool.${tool.engine === 'pageindex' ? 'pageindex' : tool.name}`);
  const toolIcon = (name) => (['meaning', 'topic', 'dictionary'].includes(name) ? name : 'words');
  const toolSays = (tool) => {
    if (tool.failed) return t(`failed.${['slow', 'no_key', 'refused'].includes(tool.failed) ? tool.failed : 'failed'}`);
    return tool.hits === undefined ? '' : t('results', { count: tool.hits });
  };
  const hitsOf = (step) => step.tools.reduce((sum, tool) => sum + (tool.hits ?? 0), 0);
  const byNames = (by, step) => by.map((name) => toolName(step.tools.find((tool) => tool.name === name) ?? { name })).join(', ');

  function stepTitle(step) {
    if (step.kind === 'search') return step.query;
    if (step.kind === 'links') return t('step.links', { ref: nameOf({ ref: step.title, he: step.he }) });
    if (step.kind === 'failed') return t('step.failed', { what: $_(`assistant.research.step.failed.${step.what}`) });
    if (['direct', 'unrecorded', 'opened'].includes(step.kind)) return t(`step.${step.kind}`);
    return titled(step);
  }

  /** What a browse or a link gave, when known. */
  function gave(step) {
    if (step.hits === undefined) return '';
    return step.kind === 'links' ? t('linked', { count: step.hits }) : t('sections', { count: step.hits });
  }

  const cardSteps = (group) => (more[group.id] ? group.steps : group.steps.slice(0, SHOWN_STEPS));

  // Every cited passage is shown, and uncited ones up to the cap
  function cardPassages(step) {
    if (more[step.id]) return step.passages;
    let room = SHOWN_PASSAGES - step.passages.filter((passage) => passage.cited).length;
    return step.passages.filter((passage) => passage.cited || room-- > 0);
  }

  function lineStats(group) {
    const searches = group.steps.filter((step) => step.kind === 'search' || step.kind === 'topic').length;
    const passages = group.steps.flatMap((step) => step.passages);
    return [
      searches && t('searches', { count: searches }),
      t('places', { count: passages.length }),
      t('ncited', { count: passages.filter((passage) => passage.cited).length })
    ].filter(Boolean);
  }

  // The chosen card's details
  let detail = $derived.by(() => {
    if (!selected) return null;
    if (selected === 'q') return { type: 'question' };
    if (selected === 'r') return { type: 'report' };
    for (const group of model.lines) {
      if (group.id === selected) return { type: 'line', group };
      for (const step of group.steps) {
        if (step.id === selected) return { type: 'step', step, group };
        const passage = step.passages.find((found) => found.id === selected);
        if (passage) return { type: 'passage', passage, step, group };
      }
    }
    return null;
  });

  const active = () => dialog.getRootNode().activeElement;
  const node = (id) => dialog.querySelector(`[data-node="${id}"]`);

  async function choose(id) {
    selected = id;
    await tick();
    // The drawing moves itself
    if (view === 'steps') node(id)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    dialog.querySelector('[data-sheet-title]')?.focus({ preventScroll: true });
  }

  async function unchoose() {
    const id = selected;
    selected = null;
    await tick();
    node(id)?.focus({ preventScroll: true });
  }

  function chooseLine(group) {
    const open = isOpen(group);
    // In columns the first press shows its path; in the panel it opens and closes
    if (columns && selected !== group.id) {
      folds[group.id] = true;
      choose(group.id);
    } else if (group.steps.length) {
      folds[group.id] = !open;
    } else {
      choose(group.id);
    }
  }

  function show(next) {
    view = next;
    selected = null;
  }

  async function toList() {
    show('list');
    await tick();
    dialog.querySelector('[data-view="list"]').focus();
  }

  // How the drawing words a step and a passage
  const names = {
    passage: (passage) => nameOf(passage),
    step: (step) => stepTitle(step),
    tools: (step) => step.tools.map((tool) => `, ${toolName(tool)}${toolSays(tool) ? `: ${toolSays(tool)}` : ''}`).join('')
  };

  /** The same dialog, over the chat or over the whole window. */
  async function setFull(next) {
    const held = active();
    full = next;
    dialog.close();
    if (next) dialog.showModal();
    else dialog.show();
    await tick();
    (held?.isConnected ? held : dialog.querySelector('[data-map-title]')).focus({ preventScroll: true });
  }

  // Escape: the details, then full screen, then the map. The panel passes one on from outside it.
  export function escape() {
    if (selected) unchoose();
    else if (full) setFull(false);
    else onClose();
  }

  function keydown(e) {
    if (e.key !== 'Escape') return;
    e.preventDefault();
    e.stopPropagation();
    escape();
  }

  function cancel(e) {
    e.preventDefault();
    escape();
  }

  function click(e) {
    if (!e.ctrlKey && !e.metaKey && !e.shiftKey) onLink?.(e);
  }

  /** One curve from a card's end to another's start, mirrored right to left. */
  function curve(from, to, origin, rtl, far) {
    const x1 = (rtl ? from.left : from.right) - origin.left;
    const x2 = (rtl ? to.right : to.left) - origin.left;
    // Near the top of a tall card, where its title is
    const y1 = from.top + Math.min(from.height, 56) / 2 - origin.top;
    const y2 = to.top + Math.min(to.height, 56) / 2 - origin.top;
    if (!far) return `M${x1} ${y1}C${(x1 + x2) / 2} ${y1} ${(x1 + x2) / 2} ${y2} ${x2} ${y2}`;
    // Across the empty columns first, then up to the report
    const gap = rtl ? -40 : 40;
    return `M${x1} ${y1}H${x2 - gap}C${x2 - gap / 2} ${y1} ${x2 - gap / 2} ${y2} ${x2} ${y2}`;
  }

  let frame = 0;
  // Every card is measured first and the lines written once, so layout is computed once
  function draw() {
    frame = 0;
    if (!board || !columns) {
      wires = [];
      return;
    }
    const origin = board.getBoundingClientRect();
    const rtl = lang === 'he';
    const boxes = new Map([...board.querySelectorAll('[data-node]')]
      .map((card) => [card.dataset.node, card.getBoundingClientRect()]));
    // A folded line leads straight to the report when something under it is cited
    const folded = model.grouped
      ? model.lines.filter((group) => !isOpen(group)
        && group.steps.some((step) => step.passages.some((passage) => passage.cited)))
        .map((group) => [group.id, 'r', true])
      : [];
    wires = [...edges, ...folded].flatMap(([a, b, strong]) => {
      const from = boxes.get(a);
      const to = boxes.get(b);
      if (!from || !to) return [];
      return [{ a, b, strong, d: curve(from, to, origin, rtl, b === 'r' && a.startsWith('l')) }];
    });
  }
  const redraw = () => { frame ||= requestAnimationFrame(draw); };

  function watchSize(element) {
    const observer = new ResizeObserver(redraw);
    observer.observe(element);
    return { destroy: () => observer.disconnect() };
  }

  $effect(() => {
    void [columns, lang, model, board];
    untrack(redraw);
  });

  onMount(() => {
    // What the map covers can't be reached meanwhile
    const covered = [...dialog.parentElement.children].filter((element) => element !== dialog && !element.inert);
    covered.forEach((element) => { element.inert = true; });
    dialog.show();
    dialog.querySelector('[data-map-title]').focus({ preventScroll: true });
    const query = window.matchMedia(WIDE);
    const resized = () => { wide = query.matches; };
    query.addEventListener('change', resized);
    return () => {
      query.removeEventListener('change', resized);
      cancelAnimationFrame(frame);
      covered.forEach((element) => { element.inert = false; });
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  });
</script>

{#snippet state(passage)}
  <span class="state"><ResearchMapIcon name={passage.cited ? 'cited' : 'notcited'} />{t(passage.cited ? 'cited' : 'notcited')}</span>
{/snippet}

{#snippet source(ref, he)}
  <a href={href(ref)} target="_blank" rel="noopener noreferrer"><bdi>{nameOf({ ref, he })}</bdi></a>
{/snippet}

{#snippet tools(step)}
  {#each step.tools as tool (tool.name)}
    <span class="tool" class:bad={tool.failed}>
      <ResearchMapIcon name={tool.failed ? 'failed' : toolIcon(tool.name)} />
      <span><bdi>{toolName(tool)}</bdi>{#if toolSays(tool)}: {toolSays(tool)}{/if}{#if tool.everywhere}, {t('everywhere')}{/if}</span>
    </span>
  {/each}
  {#if step.kind === 'browse' || step.kind === 'links'}
    {@const name = step.kind === 'links' ? 'links' : 'contents'}
    <span class="tool">
      <ResearchMapIcon {name} />
      <span>{t(`tool.${name}`)}{#if gave(step)}: {gave(step)}{/if}</span>
    </span>
  {/if}
{/snippet}

{#snippet held(step)}
  {#if step.heldTo}<span class="held">{t('in', { name: (lang === 'he' && step.heldTo.he) || step.heldTo.en })}</span>{/if}
{/snippet}

{#snippet nothing(step)}
  <!-- An old run did not say what led where, so nothing is said of it -->
  {#if model.recorded && !step.passages.length && step.kind !== 'failed'}
    <span class="tool"><ResearchMapIcon name="nothing" />{t('nothing')}</span>
  {/if}
{/snippet}

{#snippet card(id, kind, content, onclick = () => choose(id), expanded = selected === id)}
  <button type="button" class="card {kind}" class:selected={selected === id} class:faint={path && !path.has(id)}
    data-node={id} aria-expanded={expanded} {onclick}>
    {@render content()}
  </button>
{/snippet}

{#snippet stepItem(step)}
  <li class="step">
    {#snippet body()}
      <span class="title"><bdi>{stepTitle(step)}</bdi></span>
      <span class="facts">{@render tools(step)}{@render held(step)}{@render nothing(step)}</span>
      {#if columns && step.passages.length && hitsOf(step)}<span class="badge" aria-hidden="true">{hitsOf(step)}</span>{/if}
    {/snippet}
    {@render card(step.id, step.kind, body)}
    {#if step.passages.length}
      <div class="under">
        {#if !columns && hitsOf(step)}
          <p class="count">{t('results', { count: hitsOf(step) })}, {t('nopened', { count: step.passages.length })}</p>
        {/if}
        <ol class="passages">
          {#each cardPassages(step) as passage (passage.id)}
            <li>
              {#snippet line()}
                <ResearchMapIcon name={passage.cited ? 'cited' : 'notcited'} size={16} />
                <bdi class="name">{nameOf(passage)}</bdi><span class="state">{t(passage.cited ? 'cited' : 'notcited')}</span>
              {/snippet}
              {@render card(passage.id, passage.cited ? 'passage is-cited' : 'passage', line)}
            </li>
          {/each}
          {#if cardPassages(step).length < step.passages.length}
            <li><button type="button" class="more" onclick={() => (more[step.id] = true)}>
              {t('more.places', { count: step.passages.length - cardPassages(step).length })}
            </button></li>
          {/if}
        </ol>
      </div>
    {/if}
  </li>
{/snippet}

{#snippet stepItems(group)}
  {#each cardSteps(group) as step (step.id)}{@render stepItem(step)}{/each}
  {#if cardSteps(group).length < group.steps.length}
    <li class="step"><button type="button" class="more" onclick={() => (more[group.id] = true)}>
      {t('more.steps', { count: group.steps.length - cardSteps(group).length })}
    </button></li>
  {/if}
{/snippet}

{#snippet reportSays()}
  {#if model.recorded && model.cited != null}{t('report.cites', { cited: model.cited, opened: model.opened })}{/if}
{/snippet}

{#snippet listStep(step)}
  <li>
    <bdi>{stepTitle(step)}</bdi>
    <span class="facts">{@render tools(step)}{@render held(step)}{@render nothing(step)}</span>
    {#if step.passages.length}
      <ul>{#each step.passages as passage (passage.id)}<li>{@render source(passage.ref, passage.he)} {@render state(passage)}</li>{/each}</ul>
    {/if}
  </li>
{/snippet}

{#snippet asList()}
  <ol class="list">
    <li><strong>{t('question')}</strong> <p dir="auto">{model.question}</p></li>
    {#if !model.grouped && model.plan.length}
      <li><strong>{t('plan')}</strong><ol>{#each model.plan as line, index (index)}<li dir="auto">{line}</li>{/each}</ol></li>
    {/if}
    {#each model.lines as group (group.id)}
      {#if model.grouped}
        <li>
          <strong>{group.number ? t('line', { number: group.number }) : t('untied')}</strong>
          {#if group.text}<p dir="auto">{group.text}</p>{/if}
          {#if group.steps.length}<ol>{#each group.steps as step (step.id)}{@render listStep(step)}{/each}</ol>
          {:else}<p>{t('nosearch')}</p>{/if}
        </li>
      {:else}
        {#each group.steps as step (step.id)}{@render listStep(step)}{/each}
      {/if}
    {/each}
    <li><strong>{t('report')}</strong> <p>{@render reportSays()}</p></li>
  </ol>
{/snippet}

{#snippet asMap()}
  {#if columns}
    <div class="headings" aria-hidden="true">
      {#each ['question', 'plan', 'column.search', 'column.opened', 'report'] as key (key)}<span>{t(key)}</span>{/each}
    </div>
  {/if}
  <div class="board" bind:this={board} use:watchSize>
    {#if columns}
      <svg class="wires" aria-hidden="true">
        {#each wires as wire (`${wire.a} ${wire.b}`)}
          {@const on = path?.has(wire.a) && path.has(wire.b)}
          <path d={wire.d} class:strong={!path && wire.strong} class:chosen={on} class:faint={path && !on} />
        {/each}
      </svg>
    {/if}
    <ol class="map" style:--rows={Math.max(1, middle)}>
      <li class="question">
        {#snippet question()}<span class="label">{t('question')}</span><span class="clamp" dir="auto">{model.question}</span>{/snippet}
        {@render card('q', 'qn', question)}
      </li>
      {#if !model.grouped && model.plan.length}
        <li class="planlist">
          <div class="card">
            <span class="label">{t('plan')}</span>
            <ol>{#each model.plan as line, index (index)}<li dir="auto">{line}</li>{/each}</ol>
          </div>
        </li>
      {/if}
      {#each model.lines as group (group.id)}
        {#if model.grouped}
          <li class="group">
            {#snippet head()}
              <span class="number" aria-hidden="true">{group.number ?? '·'}</span>
              <span class="what">
                <span class="title" dir="auto">{group.text || t('untied')}</span>
                {#if group.steps.length}<span class="facts">{#each lineStats(group) as stat (stat)}<span>{stat}</span>{/each}</span>
                {:else}<span class="facts">{t('nosearch')}</span>{/if}
              </span>
              {#if group.steps.length}<span class="chevron" class:turned={isOpen(group)}><ResearchMapIcon name="down" size={18} /></span>{/if}
            {/snippet}
            {@render card(group.id, 'planline', head, () => chooseLine(group), group.steps.length ? isOpen(group) : selected === group.id)}
            {#if group.steps.length && isOpen(group)}
              <ol class="steps">{@render stepItems(group)}</ol>
            {/if}
          </li>
        {:else}
          {@render stepItems(group)}
        {/if}
      {/each}
      <li class="report">
        {#snippet report()}<span class="title">{t('report')}</span><span class="facts">{@render reportSays()}</span>{/snippet}
        {@render card('r', 'rn', report)}
      </li>
    </ol>
  </div>
{/snippet}

<!-- svelte-ignore a11y_no_noninteractive_element_interactions, a11y_click_events_have_key_events -->
<dialog class="mapview" class:full bind:this={dialog} aria-labelledby={`${uid}-title`} {lang}
  dir={lang === 'he' ? 'rtl' : 'ltr'} onkeydown={keydown} onclick={click} oncancel={cancel}>
  <header>
    <h3 id={`${uid}-title`} tabindex="-1" data-map-title>{t('open')}</h3>
    <button type="button" class="icon" aria-label={t(full ? 'exit' : 'full')} title={t(full ? 'exit' : 'full')} onclick={() => setFull(!full)}>
      <ResearchMapIcon name={full ? 'exit' : 'full'} size={18} />
    </button>
    <button type="button" class="icon" aria-label={t('close')} title={t('close')} onclick={onClose}>
      <ResearchMapIcon name="close" size={20} />
    </button>
  </header>
  <div class="switch" role="group" aria-label={t('view')}>
    {#each VIEWS as name (name)}
      <button type="button" data-view={name} aria-pressed={view === name} onclick={() => show(name)}>{t(`view.${name}`)}</button>
    {/each}
  </div>

  {#if view === 'map'}
    <ResearchDrawing {model} {lang} {names} {selected} {path} onChoose={choose} onList={toList} />
  {:else}
  <div class="scroller" class:columns>
    {#if !model.recorded}<p class="note">{t('old')}</p>{/if}
    {#if totals.length}
      <ul class="totals" role="list">
        {#each totals as key (key)}
          <li><strong>{model.totals[key]}</strong> <span>{t(`total.${key}`, { count: model.totals[key] })}</span></li>
        {/each}
      </ul>
    {/if}
    {#if view === 'list'}
      {@render asList()}
    {:else}
      <p class="key">
        <span><ResearchMapIcon name="cited" />{t('cited')}</span>
        <span><ResearchMapIcon name="notcited" />{t('notcited')}</span>
        {#if model.recorded}<span><ResearchMapIcon name="nothing" />{t('nothing')}</span>{/if}
      </p>
      {@render asMap()}
    {/if}
  </div>
  {/if}

  {#if detail}
    <section class="sheet" aria-labelledby={`${uid}-sheet`}>
      <!-- The title beside the button, not under it; a bdi inside, so its own direction never moves it -->
      <div class="sheet-head">
        <h4 id={`${uid}-sheet`} tabindex="-1" data-sheet-title>
          <bdi>
            {#if detail.type === 'question'}{t('question')}
            {:else if detail.type === 'report'}{run.report?.title ?? t('report')}
            {:else if detail.type === 'line'}{detail.group.number ? t('line', { number: detail.group.number }) : t('untied')}
            {:else if detail.type === 'step'}{stepTitle(detail.step)}
            {:else}{nameOf(detail.passage)}{/if}
          </bdi>
        </h4>
        <button type="button" class="icon" aria-label={t('close')} onclick={unchoose}><ResearchMapIcon name="close" size={18} /></button>
      </div>

      {#if detail.type === 'question'}
        <p dir="auto">{model.question}</p>
      {:else if detail.type === 'report'}
        <p>{@render reportSays()}</p>
      {:else if detail.type === 'line'}
        {#if detail.group.text}<p dir="auto">{detail.group.text}</p>{/if}
        <p class="facts">{#if detail.group.steps.length}{#each lineStats(detail.group) as stat (stat)}<span>{stat}</span>{/each}{:else}{t('nosearch')}{/if}</p>
      {:else if detail.type === 'step'}
        {@const step = detail.step}
        <p class="facts">{@render tools(step)}{@render held(step)}{@render nothing(step)}</p>
        {#if step.passages.length}<p>{t('places', { count: step.passages.length })}</p>{/if}
        {#if step.results.length}
          <p class="label">{t('results.title')}</p>
          <ul role="list">
            {#each step.results as result (result.ref)}
              <li>{@render source(result.ref, result.he)}
                {#if result.by?.length}<span class="muted">{byNames(result.by, step)}</span>{/if}</li>
            {/each}
          </ul>
        {/if}
      {:else}
        {@const passage = detail.passage}
        <p>{@render state(passage)}</p>
        {#if passage.from === null}
          <p>{t('direct')}</p>
        {:else if passage.from && detail.step.seq === passage.from.seq}
          <p>{t('from')}: <bdi>{stepTitle(detail.step)}</bdi>{#if passage.from.by?.length}{' '}<span class="muted">({byNames(passage.from.by, detail.step)})</span>{/if}</p>
        {/if}
        {#if detail.group.number}<p class="muted" dir="auto">{t('line', { number: detail.group.number })}: {detail.group.text}</p>{/if}
        <p><a href={href(passage.ref)} target="_blank" rel="noopener noreferrer">{t('sefaria')}</a></p>
      {/if}
    </section>
  {/if}
</dialog>

<style>
  .mapview {
    position: absolute; inset: 0; z-index: 3; display: flex; flex-direction: column; box-sizing: border-box;
    width: 100%; height: 100%; max-width: none; max-height: none; margin: 0; padding: 0; border: 0; overflow: hidden;
    background: var(--surface-page); color: var(--text-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size); line-height: 1.5; text-align: start;
  }
  .mapview.full { position: fixed; width: 100vw; height: 100dvh; }
  .mapview :is(p, ol, ul, h3, h4) { margin: 0; padding: 0; }
  .mapview ol, .mapview ul { list-style: none; }
  .mapview :is(button, a):focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  h3, h4 { outline: none; }

  header {
    display: flex; align-items: center; gap: var(--spacing-2xsmall);
    padding: var(--spacing-2xsmall) var(--spacing-2xsmall) 0; padding-inline-start: var(--spacing-medium);
  }
  h3 { flex: 1 1 0; min-width: 0; font-size: var(--lc-font-size-lg); line-height: 1.25; color: var(--module-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  button { font-family: var(--lc-font); font-size: var(--lc-font-size); color: inherit; cursor: pointer; }
  /* A row of its own: three tabs don't fit beside the name in the 300px panel */
  .switch {
    display: flex; flex: none; margin: var(--spacing-2xsmall) var(--spacing-small) var(--spacing-xsmall); padding: 3px;
    border-radius: var(--lc-radius-sm); background: var(--surface-highlighted); max-width: 360px;
  }
  .switch button {
    flex: 1 1 0; min-height: 38px; padding: 0 var(--spacing-xsmall); border: 0; border-radius: var(--lc-radius-sm);
    background: none; font-weight: 600; color: var(--action-primary);
  }
  .switch button[aria-pressed='true'] { background: var(--surface-page); box-shadow: 0 1px 2px rgb(0 0 0 / 0.2); }
  :global(.mode-fullscreen) .switch button { min-height: 44px; }
  .icon {
    display: inline-grid; place-items: center; flex: none; width: 44px; height: 44px; padding: 0; border: 0;
    border-radius: var(--lc-radius-sm); background: none; color: var(--action-primary);
  }

  .scroller {
    flex: 1 1 0; min-height: 0; overflow: auto; overscroll-behavior: contain;
    display: flex; flex-direction: column; gap: var(--spacing-medium); padding: var(--spacing-medium);
  }
  .scroller > * { flex: none; }
  .note { padding: var(--spacing-small) var(--spacing-medium); border-radius: var(--radius-medium); background: var(--surface-highlighted); }
  .totals { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: var(--spacing-xsmall); max-width: 560px; }
  .totals li {
    display: flex; flex-direction: column; align-items: center; padding: var(--spacing-xsmall) var(--spacing-2xsmall);
    border-radius: var(--radius-medium); background: var(--surface-highlighted); font-size: var(--lc-font-size-sm);
  }
  .totals strong { font-size: 1.6em; line-height: 1.15; color: var(--module-primary); font-variant-numeric: tabular-nums; }
  .key, .facts { display: flex; flex-wrap: wrap; gap: var(--spacing-2xsmall) var(--spacing-medium); color: var(--text-secondary); font-size: var(--lc-font-size-sm); }
  .key span, .tool, .state { display: inline-flex; align-items: center; gap: var(--spacing-xsmall); }
  .tool.bad { color: var(--feedback-error-text); }
  .label, .muted { color: var(--text-secondary); font-size: var(--lc-font-size-sm); }

  .board { position: relative; }
  .card {
    position: relative; display: block; box-sizing: border-box; width: 100%; min-width: 0; min-height: 44px;
    padding: var(--spacing-small) var(--spacing-medium); text-align: start; line-height: 1.45; overflow-wrap: anywhere;
    background: var(--surface-page); border: var(--border-width-thin) solid var(--border-focus); border-radius: var(--radius-medium);
  }
  .card > span { display: block; }
  .card > .facts { display: flex; margin-block-start: var(--spacing-xsmall); }
  button.card.selected { border-color: var(--action-primary); box-shadow: 0 0 0 var(--border-width-thick) var(--action-primary); }
  .title { font-weight: 600; line-height: 1.35; }
  .card.qn { background: var(--module-primary); border-color: var(--module-primary); color: var(--text-inverse); }
  .card.qn .label { color: inherit; }
  .card.qn > .clamp { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 4; line-clamp: 4; overflow: hidden; }
  .card.rn { background: var(--feedback-success-background); border-color: var(--feedback-success-border); color: var(--feedback-success-text); }
  .card.rn .facts { color: inherit; }
  .card.planline { display: flex; align-items: flex-start; gap: var(--spacing-small); }
  .card > .number {
    flex: none; display: grid; place-items: center; width: 24px; height: 24px; border-radius: var(--radius-full);
    background: var(--module-primary); color: var(--text-inverse); font-size: var(--lc-font-size-sm); font-weight: 600;
  }
  .card > .what { flex: 1; min-width: 0; }
  .what > span { display: block; }
  .what > .facts { display: flex; }
  .chevron.turned { transform: rotate(180deg); }
  .card.passage { display: flex; flex-wrap: wrap; align-items: center; gap: var(--spacing-2xsmall) var(--spacing-small); border-style: dashed; border-color: var(--text-muted); }
  .card.passage.is-cited { border-style: solid; border-color: var(--feedback-success-border); background: var(--feedback-success-background); }
  .card.passage > .name { flex: 1 1 10ch; min-width: 0; }
  .card.passage > :global(svg) { color: var(--icon-muted); }
  .card.passage.is-cited > :global(svg) { color: var(--feedback-success-text); }
  .card.passage > .state { display: inline-flex; margin-inline-start: auto; font-size: var(--lc-font-size-sm); white-space: nowrap; color: var(--text-secondary); }
  .card.passage.is-cited > .state { color: var(--feedback-success-text); }
  .card.failed { border-color: var(--feedback-error-border); }
  .planlist ol { list-style: decimal; padding-inline-start: 20px; }
  .count { color: var(--text-secondary); font-size: var(--lc-font-size-sm); padding-block-start: var(--spacing-xsmall); padding-inline-start: 30px; }
  .more {
    min-height: 44px; padding: 0 var(--spacing-small); border: 0; border-radius: var(--lc-radius-sm); background: none;
    color: var(--action-primary); text-decoration: underline;
  }

  /* Top to bottom: each card hangs from the one that led to it */
  .map { display: flex; flex-direction: column; gap: var(--spacing-large); }
  .map li { position: relative; min-width: 0; }
  .scroller:not(.columns) .map > li + li::before {
    content: ''; position: absolute; inset-block-start: calc(-1 * var(--spacing-large)); block-size: var(--spacing-large);
    inset-inline-start: 23px; border-inline-start: var(--border-width-thick) solid var(--core-navy-400);
  }
  .scroller:not(.columns) .map .steps { padding-inline-start: 40px; }
  .scroller:not(.columns) .map .passages { padding-inline-start: 30px; }
  .scroller:not(.columns) .map :is(.steps, .passages) > li { padding-block-start: var(--spacing-small); }
  .scroller:not(.columns) .map :is(.steps, .passages) > li::before {
    content: ''; position: absolute; inset-block-start: 0; block-size: 32px; inline-size: 14px; inset-inline-start: -18px;
    border-inline-start: var(--border-width-thick) solid var(--core-navy-400);
    border-block-end: var(--border-width-thick) solid var(--core-navy-400); border-end-start-radius: 10px;
  }
  .scroller:not(.columns) .map :is(.steps, .passages) > li:not(:last-child)::after {
    content: ''; position: absolute; inset-block: 0; inset-inline-start: -18px;
    border-inline-start: var(--border-width-thick) solid var(--core-navy-400);
  }

  /* Full screen: five columns, with lines drawn between the cards */
  .headings, .columns .map {
    display: grid; column-gap: 40px; min-width: 940px;
    grid-template-columns: minmax(110px, 148px) minmax(150px, 190px) minmax(230px, 1.35fr) minmax(200px, 1fr) minmax(110px, 148px);
  }
  .headings { color: var(--text-secondary); font-weight: 600; }
  .columns .map { row-gap: var(--spacing-xlarge); align-items: start; }
  .columns .map > .question { grid-column: 1; grid-row: 1 / span var(--rows); }
  .columns .map > .report { grid-column: 5; grid-row: 1 / span var(--rows); }
  .columns .map > .planlist { grid-column: 2; grid-row: 1 / span var(--rows); }
  .columns .map > .step { grid-column: 3 / 5; }
  .columns .map > .group { grid-column: 2 / 5; display: grid; grid-template-columns: subgrid; align-items: start; }
  .columns .group > .card { grid-column: 1; grid-row: 1; }
  .columns .steps { grid-column: 2 / 4; grid-row: 1; display: grid; grid-template-columns: subgrid; row-gap: var(--spacing-small); }
  .columns .step { display: grid; grid-template-columns: subgrid; align-items: start; }
  .columns .steps > .step { grid-column: 1 / 3; }
  .columns .step > .card, .columns .step > .more { grid-column: 1; }
  .columns .under { grid-column: 2; }
  .columns .passages { display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  .badge {
    position: absolute; inset-inline-end: -30px; inset-block-start: 18px; z-index: 1; padding: 0 6px;
    background: var(--surface-page); border: var(--border-width-thin) solid var(--border-focus); border-radius: var(--radius-full);
    color: var(--text-secondary); font-size: var(--lc-font-size-sm); font-variant-numeric: tabular-nums;
  }
  .wires { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; pointer-events: none; }
  .wires path { fill: none; stroke: var(--core-navy-300); stroke-width: 1.8; }
  .wires path.strong { stroke: var(--core-navy-500); stroke-width: 2.4; }
  .wires path.chosen { stroke: var(--action-primary); stroke-width: 3; }
  .wires path.faint, .card.faint { opacity: 0.3; }

  /* The list */
  .mapview .list { list-style: decimal; padding-inline-start: 24px; display: flex; flex-direction: column; gap: var(--spacing-medium); max-width: 80ch; overflow-wrap: anywhere; }
  .mapview .list ol { list-style: decimal; padding-inline-start: 20px; display: flex; flex-direction: column; gap: var(--spacing-small); }
  .mapview .list ul { list-style: disc; padding-inline-start: 18px; }
  .list .facts { display: flex; }
  .list a, .sheet a { color: var(--text-link); }

  .sheet {
    flex: 0 1 auto; max-height: 58%; overflow: auto; position: relative; display: flex; flex-direction: column; gap: var(--spacing-small);
    padding: var(--spacing-medium); overflow-wrap: anywhere;
    border-block-start: var(--border-width-thin) solid var(--border-focus); box-shadow: 0 -8px 20px rgb(0 0 0 / 0.12);
  }
  .sheet > * { flex: none; }
  .sheet-head { display: flex; align-items: center; gap: var(--spacing-small); }
  .sheet h4 { flex: 1; min-width: 0; font-size: var(--lc-font-size-lg); line-height: 1.35; }
  .sheet-head .icon { flex: none; align-self: flex-start; margin-block: calc(-1 * var(--spacing-xsmall)) 0; margin-inline-end: calc(-1 * var(--spacing-xsmall)); }
  .sheet li { padding-block: var(--spacing-xsmall); border-block-start: var(--border-width-thin) solid var(--border-default); }

  /* Forced colours drop backgrounds and shadows, and leave SVG strokes as they were */
  @media (forced-colors: active) {
    .switch button[aria-pressed='true'] { forced-color-adjust: none; background: Highlight; color: HighlightText; box-shadow: none; }
    button.card.selected { outline: var(--border-width-thick) solid Highlight; }
    .card > .number, .totals li { border: var(--border-width-thin) solid CanvasText; }
    .wires path, .wires path.strong { stroke: CanvasText; }
    .wires path.chosen { stroke: Highlight; }
  }
  @media (hover: hover) {
    button.card:hover { border-color: var(--action-primary); }
    .icon:hover { background: var(--surface-hover); }
  }
</style>
