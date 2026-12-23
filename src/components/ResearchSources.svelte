<script>
  import { _ } from '../i18n/index.js';
  import { groupSources, labelOf } from '../lib/research.js';
  import ResearchSource from './ResearchSource.svelte';

  // Sources under their category, in the colours Sefaria gives its categories.
  // `sources`: [{ ref, he, category, href }]. `cap`: how many a category shows before "more".
  // `detail(source)`: a line beside a source, or nothing. `numbers`: name -> its number in a report.
  let { sources, lang, cap = Infinity, detail = () => '', numbers = null } = $props();

  let open = $state({});
  let groups = $derived(groupSources(sources, lang));
</script>

<div class="sources">
  {#each groups as { category, items } (category.key)}
    {@const name = $_(`assistant.research.category.${category.key}`, { locale: lang })}
    {@const shown = open[category.key] ? items : items.slice(-cap)}
    <section aria-label={name}>
      <p class="category">
        <span class="mark" style:--mark={category.color}></span>{name}<span class="count">{items.length}</span>
      </p>
      <ul role="list">
        {#each shown as source (labelOf(source, lang))}
          <li>{#if numbers}<span class="number">{numbers.get(labelOf(source, lang))}</span>{/if}<ResearchSource {source} {lang} />{#if detail(source)}{' '}<span class="research-meta">{detail(source)}</span>{/if}</li>
        {/each}
      </ul>
      {#if shown.length < items.length}
        <button type="button" class="more" onclick={() => (open[category.key] = true)}>
          {$_('assistant.research.sources.more', { locale: lang, values: { count: items.length - shown.length } })}<span class="sr-only">, {name}</span>
        </button>
      {/if}
    </section>
  {/each}
</div>

<style>
  .sources { display: flex; flex-direction: column; gap: var(--spacing-medium); }
  .category { display: flex; align-items: center; gap: var(--spacing-small); margin: 0; font-size: var(--lc-font-size-sm); font-weight: 600; }
  .mark { flex: none; width: 10px; height: 10px; border-radius: 2px; background: var(--mark); }
  .count { margin-inline-start: auto; color: var(--text-muted); font-weight: 400; font-variant-numeric: tabular-nums; }
  ul { list-style: none; margin: var(--spacing-xsmall) 0 0; padding: 0; padding-inline-start: 18px; display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  .number { display: inline-block; min-width: 1.8em; color: var(--text-secondary); font-size: var(--lc-font-size-sm); font-variant-numeric: tabular-nums; }
  .more {
    min-height: 28px; margin-inline-start: 18px; padding: 0; background: none; border: 0; cursor: pointer;
    color: var(--text-secondary); font-family: var(--lc-font); font-size: var(--lc-font-size-sm); text-decoration: underline;
  }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
