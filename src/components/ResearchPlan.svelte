<script>
  import { tick } from 'svelte';
  import { _ } from '../i18n/index.js';
  import { parsePlan } from '../lib/research.js';
  import ResearchChoice from './ResearchChoice.svelte';
  import ResearchIcon from './ResearchIcon.svelte';

  // `onStart(lines)` resolves to an error code, or null. `lines` is undefined when unchanged.
  let { run, total, sources = null, onSource, onStart, onCancel } = $props();
  let id = $props.id();
  let editId = `${id}-edit`;
  let errorId = `${id}-edit-error`;

  let editing = $state(false);
  let draft = $state('');
  let starting = $state(false);
  let error = $state('');
  let notice = $state('');
  let editButton = $state(null);

  const ERRORS = {
    empty: 'assistant.research.edit.error.empty',
    long: 'assistant.research.edit.error.long',
    not_allowed_question: 'assistant.research.edit.error.blocked'
  };

  function focusEnd(node) {
    node.focus();
    node.setSelectionRange(node.value.length, node.value.length);
  }

  function edit() {
    draft = run.plan.join('\n');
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

  // aria-disabled, not disabled: focus stays on the button until the block goes
  async function start() {
    if (starting) return;
    let lines;
    if (editing) {
      const parsed = parsePlan(draft);
      error = parsed.error ?? '';
      if (error) return;
      lines = parsed.lines;
    }
    starting = true;
    notice = '';
    const code = await onStart(lines);
    starting = false;
    if (code === 'not_allowed_question') {
      if (!editing) edit();
      error = code;
    } else if (code === 'daily_limit') notice = 'assistant.research.limit.daily';
    else if (code === 'busy') notice = 'assistant.research.limit.busy';
    else if (code && code !== 'wrong_state') notice = 'assistant.research.unavailable';
  }
</script>

<div class="research-plan">
  {#if editing}
    <label class="research-meta" for={editId}>{$_('assistant.research.edit.label')}</label>
    <textarea id={editId} dir="auto" rows="6" bind:value={draft} onkeydown={onKeydown}
      aria-invalid={!!error} aria-describedby={error ? errorId : undefined} use:focusEnd></textarea>
    {#if error}
      <p id={errorId} class="research-error"><ResearchIcon name="info" />{$_(ERRORS[error])}</p>
    {/if}
  {:else}
    <ol role="list" class="steps">
      {#each run.plan as line, index (index)}<li dir="auto"><span class="number" aria-hidden="true">{index + 1}</span><span>{line}</span></li>{/each}
    </ol>
    <p class="research-meta">
      {$_('assistant.research.plan.time', { values: { min: run.minutes[0], max: run.minutes[1] } })}
      {#if run.runsLeft === 1}{$_('assistant.research.plan.last')}{/if}
    </p>
  {/if}
  {#if sources && !editing}<ResearchChoice {sources} onChange={onSource} />{/if}
  {#if notice}
    <p class="research-info"><ResearchIcon name="info" size={16} /><span>{$_(notice, { values: { total } })}</span></p>
  {/if}
  <div class="research-actions">
    <button type="button" class="research-btn primary" aria-disabled={starting || undefined} onclick={start}>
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
</div>

<style>
  .research-plan { display: flex; flex-direction: column; gap: var(--spacing-large); }
  .steps { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--spacing-medium); }
  .steps li { display: flex; gap: var(--spacing-small); align-items: flex-start; }
  .number {
    flex: none; display: grid; place-items: center; width: 22px; height: 22px; border-radius: var(--radius-full);
    background: var(--surface-highlighted); color: var(--action-primary); font-size: 12px; font-weight: 600; line-height: 1;
  }
  label { margin-block-end: calc(-1 * var(--spacing-small)); }
  textarea {
    box-sizing: border-box; width: 100%; padding: 10px 14px; resize: vertical;
    border: var(--border-width-thin) solid var(--border-strong); border-radius: var(--lc-radius-sm);
    background: var(--surface-page); color: var(--text-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size); line-height: 1.7;
  }
  textarea:focus-visible { outline: var(--border-width-thin) solid var(--border-strong); outline-offset: 0; }
  textarea[aria-invalid='true'] { border-color: var(--feedback-error-border); }
  :global(.mode-fullscreen) textarea { font-size: 16px; }
  .research-error { display: flex; gap: 6px; align-items: center; margin: 0; color: var(--feedback-error-text); font-size: var(--lc-font-size-sm); }
</style>
