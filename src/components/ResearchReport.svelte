<script>
  import { onMount, tick } from 'svelte';
  import { _, locale } from '../i18n/index.js';
  import { PAGEINDEX_GUIDE, distinct, labelOf, numberSources, refLink } from '../lib/research.js';
  import { tooltip } from '../lib/tooltip.js';
  import ReportActions from './ReportActions.svelte';
  import ResearchIcon from './ResearchIcon.svelte';
  import ResearchMapButton from './ResearchMapButton.svelte';
  import ResearchSources from './ResearchSources.svelte';

  // The report, over the whole chat. Everything from the model is rendered as text.
  // `banner`: why the report is partial, or null. `date`: set when seen again, not watched.
  // `at`: where the reader was and what was open, given back through `onPlace`. `onLink`: a click on a link, which
  // opens the source beside the chat where the page can do that.
  // `onAsk`: on to the chat, to ask about the report. `onMap`: how it was researched, when there is a map.
  let { report, runId, research, banner = null, limitMinutes = 0, date = null, base = undefined, at = null, onPlace, onLink, onAsk, onMap = null } = $props();

  let lang = $derived(report.lang === 'he' ? 'he' : 'en');
  let titleId = $props.id();
  let scroller = $state(null);
  let current = $state('short');
  let place = 0;
  // svelte-ignore state_referenced_locally
  let open = $state({ notfound: false, sources: false, ...at?.open });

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

  let numbers = $derived(numberSources(report, sources, lang));

  let parts = $derived([
    ...(report.short_answer.length ? [['short', 'report.nav.short']] : []),
    ...(report.findings.length ? [['findings', 'report.findings']] : []),
    ['disagreements', 'report.nav.disagreements'],
    ['sources', 'report.sources.title']
  ]);

  const PART_OFFSET = 16;
  const partOf = (name) => scroller.querySelector(`[data-part="${name}"]`);

  async function goTo(name) {
    if (name in open) {
      open[name] = true;
      await tick();
    }
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const heading = partOf(name).querySelector('h4 button, h4');
    // Not scrollIntoView, which would also scroll the panel around it
    const top = scroller.scrollTop + partOf(name).getBoundingClientRect().top - scroller.getBoundingClientRect().top - PART_OFFSET;
    scroller.scrollTo({ top, behavior: reduced ? 'instant' : 'smooth' });
    heading.focus({ preventScroll: true });
  }

  function scrolled() {
    place = scroller.scrollTop;
    const top = scroller.getBoundingClientRect().top + 60;
    const atEnd = scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
    const passed = parts.filter(([name]) => partOf(name).getBoundingClientRect().top <= top);
    current = (atEnd ? parts : passed).at(-1)?.[0] ?? parts[0][0];
  }

  onMount(() => {
    scroller.scrollTop = at?.top ?? 0;
    scroller.querySelector('[data-research-heading]').focus({ preventScroll: true });
    const keep = onPlace; // while this report is still the open one
    return () => keep?.({ top: place, open: { ...open } });
  });
</script>

{#snippet cite(names = [])}
  {#each distinct(names.map(sourceOf), lang) as source (source.ref)}
    {@const name = labelOf(source, lang)}
    {@const number = numbers.get(name)}
    <a class="cite" href={source.href} target="_blank" rel="noopener noreferrer" use:tooltip={name}
      aria-label={word('report.cite', { number, name })}>{number}</a>
  {/each}
{/snippet}

{#snippet entry(item)}
  {#if item.kind === 'quote'}
    <blockquote>
      <p class="quoted" lang={dirOf(item.text) === 'rtl' ? 'he' : 'en'} dir={dirOf(item.text)}>{item.text}&nbsp;{@render cite([item.ref])}</p>
      {#if item.translation}
        <p><span dir="auto">“{item.translation}”</span>
          <span class="research-meta">{item.translated_by === 'assistant' ? word('report.translation') : item.translated_by || word('report.translation.library')}</span></p>
      {/if}
    </blockquote>
  {:else}
    <p dir="auto">{item.text}&nbsp;{@render cite(item.refs)}</p>
  {/if}
{/snippet}

{#snippet fold(name, title, content)}
  <section data-part={name} class="fold">
    <h4>
      <button type="button" aria-expanded={open[name]} onclick={() => (open[name] = !open[name])}>
        <span>{title}</span><ResearchIcon name="down" size={18} />
      </button>
    </h4>
    {#if open[name]}{@render content()}{/if}
  </section>
{/snippet}

{#snippet notFound()}
  {#each report.not_found as line, index (index)}<p dir="auto">{line}</p>{:else}<p>{word('report.notfound.none')}</p>{/each}
  <p class="research-meta">{word('report.notfound.note')}</p>
{/snippet}

{#snippet allSources()}
  <ResearchSources {sources} {lang} {detail} {numbers} />
{/snippet}

<div class="reader" role="region" aria-labelledby={titleId}>
  <nav {lang} dir={lang === 'he' ? 'rtl' : 'ltr'} aria-label={word('report.nav')}>
    {#each parts as [name, key] (name)}
      <button type="button" aria-current={current === name ? 'true' : undefined} onclick={() => goTo(name)}>{word(key)}</button>
    {/each}
  </nav>
  <!-- svelte-ignore a11y_click_events_have_key_events a11y_no_static_element_interactions -->
  <div class="scroller" bind:this={scroller} onscroll={scrolled} onclick={(e) => { if (!e.ctrlKey && !e.metaKey && !e.shiftKey) onLink?.(e); }}>
    <article class="report research-text" {lang} dir={lang === 'he' ? 'rtl' : 'ltr'} aria-labelledby={titleId}>
      <header>
        <h3 id={titleId} tabindex="-1" data-research-heading dir="auto">{report.title}</h3>
        <p class="research-meta">
          {word('report.meta', { count: distinct(sources, lang).length, min: report.stats.minutes })}{#if date}{' · '}{word('report.date', { date: formatDate(date) })}{/if}
        </p>
      </header>
      {#snippet mapButton()}<ResearchMapButton onclick={onMap} />{/snippet}
      <ReportActions {report} {runId} {research} {banner} {limitMinutes} {lang} end={onMap ? mapButton : null} />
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
              <li><strong dir="auto">{position.holder}</strong><p dir="auto">{position.text}&nbsp;{@render cite(position.refs)}</p></li>
            {/each}
          </ul>
        {:else}
          <p>{word('report.nodispute')}</p>
        {/each}
      </section>

      <div class="folds">
        {@render fold('notfound', word('report.notfound'), notFound)}
        {@render fold('sources', word('report.sources', { count: distinct(sources, lang).length }), allSources)}
      </div>
      <p class="research-meta">{word('report.method')}</p>
      {#if report.stats.pageindex}
        <p class="research-meta after">{word('report.pageindex')}
          <a href={PAGEINDEX_GUIDE} target="_blank" rel="noopener noreferrer" data-plain-link>{word('report.pageindex.link')}</a></p>
      {/if}
      <button type="button" class="ask" onclick={onAsk}><ResearchIcon name="chat" size={16} />{word('followup.ask')}</button>
    </article>
  </div>
</div>

<style>
  .reader {
    position: absolute; inset: 0; z-index: 2; display: flex; flex-direction: column;
    background: var(--surface-page); color: var(--text-primary);
    font-family: var(--lc-font); font-size: var(--lc-font-size); line-height: 1.6;
    animation: reader-open 0.2s ease-out;
  }
  @keyframes reader-open { from { opacity: 0; transform: translateY(8px); } }
  @media (prefers-reduced-motion: reduce) { .reader { animation: none; } }
  /* One wide control, not a row of loose words, so that it is seen before the text is */
  nav {
    flex: none; display: flex; gap: var(--spacing-xsmall); overflow-x: auto; scrollbar-width: none; container-type: inline-size;
    margin: var(--spacing-medium); padding: var(--spacing-xsmall); border-radius: var(--radius-medium); background: var(--surface-highlighted);
  }
  nav button {
    flex: 1 0 auto; min-height: 36px; padding: 0 var(--spacing-small); border: 0; border-radius: var(--radius-small); cursor: pointer;
    background: none; color: var(--action-primary); font-family: var(--lc-font); font-size: var(--lc-font-size); font-weight: 600;
    transition: background-color 0.15s ease;
  }
  nav button[aria-current] { background: var(--action-primary); color: var(--text-inverse); }
  nav button:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: calc(-1 * var(--border-width-thick)); }
  nav button[aria-current]:focus-visible { outline-color: var(--text-inverse); outline-offset: -4px; }
  :global(.mode-fullscreen) nav button { min-height: 44px; }
  @container (max-width: 340px) { nav button { font-size: var(--lc-font-size-sm); padding: 0 6px; } }
  @media (hover: hover) { nav button:not([aria-current]):hover { background: var(--core-navy-300); } }
  /* Positioned, so that what only screen readers hear stays inside it and can't stretch the panel */
  .scroller { position: relative; flex: 1 1 0; min-height: 0; overflow-y: auto; overscroll-behavior: contain; }
  .report { max-width: 65ch; margin-inline: auto; padding: var(--spacing-2xlarge); display: flex; flex-direction: column; gap: var(--spacing-2xlarge); }
  .report > :global(*) { min-width: 0; margin: 0; }
  .ask {
    align-self: flex-start; display: inline-flex; align-items: center; gap: 6px; min-height: var(--lc-send-size); padding: 8px 18px;
    border: 0; border-radius: var(--lc-radius-sm); background: var(--action-primary); color: var(--text-inverse);
    font-family: var(--lc-font); font-size: var(--lc-font-size); font-weight: 600; cursor: pointer;
  }
  .ask:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  @media (hover: hover) { .ask:hover { background: var(--action-primary-hover); } }
  /* Close under the line before it */
  .report > p.after { margin-block-start: calc(var(--spacing-small) - var(--spacing-2xlarge)); }
  header { display: flex; flex-direction: column; gap: var(--spacing-xsmall); }
  section { display: flex; flex-direction: column; gap: var(--spacing-medium); }
  h3, h4, h5, p, blockquote { margin: 0; }
  h3 { font-size: calc(var(--lc-font-size-lg) * 1.3); line-height: 1.25; font-weight: 700; }
  h4 { font-size: calc(var(--lc-font-size-lg) * 1.1); line-height: 1.3; font-weight: 700; }
  h5 { font-size: var(--lc-font-size-lg); line-height: 1.35; font-weight: 600; }
  h3, h4 { outline: none; }
  h5:not(:first-of-type) { margin-block-start: var(--spacing-medium); }
  .short { padding: var(--spacing-large); border-radius: var(--radius-medium); background: var(--surface-highlighted); }
  ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--spacing-large); }
  /* A quote is set in a little, the same on both sides; on a phone, where width is scarce, less */
  blockquote { display: flex; flex-direction: column; gap: var(--spacing-xsmall); padding-inline: var(--spacing-large); }
  :global(.mode-fullscreen) blockquote { padding-inline: var(--spacing-xsmall); }
  :global(.mode-fullscreen) .short { padding: var(--spacing-medium); }
  .quoted { font-size: 1.25em; line-height: 1.6; }
  .quoted:lang(he) { font-family: var(--hebrew-serif-font-family, 'Taamey Frank', 'Frank Ruhl Libre', serif); }
  .quoted:lang(en) { font-family: var(--english-serif-font-family, Georgia, serif); font-size: 1.1em; }
  .cite {
    display: inline-grid; place-items: center; box-sizing: border-box; min-width: 20px; height: 20px; padding: 0 5px; margin-inline-end: 2px;
    border-radius: var(--radius-full); background: var(--surface-highlighted); vertical-align: 1px;
    font-family: var(--lc-font); font-size: 11px; font-weight: 600; line-height: 1; text-decoration: none; font-variant-numeric: tabular-nums;
  }
  .short .cite { background: var(--surface-page); }
  :global(.mode-fullscreen) .cite { min-width: 28px; height: 28px; font-size: 13px; }
  .cite:focus-visible, h4 button:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  @media (hover: hover) { .cite:hover { background: var(--action-primary); color: var(--text-inverse); } }
  .folds { border-block: var(--border-width-thin) solid var(--border-default); }
  .fold { gap: 0; padding-block-end: 0; }
  .fold + .fold { border-block-start: var(--border-width-thin) solid var(--border-default); }
  .fold > :global(:not(h4)) { margin-block-end: var(--spacing-large); }
  h4 button {
    display: flex; align-items: center; justify-content: space-between; width: 100%; min-height: 48px; padding: 0;
    background: none; border: 0; cursor: pointer; color: inherit; font: inherit; text-align: start;
  }
  h4 button :global(svg) { transition: transform 0.15s ease; }
  h4 button[aria-expanded='true'] :global(svg) { transform: rotate(180deg); }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
