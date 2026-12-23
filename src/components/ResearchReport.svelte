<script>
  import { onMount } from 'svelte';
  import { _, locale } from '../i18n/index.js';
  import { categoryOf, distinct, refLink } from '../lib/research.js';
  import ResearchIcon from './ResearchIcon.svelte';
  import ResearchSource from './ResearchSource.svelte';
  import ResearchSources from './ResearchSources.svelte';

  // The report, over the whole chat. Everything from the model is rendered as text.
  // `banner`: why the report is partial, or null. `date`: set when seen again, not watched.
  // `at`: where the reader was, given back through `onScroll`.
  let { report, banner = null, limitMinutes = 0, date = null, base = undefined, at = 0, onScroll, onClose } = $props();

  let lang = $derived(report.lang === 'he' ? 'he' : 'en');
  let titleId = $props.id();
  let scroller = $state(null);
  let current = $state('short');

  const dirOf = (text) => (/[\u0590-\u05FF]/.test(text) ? 'rtl' : 'ltr');

  function languageName(code) {
    try {
      return new Intl.DisplayNames([lang], { type: 'language' }).of(code);
    } catch {
      return code;
    }
  }

  // Headings follow the report's language, not the interface's
  const word = (key, values) => $_(`assistant.research.${key}`, { locale: lang, values });
  const formatDate = (value) =>
    new Date(value).toLocaleDateString(lang === 'he' ? 'he' : $locale, { month: 'short', day: 'numeric' });

  let sources = $derived(report.sources.map((source) => ({ ...source, href: refLink(source.ref, report.sources, lang, base).href })));
  const sourceOf = (ref) => sources.find((source) => source.ref === ref)
    ?? { ref, he: '', category: '', href: refLink(ref, report.sources, lang, base).href };
  const detail = ({ version, language }) => (version ? `${version}, ${languageName(language)}` : '');

  let parts = $derived([
    ...(report.short_answer.length ? [['short', 'report.nav.short']] : []),
    ...(report.findings.length ? [['findings', 'report.findings']] : []),
    ['disagreements', 'report.disagreements'],
    ['sources', 'report.sources.title']
  ]);

  const PART_OFFSET = 16;
  const partOf = (name) => scroller.querySelector(`[data-part="${name}"]`);

  function goTo(name) {
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const heading = partOf(name).querySelector('h4');
    // Not scrollIntoView, which would also scroll the panel around it
    const top = scroller.scrollTop + partOf(name).getBoundingClientRect().top - scroller.getBoundingClientRect().top - PART_OFFSET;
    scroller.scrollTo({ top, behavior: reduced ? 'instant' : 'smooth' });
    heading.focus({ preventScroll: true });
  }

  function scrolled() {
    onScroll?.(scroller.scrollTop);
    const top = scroller.getBoundingClientRect().top + 60;
    const atEnd = scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
    const passed = parts.filter(([name]) => partOf(name).getBoundingClientRect().top <= top);
    current = (atEnd ? parts : passed).at(-1)?.[0] ?? parts[0][0];
  }

  function onKeydown(e) {
    if (e.key !== 'Escape') return;
    e.stopPropagation();
    onClose();
  }

  onMount(() => {
    scroller.scrollTop = at;
    scroller.querySelector('[data-research-heading]').focus({ preventScroll: true });
  });
</script>

{#snippet refs(names = [])}
  {#if names.length}
    <span class="refs">{#each distinct(names.map(sourceOf), lang) as source (source.ref)}<ResearchSource {source} {lang} />{/each}</span>
  {/if}
{/snippet}

{#snippet entry(item)}
  {#if item.kind === 'quote'}
    {@const source = sourceOf(item.ref)}
    {@const category = categoryOf(source.category)}
    <figure>
      <figcaption>
        <ResearchSource {source} {lang} />
        {#if category.key !== 'other'}<span class="research-meta">{word(`category.${category.key}`)}</span>{/if}
      </figcaption>
      <blockquote lang={dirOf(item.text) === 'rtl' ? 'he' : 'en'} dir={dirOf(item.text)}>{item.text}</blockquote>
      {#if item.translation}
        <p><span dir="auto">“{item.translation}”</span>
          <span class="research-meta">{item.translated_by === 'assistant' ? word('report.translation') : item.translated_by || word('report.translation.library')}</span></p>
      {/if}
    </figure>
  {:else}
    <div class="claim">
      {#if item.kind === 'synthesis'}<span class="research-meta">{word('report.synthesis')}</span>{/if}
      <p dir="auto">{item.text}</p>
      {@render refs(item.refs)}
    </div>
  {/if}
{/snippet}

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<div class="reader" role="region" aria-labelledby={titleId} onkeydown={onKeydown}>
  <nav {lang} dir={lang === 'he' ? 'rtl' : 'ltr'} aria-label={word('report.nav')}>
    {#each parts as [name, key] (name)}
      <button type="button" aria-current={current === name ? 'true' : undefined} onclick={() => goTo(name)}>{word(key)}</button>
    {/each}
  </nav>
  <div class="scroller" bind:this={scroller} onscroll={scrolled}>
    <article class="report research-text" {lang} dir={lang === 'he' ? 'rtl' : 'ltr'} aria-labelledby={titleId}>
      <header>
        <h3 id={titleId} tabindex="-1" data-research-heading dir="auto">{report.title}</h3>
        <p class="research-meta">
          {word('report.meta', { count: distinct(sources, lang).length, min: report.stats.minutes })}{#if date}{' · '}{word('report.date', { date: formatDate(date) })}{/if}
        </p>
      </header>
      {#if banner}
        <p class="research-info" lang={$locale} dir={$locale === 'he' ? 'rtl' : 'ltr'}>
          <ResearchIcon name="info" size={16} />
          {$_(`assistant.research.partial.${banner}`, { values: { max: limitMinutes } })}
        </p>
      {/if}

      {#if report.short_answer.length}
        <section class="short" data-part="short">
          <h4 class="sr-only" tabindex="-1">{word('report.short')}</h4>
          {#each report.short_answer as item, index (index)}{@render entry(item)}{/each}
        </section>
      {/if}

      {#if report.findings.length}
        <section data-part="findings">
          <h4 class="sr-only" tabindex="-1">{word('report.findings')}</h4>
          {#each report.findings as finding, index (index)}
            <h5 dir="auto">{finding.heading}</h5>
            {#each finding.items as item, i (i)}{@render entry(item)}{/each}
          {/each}
        </section>
      {/if}

      <section data-part="disagreements">
        <h4 tabindex="-1">{word('report.disagreements')}</h4>
        {#each report.disagreements as dispute, index (index)}
          <h5 dir="auto">{dispute.topic}</h5>
          <ul role="list">
            {#each dispute.positions as position, i (i)}
              <li class="claim"><strong dir="auto">{position.holder}</strong><p dir="auto">{position.text}</p>{@render refs(position.refs)}</li>
            {/each}
          </ul>
        {:else}
          <p>{word('report.nodispute')}</p>
        {/each}
      </section>

      <section>
        <h4>{word('report.notfound')}</h4>
        {#each report.not_found as line, index (index)}<p dir="auto">{line}</p>{:else}<p>{word('report.notfound.none')}</p>{/each}
        <p class="research-meta">{word('report.notfound.note')}</p>
      </section>

      <section data-part="sources">
        <h4 tabindex="-1">{word('report.sources.title')}</h4>
        <ResearchSources {sources} {lang} {detail} />
      </section>
    </article>
  </div>
</div>

<style>
  .reader {
    position: absolute; inset: 0; z-index: 2; display: flex; flex-direction: column;
    background: var(--surface-page); color: var(--text-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size); line-height: 1.6;
    animation: open 0.2s ease-out;
  }
  @keyframes open { from { opacity: 0; transform: translateY(8px); } }
  @media (prefers-reduced-motion: reduce) { .reader { animation: none; } }
  nav {
    flex: none; display: flex; gap: var(--spacing-xsmall); overflow-x: auto; scrollbar-width: none;
    padding: var(--spacing-small) var(--spacing-medium); border-block-end: var(--border-width-thin) solid var(--lc-border);
  }
  nav button {
    flex: none; min-height: 36px; padding: 0 10px; border: 0; border-radius: var(--radius-small); cursor: pointer;
    background: none; color: var(--text-secondary); font-family: var(--lc-font); font-size: var(--lc-font-size-sm); font-weight: 500;
  }
  nav button[aria-current] { background: var(--surface-highlighted); color: var(--action-primary); font-weight: 600; }
  nav button:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: calc(-1 * var(--border-width-thick)); }
  :global(.mode-fullscreen) nav button { min-height: 44px; }
  @media (hover: hover) { nav button:not([aria-current]):hover { background: var(--surface-hover); } }
  .scroller { flex: 1 1 0; min-height: 0; overflow-y: auto; overscroll-behavior: contain; }
  .report { max-width: 65ch; margin-inline: auto; padding: var(--spacing-2xlarge); display: flex; flex-direction: column; gap: var(--spacing-2xlarge); }
  .report > :global(*) { min-width: 0; margin: 0; }
  header { display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  section { display: flex; flex-direction: column; gap: var(--spacing-medium); }
  h3, h4, h5, p, figure, blockquote { margin: 0; }
  h3, h4, h5 { text-wrap: balance; }
  p { text-wrap: pretty; }
  h3 { font-size: calc(var(--lc-font-size-lg) * 1.3); line-height: 1.25; font-weight: 700; }
  h4 { font-size: calc(var(--lc-font-size-lg) * 1.1); line-height: 1.3; font-weight: 700; }
  h5 { font-size: var(--lc-font-size-lg); line-height: 1.35; font-weight: 600; }
  h3, h4 { outline: none; }
  h5:not(:first-of-type) { margin-block-start: var(--spacing-medium); }
  .short { padding: var(--spacing-large); border-radius: var(--radius-medium); background: var(--surface-highlighted); }
  .claim { display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  .refs { display: flex; flex-wrap: wrap; column-gap: var(--spacing-large); row-gap: var(--spacing-2xsmall); font-size: var(--lc-font-size-sm); }
  ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--spacing-large); }
  figure {
    display: flex; flex-direction: column; gap: var(--spacing-small); padding: var(--spacing-medium) var(--spacing-large);
    border: var(--border-width-thin) solid var(--border-focus); border-radius: var(--radius-medium);
  }
  figcaption { display: flex; align-items: baseline; justify-content: space-between; gap: var(--spacing-medium); font-size: var(--lc-font-size-sm); }
  blockquote { font-size: 1.25em; line-height: 1.6; }
  blockquote:lang(he) { font-family: var(--hebrew-serif-font-family, 'Taamey Frank', 'Frank Ruhl Libre', serif); }
  blockquote:lang(en) { font-family: var(--english-serif-font-family, Georgia, serif); font-size: 1.1em; }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
