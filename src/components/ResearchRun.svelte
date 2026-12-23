<script>
  import { _, locale } from '../i18n/index.js';
  import { clock, stepOf, viewOf } from '../lib/research.js';
  import Accordion from './Accordion.svelte';
  import ProgressTrail from './ProgressTrail.svelte';
  import ResearchIcon from './ResearchIcon.svelte';
  import ResearchPlan from './ResearchPlan.svelte';
  import ResearchReport from './ResearchReport.svelte';

  const LAST_STEPS = 4;
  const QUEUED_SLOW_MS = 120_000;

  // One research in the conversation, in whatever state it is. `item` is its row in the chat.
  let { item, research, onSendOrdinary } = $props();

  let entry = $derived(research.run(item.runId));
  let run = $derived(entry && !entry.gone ? entry.run : null);
  let view = $derived(run && viewOf(run));
  let kind = $derived(view?.kind);

  let allSteps = $state(false);
  let showPlan = $state(false);
  let showFound = $state(false);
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

  let dir = $derived($locale === 'he' ? 'rtl' : 'ltr');

  const REFUSED = {
    daily_limit: 'assistant.research.limit.daily',
    busy: 'assistant.research.limit.busy',
    not_allowed_question: 'assistant.research.refused.question'
  };
</script>

{#snippet note(text, values)}
  <p class="research-note"><ResearchIcon name="info" />{$_(text, { values })}</p>
{/snippet}

{#snippet heading(icon, key)}
  <h3 tabindex="-1" data-research-heading><ResearchIcon name={icon} size={16} />{$_(key)}</h3>
{/snippet}

{#snippet again(primary)}
  <button type="button" class="research-btn" class:primary onclick={() => research.again(run)}>
    {$_('assistant.research.again')}
  </button>
{/snippet}

{#snippet found()}
  <div class="research-actions">
    {#if run.report}
      <button type="button" class="research-btn primary" aria-expanded={showFound} onclick={() => (showFound = !showFound)}>
        {$_('assistant.research.partial.show')}
      </button>
    {/if}
    {@render again(!run.report)}
  </div>
  {#if run.report && showFound}
    <div class="lc-response-package research-run"><ResearchReport report={run.report} banner={view.banner} limitMinutes={run.minutes[1]} base={research.sefariaBase} /></div>
  {/if}
{/snippet}

{#if research.isPending(item.messageId)}
  <div class="research-run" aria-live="off">{@render heading('spinner', 'assistant.research.planning.title')}</div>
{:else if item.error}
  <div class="research-run">
    <h3 class="sr-only" tabindex="-1" data-research-heading>{$_('assistant.research.mode')}</h3>
    {@render note(REFUSED[item.error] ?? 'assistant.research.unavailable', { total: research.total })}
    <div class="research-actions">
      <button type="button" class="research-btn" onclick={() => { research.withdraw(item); onSendOrdinary(); }}>
        {$_('assistant.research.limit.ordinary')}
      </button>
    </div>
  </div>
{:else if run && kind !== 'cancelled'}
  <!-- aria-live off: the list is a log, and steps must not be read out one by one -->
  <div class="research-run" class:lc-response-package={kind === 'report'} aria-live="off">
    {#if kind === 'planning'}
      {@render heading('spinner', 'assistant.research.planning.title')}
    {:else if kind === 'question'}
      <h3 class="research-meta" tabindex="-1" data-research-heading>{$_('assistant.research.clarify.label')}</h3>
      <p dir="auto">{run.clarification}</p>
      {#if entry.error}{@render note(REFUSED[entry.error] ?? 'assistant.research.unavailable', { total: research.total })}{/if}
      <div class="research-actions">
        <button type="button" class="research-link" onclick={() => research.skip(run.id)}>{$_('assistant.research.clarify.skip')}</button>
      </div>
    {:else if kind === 'plan'}
      <ResearchPlan {run} total={research.total} onStart={(plan) => research.start(run.id, plan)}
        onCancel={() => research.stop(run.id)} />
    {:else if kind === 'queued'}
      {@render heading('history', 'assistant.research.queued.title')}
      {#if now - entry.queuedSince > QUEUED_SLOW_MS}<p class="research-meta">{$_('assistant.research.queued.slow')}</p>{/if}
      {#if entry.offline}{@render note('assistant.research.offline')}{/if}
      {@render note('assistant.research.leave')}
    {:else if kind === 'running' || kind === 'stopping'}
      {#if kind === 'running'}
        {@render heading('spinner', 'assistant.research.running.title')}
        <p class="research-meta">
          {$_('assistant.research.running.sources', { values: { count: run.sourcesRead } })}<br>
          <bdi aria-hidden="true">{$_('assistant.research.running.time', { values: { elapsed: clock(elapsed), max: run.minutes[1] } })}</bdi>
        </p>
      {:else}
        {@render heading('stop', 'assistant.research.stopping.title')}
        <p class="research-meta">{$_('assistant.research.stopping.body')}</p>
      {/if}
      <ProgressTrail entries={steps.slice(-LAST_STEPS)} {dir} icons />
      {#if kind === 'running'}
        {#if steps.length > LAST_STEPS}
          <Accordion title={$_('assistant.research.steps.all', { values: { count: steps.length } })}
            expanded={allSteps} onToggle={() => (allSteps = !allSteps)}>
            <ProgressTrail entries={steps} {dir} icons />
          </Accordion>
        {/if}
        <Accordion title={$_('assistant.research.plan.show')} expanded={showPlan} onToggle={() => (showPlan = !showPlan)}>
          <ol>{#each run.plan as line, index (index)}<li dir="auto">{line}</li>{/each}</ol>
        </Accordion>
        {#if entry.offline}{@render note('assistant.research.offline')}{/if}
        {@render note('assistant.research.leave')}
      {/if}
    {:else if kind === 'stopped'}
      {@render heading('stop', 'assistant.research.stopped.title')}
      <p class="research-meta">
        {run.report
          ? $_('assistant.research.stopped.body', { values: { count: run.sourcesRead } })
          : $_('assistant.research.stopped.none')}
      </p>
      {@render found()}
    {:else if kind === 'failed'}
      <div class="research-failed">{@render heading('info', 'assistant.research.failed.title')}</div>
      <p class="research-meta">
        {$_('assistant.research.failed.body')}
        <!-- The server counts a failed run only once it has read something -->
        {#if run.sourcesRead === 0}{$_('assistant.research.failed.notcounted')}{/if}
      </p>
      {@render found()}
    {:else if kind === 'expired'}
      <h3 tabindex="-1" data-research-heading>{$_('assistant.research.plan.title')}</h3>
      <ol>{#each run.plan as line, index (index)}<li dir="auto">{line}</li>{/each}</ol>
      {@render note('assistant.research.plan.expired')}
      <div class="research-actions">{@render again(true)}</div>
    {:else if kind === 'report' && run.report}
      <ResearchReport report={run.report} banner={view.banner} limitMinutes={run.minutes[1]} base={research.sefariaBase}
        date={entry.restored ? run.startedAt : null} />
    {/if}
  </div>
{/if}

<style>
  .research-run {
    align-self: stretch; display: flex; flex-direction: column; flex-shrink: 0; gap: var(--spacing-medium);
    min-width: 0; overflow-wrap: anywhere; color: var(--text-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size); line-height: 1.5;
  }
  .research-run ol { margin: 0; padding-inline-start: 20px; }
  .research-run :global(p) { margin: 0; }
  .research-run :global(h3) {
    display: flex; align-items: center; gap: var(--spacing-small); margin: 0;
    font-size: var(--lc-font-size-lg); font-weight: 600;
  }
  .research-run :global(h3.research-meta) { font-size: var(--lc-font-size-sm); font-weight: 400; }
  .research-failed { color: var(--feedback-error-text); }
  .research-run :global(.research-meta) { color: var(--text-secondary); font-size: var(--lc-font-size-sm); }
  .research-run :global(.research-note) {
    display: flex; align-items: flex-start; gap: var(--spacing-small);
    color: var(--text-secondary); font-size: var(--lc-font-size-sm);
  }
  .research-run :global(.research-note svg) { margin-top: 2px; }
  .research-run :global(a) { color: var(--text-link); }
  .research-run :global(a:hover) { color: var(--text-link-hover); }
  .research-run :global(.research-actions) { display: flex; flex-wrap: wrap; align-items: center; gap: var(--spacing-small); }
  .research-run :global(.research-btn) {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    min-height: var(--lc-send-size); padding: 8px 16px; border-radius: var(--lc-radius-sm); cursor: pointer;
    background: var(--surface-page); color: var(--text-primary);
    border: var(--border-width-thin) solid var(--lc-border-strong);
    font-family: var(--lc-font); font-size: var(--lc-font-size); font-weight: 600;
  }
  .research-run :global(.research-btn.primary) { background: var(--action-primary); border-color: var(--action-primary); color: var(--text-inverse); }
  .research-run :global(.research-btn.primary:hover:not(:disabled)) { background: var(--action-primary-hover); }
  .research-run :global(.research-btn[aria-disabled='true']) { opacity: 0.6; cursor: default; }
  .research-run :global(.research-link) {
    min-height: var(--lc-send-size); padding: 0 4px; background: none; border: 0; cursor: pointer;
    color: var(--text-link); text-decoration: underline; font-family: var(--lc-font); font-size: var(--lc-font-size);
  }
  .research-run :global(button:focus-visible), .research-run :global([data-research-heading]:focus-visible) {
    outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall);
  }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
