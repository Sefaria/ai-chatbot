<script>
  import { _, locale } from '../i18n/index.js';
  import {
    clock, distinct, firstLine, modelName, readSoFar, stepOf, viewOf, WALLET_REASONS
  } from '../lib/research.js';
  import { hasMap } from '../lib/researchMap.js';
  import Accordion from './Accordion.svelte';
  import ProgressTrail from './ProgressTrail.svelte';
  import ReportActions from './ReportActions.svelte';
  import ResearchIcon from './ResearchIcon.svelte';
  import ResearchMapButton from './ResearchMapButton.svelte';
  import ResearchPlan from './ResearchPlan.svelte';
  import ResearchSources from './ResearchSources.svelte';

  const SHOWN_SOURCES = 3;
  const QUEUED_SLOW_MS = 120_000;

  // One research in the conversation, in whatever state it is. `item` is its row in the chat;
  // `onSend(text)` asks a question as if it had been typed.
  let { item, research, onSend } = $props();
  let id = $props.id();

  let entry = $derived(research.run(item.runId));
  let run = $derived(entry && !entry.gone ? entry.run : null);
  let view = $derived(run && viewOf(run));
  let kind = $derived(view?.kind);
  // A run on the person's own account, and what this page does for it
  let onWallet = $derived(run?.provider === 'wallet');
  let walletState = $derived(onWallet ? research.walletState(run.id) : null);
  let walletReason = $derived(run && WALLET_REASONS.includes(run.stopReason) ? run.stopReason : null);

  let allSteps = $state(false);
  let showPlan = $state(false);
  let now = $state(Date.now());

  $effect(() => {
    if (kind !== 'running' && kind !== 'queued') return;
    const timer = setInterval(() => (now = Date.now()), 1000);
    return () => clearInterval(timer);
  });

  let elapsed = $derived(run && run.elapsedSeconds + Math.max(0, Math.floor((now - entry.receivedAt) / 1000)));

  let steps = $derived((run?.events ?? []).flatMap((event, index, all) => {
    const step = stepOf(event, $locale === 'he');
    if (!step) return [];
    const text = $_(step.key, { values: step.values });
    let status = event.type === 'failed' ? 'error' : 'complete';
    if (index === all.length - 1 && status === 'complete') {
      status = kind === 'running' ? 'running' : kind === 'stopping' ? 'paused' : 'complete';
    }
    // A ref is linked inside the sentence, as the chat's own steps do it
    return [step.ref
      ? { id: event.seq, type: 'tool', description: text, status,
          toolInput: { reference: step.values.ref }, refData: { is_ref: true, ...step.ref } }
      : { id: event.seq, type: 'status', text, description: text, status }];
  }));

  let read = $derived(run && kind !== 'report' ? readSoFar(run, research.sefariaBase) : []);
  let share = $derived(run ? Math.min(100, (elapsed / (run.minutes[1] * 60)) * 100) : 0);
  let title = $derived(run?.report?.title || run?.title);
  let dir = $derived($locale === 'he' ? 'rtl' : 'ltr');

  const REFUSED = {
    daily_limit: 'assistant.research.limit.daily',
    busy: 'assistant.research.limit.busy',
    already_researched: 'assistant.research.once',
    not_allowed_question: 'assistant.research.refused.question'
  };
</script>

{#snippet info(text, values)}
  <p class="research-info"><ResearchIcon name="info" size={16} /><span>{$_(text, { values })}</span></p>
{/snippet}

<!-- A plan takes some seconds: what happens meanwhile, and the shape of what is coming -->
{#snippet planning()}
  <div class="research-run" aria-live="off">
    {@render busy('assistant.research.planning.title')}
    <p class="research-meta">{$_('assistant.research.planning.body')}</p>
    <div class="research-coming" aria-hidden="true">
      {#each [1, 2, 3] as number (number)}<span><i></i><b></b></span>{/each}
    </div>
    <p class="research-meta">{$_('assistant.research.planning.after')}</p>
  </div>
{/snippet}

<!-- The card's heading is the research's title; `state` says in words what it is doing -->
{#snippet heading(state, hidden = true)}
  <h3 tabindex="-1" data-research-heading dir="auto" aria-describedby={hidden ? undefined : `${id}-state`}>
    {#if title}{#if hidden}<span class="sr-only">{$_(state)}</span> {/if}{title}{:else}{$_(state)}{/if}
  </h3>
  {#if !hidden && title}<p id={`${id}-state`} class="research-state">{$_(state)}</p>{/if}
{/snippet}

{#snippet busy(key)}
  <h3 class="research-busy" tabindex="-1" data-research-heading><ResearchIcon name="spinner" size={16} />{$_(key)}</h3>
{/snippet}

<!-- What the page does for a run on the person's own account, and that it must stay open -->
{#snippet own()}
  {#if walletState === 'locked'}
    <p class="research-info"><ResearchIcon name="info" size={16} /><span>{$_('assistant.research.wallet.locked')}</span></p>
    <div class="research-actions">
      <button type="button" class="research-btn primary" onclick={() => research.unlockWallet(run.id)}>
        {$_('assistant.research.wallet.unlock')}
      </button>
    </div>
  {:else if walletState === 'answering'}
    <p class="research-meta">{$_('assistant.research.wallet.waiting', { values: { account: run.account } })}</p>
  {:else if walletState === 'elsewhere'}
    {@render info('assistant.research.wallet.elsewhere')}
  {:else if walletState === 'missing'}
    {@render info('assistant.research.wallet.away')}
  {/if}
  <p class="research-meta">{$_('assistant.research.wallet.keepopen')}</p>
{/snippet}

{#snippet again(primary)}
  <!-- Not in a chat that has had its research since -->
  {#if !research.researched}
    <button type="button" class="research-btn" class:primary onclick={() => research.again(run)}>
      {$_('assistant.research.again')}
    </button>
  {/if}
{/snippet}

{#snippet open(key)}
  <button type="button" class="research-btn primary" data-research-open={run.id} onclick={() => research.read(run.id)}>
    <ResearchIcon name="report" size={16} />{$_(key)}
  </button>
{/snippet}

{#snippet shelf()}
  {#if read.length}
    <div class="research-shelf"><ResearchSources sources={read} lang={$locale} cap={SHOWN_SOURCES} /></div>
  {/if}
{/snippet}

{#snippet plan()}
  <Accordion title={$_('assistant.research.plan.show')} expanded={showPlan} onToggle={() => (showPlan = !showPlan)}>
    <ol class="plan-lines">{#each run.plan as step, index (index)}<li dir="auto">{firstLine(step)}</li>{/each}</ol>
  </Accordion>
{/snippet}

{#if research.isPending(item.messageId)}
  {@render planning()}
{:else if item.error}
  <div class="research-run research-card">
    <h3 class="sr-only" tabindex="-1" data-research-heading>{$_('assistant.research.mode')}</h3>
    <p>{$_(REFUSED[item.error] ?? 'assistant.research.unavailable', { values: { total: research.total } })}</p>
    <div class="research-actions">
      {#if item.error === 'busy'}
        <button type="button" class="research-btn primary" onclick={() => onSend(research.withdraw(item, true))}>
          {$_('assistant.research.again')}
        </button>
      {/if}
      <button type="button" class="research-btn" class:primary={item.error !== 'busy'} onclick={() => onSend(research.withdraw(item))}>
        {$_('assistant.research.limit.ordinary')}
      </button>
    </div>
  </div>
{:else if run && kind === 'planning'}
  {@render planning()}
{:else if run && kind !== 'cancelled'}
  <!-- aria-live off: the list is a log, and steps must not be read out one by one -->
  <div class="research-run research-card" class:lc-response-package={kind === 'report'} aria-live="off">
    {#if kind === 'question'}
      <h3 class="research-meta" tabindex="-1" data-research-heading>{$_('assistant.research.clarify.label')}</h3>
      <p dir="auto">{run.clarification}</p>
      {#if entry.error}{@render info(REFUSED[entry.error] ?? 'assistant.research.unavailable', { total: research.total })}{/if}
      <div class="research-actions">
        <button type="button" class="research-link" onclick={() => research.skip(run.id)}>{$_('assistant.research.clarify.skip')}</button>
      </div>
    {:else if kind === 'plan'}
      {@render heading('assistant.research.plan.title')}
      <ResearchPlan {run} total={research.total} sources={research.sources} onSource={research.setSource}
        models={research.models} onModel={research.setModel} onStart={(changes) => research.start(run.id, changes)}
        onCancel={() => research.stop(run.id)} wallet={research.wallet} onWalletLook={research.lookForWallet}
        onConnect={research.connectWallet} />
    {:else if kind === 'queued'}
      {@render heading('assistant.research.queued.title', false)}
      {#if now - entry.queuedSince > QUEUED_SLOW_MS}<p class="research-meta">{$_('assistant.research.queued.slow')}</p>{/if}
      {#if entry.offline}{@render info('assistant.research.offline')}{/if}
      {#if onWallet}{@render own()}{:else}<p class="research-meta">{$_('assistant.research.leave')}</p>{/if}
    {:else if kind === 'running'}
      {@render heading('assistant.research.running.title')}
      <div class="research-time" aria-hidden="true">
        <bdi>{clock(elapsed)}</bdi><span>{$_(run.minutes[0] === run.minutes[1] ? 'assistant.research.running.usual.one' : 'assistant.research.running.usual',
          { values: { min: run.minutes[0], max: run.minutes[1] } })}</span>
        <span class="bar"><span style:inline-size={`${share}%`}></span></span>
      </div>
      {#if entry.offline}
        {@render info('assistant.research.offline')}
      {:else if steps.length}
        <div class="research-now"><ProgressTrail entries={steps.slice(-1)} {dir} icons /></div>
      {/if}
      {#if !read.length}<p class="research-meta">{$_('assistant.research.running.first')}</p>{/if}
      {@render shelf()}
      {#if steps.length > 1}
        <Accordion title={$_('assistant.research.steps.all', { values: { count: steps.length } })}
          expanded={allSteps} onToggle={() => (allSteps = !allSteps)}>
          <ProgressTrail entries={steps} {dir} icons />
        </Accordion>
      {/if}
      {@render plan()}
      {#if onWallet}{@render own()}{:else}<p class="research-meta">{$_('assistant.research.leave')}</p>{/if}
    {:else if kind === 'stopping'}
      {@render heading('assistant.research.stopping.title', false)}
      {@render shelf()}
    {:else if kind === 'stopped'}
      {@render heading('assistant.research.stopped.title', false)}
      <p>
        {run.report
          ? $_('assistant.research.stopped.body', { values: { count: run.sourcesRead } })
          : $_('assistant.research.stopped.none')}
      </p>
      <div class="research-actions">
        {#if run.report}{@render open('assistant.research.partial.show')}{/if}
        {@render again(!run.report)}
      </div>
    {:else if kind === 'failed'}
      <div class="research-failed">{@render heading('assistant.research.failed.title', false)}</div>
      <p>
        {$_(walletReason ? `assistant.research.wallet.failed.${walletReason}` : 'assistant.research.failed.body')}
        <!-- The server counts a failed run only once it has read something -->
        {#if run.sourcesRead === 0}{$_('assistant.research.failed.notcounted')}{/if}
      </p>
      <div class="research-actions">
        {#if run.report}{@render open('assistant.research.partial.show')}{/if}
        {@render again(!run.report)}
      </div>
    {:else if kind === 'expired'}
      {@render heading('assistant.research.plan.title')}
      <p>{$_('assistant.research.plan.expired')}</p>
      <div class="research-actions">{@render again(true)}</div>
    {:else if kind === 'report' && run.report}
      <h3 tabindex="-1" data-research-heading dir="auto">{title}</h3>
      {#if run.report.short_answer.length}
        <p class="research-answer" dir="auto">{run.report.short_answer.map((part) => part.text).join(' ')}</p>
      {/if}
      {#if hasMap(run)}
        <ResearchMapButton {run} onclick={(e) => research.showMap(run.id, e.currentTarget)} />
      {:else}
        <p class="research-meta">
          {$_('assistant.research.report.card', { values: { count: distinct(run.report.sources, run.report.lang).length, min: run.report.stats.minutes } })}
        </p>
      {/if}
      {#if run.model}
        <p class="research-meta">
          {$_(run.modelFallbackFrom ? 'assistant.research.report.model.instead' : 'assistant.research.report.model',
            { values: { model: modelName(run.model), from: run.modelFallbackFrom && modelName(run.modelFallbackFrom) } })}
        </p>
      {/if}
      {#if view.banner}{@render info(`assistant.research.partial.${view.banner}`)}{/if}
      <div class="research-actions">
        {@render open('assistant.research.report.open')}
        {#if view.banner}{@render again(false)}{/if}
      </div>
      <ReportActions report={run.report} runId={run.id} {research} banner={view.banner} lang={$locale} />
      <p class="research-meta">{$_('assistant.research.followup.cue')}</p>
    {/if}
  </div>
{/if}

<style>
  .research-run {
    align-self: stretch; display: flex; flex-direction: column; flex-shrink: 0; gap: var(--spacing-large);
    min-width: 0; overflow-wrap: anywhere; color: var(--text-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size); line-height: 1.5;
  }
  .research-card {
    padding: var(--spacing-large); background: var(--surface-page);
    border: var(--border-width-thin) solid var(--border-default); border-radius: var(--radius-large);
  }
  /* No balancing or pretty wrapping: lines are filled, or Hebrew leaves one side of the card empty */
  .research-run :global(p) { margin: 0; }
  h3 { margin: 0; font-size: var(--lc-font-size-lg); line-height: 1.35; font-weight: 600; outline: none; }
  h3.research-meta { font-weight: 400; }
  h3.research-busy { display: flex; align-items: center; gap: var(--spacing-small); font-size: var(--lc-font-size); font-weight: 400; }
  .research-state { margin-block-start: calc(-1 * var(--spacing-small)); font-weight: 500; }
  .research-failed { display: flex; flex-direction: column; gap: var(--spacing-large); }
  .research-failed .research-state { color: var(--feedback-error-text); }
  .research-run :global(.research-meta) { color: var(--text-secondary); font-size: var(--lc-font-size-sm); }
  .plan-lines { margin: 0; padding-inline-start: 20px; }
  .research-coming { display: flex; flex-direction: column; gap: var(--spacing-medium); }
  .research-coming span { display: flex; align-items: center; gap: var(--spacing-small); }
  .research-coming i, .research-coming b {
    display: block; block-size: 10px; border-radius: var(--radius-full); background: var(--surface-highlighted);
    animation: research-coming 1.8s ease-in-out infinite;
  }
  .research-coming i { flex: none; block-size: 22px; inline-size: 22px; }
  .research-coming b { inline-size: 75%; }
  .research-coming span:nth-child(2) b { inline-size: 60%; }
  .research-coming span:nth-child(3) b { inline-size: 68%; }
  @keyframes research-coming { 50% { opacity: 0.45; } }
  .research-time {
    display: grid; grid-template-columns: auto auto; justify-content: space-between; row-gap: var(--spacing-xsmall);
    color: var(--text-secondary); font-size: var(--lc-font-size-sm); font-variant-numeric: tabular-nums;
  }
  .bar { grid-column: 1 / -1; block-size: 4px; border-radius: 2px; background: var(--surface-highlighted); overflow: hidden; }
  .bar span { display: block; block-size: 100%; border-radius: 2px; background: var(--action-primary); transition: inline-size 1s linear; }
  .research-now :global(.progress-trail-entry) { font-size: var(--lc-font-size); color: var(--text-primary); }
  .research-now :global(.trail-ref-link) { font-size: inherit; font-weight: 400; }
  .research-shelf { border-block-start: var(--border-width-thin) solid var(--border-default); padding-block-start: var(--spacing-large); }
  .research-answer { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 6; line-clamp: 6; overflow: hidden; }
  .research-run :global(.research-actions) { display: flex; flex-wrap: wrap; align-items: center; gap: var(--spacing-small); }
  .research-run :global(.research-btn) {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    min-height: var(--lc-send-size); padding: 8px 18px; border-radius: var(--lc-radius-sm); cursor: pointer;
    background: var(--surface-page); color: var(--action-primary);
    border: var(--border-width-thin) solid var(--lc-border-strong);
    font-family: var(--lc-font); font-size: var(--lc-font-size); font-weight: 600;
    transition: background-color 0.15s ease;
  }
  .research-run :global(.research-btn.primary) { background: var(--action-primary); border-color: var(--action-primary); color: var(--text-inverse); }
  .research-run :global(.research-btn[aria-disabled='true']) { opacity: 0.6; cursor: default; }
  .research-run :global(.research-link) {
    min-height: var(--lc-send-size); padding: 0 var(--spacing-small); background: none; border: 0; cursor: pointer;
    color: var(--text-secondary); font-family: var(--lc-font); font-size: var(--lc-font-size); text-decoration: underline;
  }
  @media (hover: hover) {
    .research-run :global(.research-btn:not(.primary):hover) { background: var(--surface-hover); }
    .research-run :global(.research-btn.primary:hover) { background: var(--action-primary-hover); }
  }
  .research-run :global(button:focus-visible) {
    outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall);
  }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
  @media (prefers-reduced-motion: reduce) {
    .bar span { transition: none; }
    .research-coming i, .research-coming b { animation: none; }
  }
</style>
