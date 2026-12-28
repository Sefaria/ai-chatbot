<script>
  import { tick, untrack } from 'svelte';
  import { _ } from '../i18n/index.js';
  import { leadModel, parsePlan, planText, splitStep } from '../lib/research.js';
  import ResearchChoice from './ResearchChoice.svelte';
  import ResearchIcon from './ResearchIcon.svelte';

  // `onStart(changes)` resolves to an error code, or null. `changes` is { plan, plan_report } of
  // an edited plan, and for a start on one's own account { provider, account } too; nothing when
  // there is neither. `wallet`: null unless that is offered, else { found, account }.
  let {
    run, total, sources = null, onSource, models = null, onModel, onStart, onCancel,
    wallet = null, onWalletLook, onConnect
  } = $props();
  let id = $props.id();
  let editId = `${id}-edit`;
  let reportId = `${id}-report`;
  let errorId = `${id}-edit-error`;

  let editing = $state(false);
  let draft = $state('');
  let reportDraft = $state('');
  let starting = $state(false);
  let error = $state('');
  let notice = $state('');
  let editButton = $state(null);
  // The steps whose questions are shown, by number: the first one to begin with
  let opened = $state({ 0: true });

  let steps = $derived(run.plan.map(splitStep));
  let foldable = $derived(steps.flatMap((step, index) => (step.points.length ? [index] : [])));
  let allOpen = $derived(foldable.every((index) => opened[index]));
  let report = $derived((run.planReport ?? '').split('\n').filter(Boolean));
  // A server with no such field would drop what is typed there
  let takesReport = $derived(run.planReport !== undefined);

  // "Auto" is no one account, so there is none to name
  let account = $derived(wallet?.account && wallet.account !== 'Auto' ? wallet.account : null);
  let offered = $derived(!!wallet);
  let accountNotice = $state('');

  $effect(() => {
    if (offered) untrack(() => onWalletLook());
  });

  // A limit that was passed is said as it is typed; an empty plan only once it is sent
  let passed = $derived.by(() => {
    const parsed = editing ? parsePlan(draft, reportDraft) : {};
    return parsed.error && parsed.error !== 'empty' ? parsed : null;
  });
  let failure = $derived(passed ?? (error ? { error } : null));
  let inReport = $derived(failure?.error === 'report');

  const ERRORS = {
    empty: 'assistant.research.edit.error.empty',
    many: 'assistant.research.edit.error.many',
    long: 'assistant.research.edit.error.long',
    report: 'assistant.research.edit.error.report',
    not_allowed_question: 'assistant.research.edit.error.blocked'
  };

  function toggleAll() {
    const next = !allOpen;
    for (const index of foldable) opened[index] = next;
  }

  function focusEnd(node) {
    node.focus();
    node.setSelectionRange(node.value.length, node.value.length);
  }

  function edit() {
    draft = planText(run.plan);
    reportDraft = run.planReport ?? '';
    error = '';
    editing = true;
  }

  async function discard() {
    editing = false;
    error = '';
    await tick();
    editButton?.focus();
  }

  function onKeydown(e) {
    if (e.key !== 'Escape') return;
    // Not the panel's Escape
    e.stopPropagation();
    discard();
  }

  /** The account's button: it names one, so it starts on that one, or asks for it first. */
  async function startOwn() {
    if (starting) return;
    accountNotice = '';
    const named = account;
    const now = await onConnect();
    if (!now) accountNotice = 'assistant.research.wallet.notconnected';
    else if (now === 'Auto') accountNotice = 'assistant.research.wallet.auto';
    // Connected just now, or changed: the person reads the name and presses again
    else if (named && now !== named) accountNotice = 'assistant.research.wallet.changed';
    else if (named) await start({ provider: 'wallet', account: named });
  }

  // aria-disabled, not disabled: focus stays on the button until the block goes
  async function start(own) {
    if (starting) return;
    let changes;
    if (editing) {
      const parsed = parsePlan(draft, reportDraft);
      error = parsed.error === 'empty' ? 'empty' : '';
      if (parsed.error) return;
      const { lines } = parsed;
      if (planText(lines) !== planText(run.plan) || (takesReport && parsed.report !== run.planReport)) {
        changes = { plan: lines, ...(takesReport && { plan_report: parsed.report }) };
      }
    }
    starting = true;
    notice = '';
    const code = await onStart(own ? { ...changes, ...own } : changes);
    starting = false;
    if (code === 'not_allowed_question') {
      if (!editing) edit();
      error = code;
    } else if (code === 'daily_limit') notice = 'assistant.research.limit.daily';
    else if (code === 'busy') notice = 'assistant.research.limit.busy';
    else if (code && code !== 'wrong_state') notice = 'assistant.research.unavailable';
  }
</script>

{#snippet problem()}
  <p id={errorId} class="research-error">
    <ResearchIcon name="info" />{$_(ERRORS[failure.error], { values: { step: failure.step, count: failure.count } })}
  </p>
{/snippet}

{#snippet title(step, index)}
  <span class="number" aria-hidden="true">{index + 1}</span><span class="title">{step.title}</span>
{/snippet}

<div class="research-plan">
  {#if editing}
    <div class="field">
      <label for={editId}>{$_('assistant.research.edit.label')}</label>
      <p id={`${editId}-help`} class="research-meta">{$_('assistant.research.edit.help')}</p>
      <textarea id={editId} dir="auto" rows="14" bind:value={draft} onkeydown={onKeydown} oninput={() => (error = '')}
        aria-invalid={!!failure && !inReport}
        aria-describedby={failure && !inReport ? `${errorId} ${editId}-help` : `${editId}-help`} use:focusEnd></textarea>
      {#if failure && !inReport}{@render problem()}{/if}
    </div>
    {#if takesReport}
      <div class="field">
        <label for={reportId}>{$_('assistant.research.plan.report')}</label>
        <p id={`${reportId}-help`} class="research-meta">{$_('assistant.research.edit.report.help')}</p>
        <textarea id={reportId} dir="auto" rows="6" bind:value={reportDraft} onkeydown={onKeydown}
          aria-invalid={inReport} aria-describedby={inReport ? `${errorId} ${reportId}-help` : `${reportId}-help`}></textarea>
        {#if inReport}{@render problem()}{/if}
      </div>
    {/if}
  {:else}
    <div class="outline">
      {#if foldable.length > 1}
        <button type="button" class="research-link all" onclick={toggleAll}>
          {$_(allOpen ? 'assistant.research.plan.close_all' : 'assistant.research.plan.open_all')}
        </button>
      {/if}
      <ol role="list" class="steps" dir="auto">
        {#each steps as step, index (index)}
          <li>
            {#if step.points.length}
              <button type="button" class="step" aria-expanded={!!opened[index]}
                aria-controls={opened[index] ? `${id}-step-${index}` : undefined} onclick={() => (opened[index] = !opened[index])}>
                {@render title(step, index)}<ResearchIcon name="down" size={16} />
              </button>
              {#if opened[index]}
                <ul id={`${id}-step-${index}`} class="points">
                  {#each step.points as point, at (at)}<li>{point}</li>{/each}
                </ul>
              {/if}
            {:else}
              <div class="step">{@render title(step, index)}</div>
            {/if}
          </li>
        {/each}
      </ol>
    </div>
    {#if report.length}
      <div class="field">
        <h4>{$_('assistant.research.plan.report')}</h4>
        <ul class="report-holds" dir="auto">{#each report as phrase, at (at)}<li>{phrase}</li>{/each}</ul>
      </div>
    {/if}
    <p class="research-meta">
      {$_(run.minutes[0] === run.minutes[1] ? 'assistant.research.plan.time.one' : 'assistant.research.plan.time', { values: { min: run.minutes[0], max: run.minutes[1] } })}
      {#if run.runsLeft === 1}{$_('assistant.research.plan.last')}{/if}
    </p>
  {/if}
  {#if (sources || models) && !editing}<ResearchChoice {sources} {models} lead={leadModel(run, models?.model)}
      refused={run.modelFallbackFrom} onChange={onSource} {onModel} />{/if}
  {#if notice}
    <p class="research-info"><ResearchIcon name="info" size={16} /><span>{$_(notice, { values: { total } })}</span></p>
  {/if}
  <div class="research-actions">
    <button type="button" class="research-btn primary" aria-disabled={starting || undefined} onclick={() => start()}>
      {$_(editing ? 'assistant.research.edit.start' : 'assistant.research.plan.start')}
    </button>
    {#if editing}
      <button type="button" class="research-link" onclick={discard}>{$_('assistant.research.edit.discard')}</button>
    {:else}
      <button type="button" class="research-btn" bind:this={editButton} onclick={edit}>
        <ResearchIcon name="pencil" />{$_('assistant.research.plan.edit')}
      </button>
      <button type="button" class="research-link" onclick={onCancel}>{$_('assistant.research.plan.cancel')}</button>
    {/if}
  </div>
  {#if wallet?.found === false}
    <p class="research-meta">{$_('assistant.research.wallet.missing')}</p>
  {:else if wallet?.found}
    <div class="own">
      <button type="button" class="research-btn" aria-disabled={starting || undefined}
        aria-describedby={`${id}-terms`} onclick={startOwn}>
        {account ? $_('assistant.research.wallet.start', { values: { account } }) : $_('assistant.research.wallet.connect')}
      </button>
      <p class="research-meta" role="status">
        {accountNotice ? $_(accountNotice, { values: { account } }) : ''}
      </p>
      <p id={`${id}-terms`} class="research-meta">
        {#if account}{$_('assistant.research.wallet.pays', { values: { account } })}{/if}
        {$_('assistant.research.wallet.terms')}
      </p>
    </div>
  {/if}
</div>

<style>
  .research-plan { display: flex; flex-direction: column; gap: var(--spacing-large); }
  .own { display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  .own p:empty { display: none; }
  /* Start is the main thing here: a row of its own */
  .research-actions > .primary { flex: 1 0 100%; }
  .outline { display: flex; flex-direction: column; }
  .outline > .all { align-self: flex-end; padding-inline-end: 0; font-size: var(--lc-font-size-sm); }
  .steps { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  .step {
    display: flex; gap: var(--spacing-small); align-items: flex-start; width: 100%; min-height: var(--lc-send-size);
    box-sizing: border-box; padding: var(--spacing-xsmall) 0; line-height: 22px;
  }
  button.step {
    background: none; border: 0; border-radius: var(--lc-radius-sm); cursor: pointer; text-align: start;
    color: var(--text-primary); font-family: var(--lc-font); font-size: var(--lc-font-size);
  }
  @media (hover: hover) { button.step:hover { background: var(--surface-hover); } }
  .title { flex: 1; min-width: 0; font-weight: 600; }
  .step :global(svg) { margin-block-start: 3px; color: var(--text-secondary); transition: transform 0.15s ease; }
  .step[aria-expanded='true'] :global(svg) { transform: rotate(180deg); }
  .number {
    flex: none; display: grid; place-items: center; width: 22px; height: 22px; border-radius: var(--radius-full);
    background: var(--surface-highlighted); color: var(--action-primary); font-size: 12px; font-weight: 600; line-height: 1;
  }
  .points, .report-holds { margin: 0; line-height: 1.6; }
  /* The questions start where their title does: past the number */
  .points { padding-block-end: var(--spacing-small); padding-inline-start: calc(22px + var(--spacing-small) + 1em); }
  .points li + li, .report-holds li + li { margin-block-start: var(--spacing-2xsmall); }
  .report-holds { padding-inline-start: 1.25em; }
  .field { display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  h4, label { margin: 0; font-size: var(--lc-font-size); font-weight: 600; }
  textarea {
    box-sizing: border-box; width: 100%; padding: 10px 14px; resize: vertical;
    border: var(--border-width-thin) solid var(--border-strong); border-radius: var(--lc-radius-sm);
    background: var(--surface-page); color: var(--text-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size); line-height: 1.7;
  }
  textarea:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  textarea[aria-invalid='true'] { border-color: var(--feedback-error-border); }
  :global(.mode-fullscreen) textarea { font-size: 16px; }
  .research-error { display: flex; gap: 6px; align-items: center; margin: 0; color: var(--feedback-error-text); font-size: var(--lc-font-size-sm); }
  @media (prefers-reduced-motion: reduce) { .step :global(svg) { transition: none; } }
</style>
