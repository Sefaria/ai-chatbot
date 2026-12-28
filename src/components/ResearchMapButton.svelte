<script>
  import { _ } from '../i18n/index.js';
  import { distinct } from '../lib/research.js';
  import { researchMap } from '../lib/researchMap.js';
  import ResearchMapIcon from './ResearchMapIcon.svelte';

  // Opens the research map. With `run`: the chat card's "research completed" line.
  // Without: the button in the report.
  let { run = null, onclick } = $props();

  let values = $derived(run && {
    count: distinct(run.report.sources, run.report.lang).length,
    min: run.report.stats.minutes,
    // Not counted for a run from before its steps were recorded
    searches: researchMap(run).totals?.searches
  });
</script>

<button type="button" class:line={run} {onclick} data-research-map>
  <ResearchMapIcon name="map" size={16} />
  <span>
    {#if run}{$_(`assistant.research.map.completed${values.searches ? '' : '.short'}`, { values })}
    {:else}{$_('assistant.research.map.open')}{/if}
  </span>
</button>

<style>
  button {
    align-self: flex-start; display: inline-flex; align-items: center; gap: var(--spacing-small);
    min-height: 44px; padding: var(--spacing-xsmall) var(--spacing-medium); border-radius: var(--lc-radius-sm); cursor: pointer;
    background: var(--surface-page); color: var(--action-primary); border: var(--border-width-thin) solid var(--border-focus);
    font-family: var(--lc-font); font-size: var(--lc-font-size); font-weight: 600; line-height: 1.35; text-align: start;
  }
  /* On the card: a quiet line, so that "Read the report" stays the one button that leads */
  button.line {
    padding: 0; border: 0; background: none; color: var(--text-link); font-size: var(--lc-font-size-sm); font-weight: 400;
    text-decoration: underline; text-underline-offset: 3px;
  }
  button:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  @media (hover: hover) { button:not(.line):hover { background: var(--surface-hover); border-color: var(--action-primary); } }
</style>
