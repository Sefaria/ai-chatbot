<script>
  import { categoryOf, labelOf } from '../lib/research.js';

  // A link to one source, with its category's colour in front.
  let { source, lang, mark = true } = $props();
</script>

<span class="source">{#if mark}<span class="mark" style:--mark={categoryOf(source.category).color}></span>{/if}<a
  href={source.href} target="_blank" rel="noopener noreferrer"><bdi>{labelOf(source, lang)}</bdi></a></span>

<style>
  .source { display: inline-flex; align-items: baseline; gap: var(--spacing-small); min-width: 0; }
  .mark { flex: none; width: 10px; height: 10px; border-radius: 2px; background: var(--mark); }
</style>
