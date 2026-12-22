<script>
  import { _ } from '../i18n/index.js';
  import ResearchIcon from './ResearchIcon.svelte';

  // The composer's mode switch. `fixed`: a run is under way, so the mode can't change.
  let { on, unavailable = false, fixed = false, onToggle } = $props();
  let id = $props.id();
  let helpId = `${id}-help`;
</script>

<div class="research-chip-row">
  <button type="button" class="research-chip" class:on aria-pressed={on} aria-describedby={helpId}
    aria-disabled={unavailable || fixed || undefined}
    onclick={() => { if (!unavailable && !fixed) onToggle(!on); }}>
    <ResearchIcon name={on ? 'check' : 'search'} />
    <span>{$_('assistant.research.mode')}</span>
    {#if on && !fixed}<ResearchIcon name="x" />{/if}
  </button>
  {#if unavailable}
    <p id={helpId} class="research-help">{$_('assistant.research.unavailable')}</p>
  {:else}
    <p id={helpId} class={on && !fixed ? 'research-help' : 'sr-only'}>{$_('assistant.research.mode.help')}</p>
  {/if}
</div>

<style>
  .research-chip-row { grid-column: 1 / -1; grid-row: 2; display: flex; flex-direction: column; align-items: flex-start; gap: var(--spacing-small); }
  .research-chip {
    display: inline-flex; align-items: center; gap: 6px; min-height: 32px; padding: 4px 12px;
    background: var(--surface-page); color: var(--text-primary);
    border: var(--border-width-thin) solid var(--lc-border-strong); border-radius: 999px;
    font-family: var(--lc-font); font-size: var(--lc-font-size-sm); font-weight: 600; cursor: pointer;
  }
  .research-chip.on { background: var(--surface-selected); border-color: var(--border-strong); color: var(--action-primary); }
  .research-chip[aria-disabled='true'] { cursor: default; opacity: 0.6; }
  .research-chip:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  :global(.mode-fullscreen) .research-chip { min-height: 44px; }
  .research-help { margin: 0; font-family: var(--lc-font); font-size: var(--lc-font-size-sm); color: var(--text-secondary); }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
