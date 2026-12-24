<script>
  import { _ } from '../i18n/index.js';
  import ResearchIcon from './ResearchIcon.svelte';

  // The composer's mode switch and, when it can't be used, why, placed by the footer's grid.
  // `fixed`: a run is under way, so the mode can't change.
  let { on, unavailable = false, reason = 'assistant.research.unavailable', fixed = false, onToggle } = $props();
  let id = $props.id();
  let helpId = `${id}-help`;
  // The reason it can't be used is shown once it is pressed
  let asked = $state(false);
</script>

<button type="button" class="research-chip" class:on aria-pressed={on} class:unavailable aria-describedby={helpId}
  aria-disabled={unavailable || fixed || undefined}
  onclick={() => { if (unavailable) asked = !asked; else if (!fixed) onToggle(!on); }}>
  <ResearchIcon name={on ? 'check' : 'search'} size={16} />
  <span class="label">{$_('assistant.research.mode')}</span>
  {#if on && !fixed}<ResearchIcon name="x" />{/if}
</button>
{#if unavailable}
  <p id={helpId} class={asked ? 'research-help' : 'sr-only'}>{$_(reason)}</p>
{:else}
  <p id={helpId} class="sr-only">{$_('assistant.research.mode.help')}</p>
{/if}

<style>
  .research-chip {
    grid-column: 1; grid-row: 2; justify-self: start; align-self: center; position: relative;
    margin-block: var(--spacing-2xsmall) 9px; margin-inline-start: 9px;
    display: inline-flex; align-items: center; gap: 6px; min-height: 36px; padding: 0.4rem 0.8rem;
    background: none; color: var(--text-secondary);
    border: var(--border-width-thin) solid var(--icon-muted); border-radius: var(--radius-full);
    font-family: var(--lc-font); font-size: var(--lc-font-size); font-weight: 500; cursor: pointer;
    transition: background-color 0.15s ease;
    min-width: 0; max-width: calc(100% - 4px);
  }
  /* One line always. Were it ever cut, a screen reader still has the whole of it */
  .label { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .research-chip.on { background: var(--surface-highlighted); border-color: var(--action-primary); color: var(--action-primary); font-weight: 600; }
  .research-chip[aria-disabled='true'] { cursor: default; }
  .research-chip.unavailable { border-style: dashed; color: var(--text-muted); }
  @media (hover: hover) { .research-chip:not(.on, [aria-disabled='true']):hover { background: var(--surface-hover); } }
  @media (forced-colors: active) { .research-chip.on { border-color: Highlight; } }
  .research-chip:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  :global(.mode-fullscreen) .research-chip { min-height: 44px; }
  .research-help { grid-column: 1 / -1; grid-row: 3; margin: var(--spacing-small) 0 0; font-family: var(--lc-font); font-size: var(--lc-font-size-sm); color: var(--text-secondary); }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
