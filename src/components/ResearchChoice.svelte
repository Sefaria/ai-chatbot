<script>
  import { _ } from '../i18n/index.js';
  import { isLastSearch } from '../lib/research.js';
  import Accordion from './Accordion.svelte';

  // Where research searches, kept for this person. `sources`: { name: on }.
  let { sources, onChange } = $props();

  let expanded = $state(false);
  let failed = $state(false);
  let names = $derived(Object.keys(sources));
  let on = $derived(names.filter((name) => sources[name]).length);

  async function change(event, name) {
    failed = !(await onChange(name, event.currentTarget.checked));
  }
</script>

<Accordion title={$_('assistant.research.choice.title', { values: { on, all: names.length } })} {expanded}
  onToggle={() => (expanded = !expanded)}>
  <fieldset>
    <legend class="research-meta">{$_('assistant.research.choice.help')}</legend>
    {#each names as name (name)}
      <label>
        <input type="checkbox" checked={sources[name]} disabled={isLastSearch(sources, name)} onchange={(event) => change(event, name)} />
        <span>{$_(`assistant.research.choice.${name}`)}<span class="research-meta">{$_(`assistant.research.choice.${name}.help`)}</span></span>
      </label>
    {/each}
    {#if failed}<p class="error" role="alert">{$_('assistant.research.choice.error')}</p>{/if}
  </fieldset>
</Accordion>

<style>
  fieldset { display: flex; flex-direction: column; gap: var(--spacing-small); margin: 0; padding: 0; border: 0; min-width: 0; }
  legend { padding: 0; margin-block-end: var(--spacing-small); }
  label { display: flex; gap: var(--spacing-small); align-items: flex-start; min-height: 24px; cursor: pointer; }
  label:has(:disabled) { cursor: default; }
  label > span { display: flex; flex-direction: column; }
  input { flex: none; width: 18px; height: 18px; margin: 2px 0 0; accent-color: var(--action-primary); }
  .error { margin: 0; color: var(--feedback-error-text); font-size: var(--lc-font-size-sm); }
</style>
