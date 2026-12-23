<script>
  import { _, locale } from '../i18n/index.js';
  import { refLink } from '../lib/research.js';
  import Accordion from './Accordion.svelte';
  import ResearchIcon from './ResearchIcon.svelte';

  // Everything from the model is rendered as text. `banner`: why the report is partial, or null.
  // `date`: set when seen again, not watched.
  let { report, banner = null, limitMinutes = 0, date = null, base = undefined } = $props();

  let sourcesOpen = $state(false);
  let lang = $derived(report.lang === 'he' ? 'he' : 'en');
  let titleId = $props.id();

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
</script>

{#snippet ref(name)}
  {@const link = refLink(name, report.sources, lang, base)}
  <a href={link.href} target="_blank" rel="noopener noreferrer"><bdi>{link.label}</bdi></a>
{/snippet}

{#snippet refs(names = [])}
  {#if names.length}
    <span class="report-refs">({#each names as name, index (index)}{#if index}; {/if}{@render ref(name)}{/each})</span>
  {/if}
{/snippet}

{#snippet entry(item)}
  {#if item.kind === 'quote'}
    <figure>
      <!-- The quote and its ref keep the quoted text's direction, under one rule -->
      <div class="report-quote" dir={dirOf(item.text)}>
        <blockquote lang={dirOf(item.text) === 'rtl' ? 'he' : 'en'}>{item.text}</blockquote>
        <figcaption>{@render ref(item.ref)}</figcaption>
      </div>
      {#if item.translation}
        <p><span dir="auto">“{item.translation}”</span>
          <span class="research-meta">{item.translated_by === 'assistant' ? word('report.translation') : item.translated_by || word('report.translation.library')}</span></p>
      {/if}
    </figure>
  {:else}
    <div>
      {#if item.kind === 'synthesis'}<span class="research-meta">{word('report.synthesis')}</span>{/if}
      <p><span dir="auto">{item.text}</span> {@render refs(item.refs)}</p>
    </div>
  {/if}
{/snippet}

{#if banner}
  <p class="report-banner">
    <ResearchIcon name="info" size={16} />
    {$_(`assistant.research.partial.${banner}`, { values: { max: limitMinutes } })}
  </p>
{/if}
<article class="report" {lang} dir={lang === 'he' ? 'rtl' : 'ltr'} aria-labelledby={titleId}>
  <header>
    <h3 id={titleId} tabindex="-1" data-research-heading dir="auto">{report.title}</h3>
    <p class="research-meta">
      {word('report.meta', { count: report.stats.sources, min: report.stats.minutes })}{#if date}{' · '}{word('report.date', { date: formatDate(date) })}{/if}
    </p>
  </header>

  {#if report.short_answer.length}
    <section>
      <h4>{word('report.short')}</h4>
      {#each report.short_answer as item, index (index)}{@render entry(item)}{/each}
    </section>
  {/if}

  {#if report.findings.length}
    <section>
      <h4>{word('report.findings')}</h4>
      {#each report.findings as finding, index (index)}
        <h5 dir="auto">{finding.heading}</h5>
        {#each finding.items as item, i (i)}{@render entry(item)}{/each}
      {/each}
    </section>
  {/if}

  <section>
    <h4>{word('report.disagreements')}</h4>
    {#each report.disagreements as dispute, index (index)}
      <h5 dir="auto">{dispute.topic}</h5>
      <ul>
        {#each dispute.positions as position, i (i)}
          <li><strong dir="auto">{position.holder}</strong>: <span dir="auto">{position.text}</span> {@render refs(position.refs)}</li>
        {/each}
      </ul>
    {:else}
      <p>{word('report.nodispute')}</p>
    {/each}
  </section>

  <section>
    <h4>{word('report.sources.title')}</h4>
    <Accordion title={word('report.sources', { count: report.sources.length })} expanded={sourcesOpen}
      onToggle={() => (sourcesOpen = !sourcesOpen)}>
      <ol>
        {#each report.sources as source, index (index)}
          <li>{@render ref(source.ref)} <span class="research-meta">{#if source.version}<bdi>{source.version}</bdi>, {/if}{languageName(source.language)}</span></li>
        {/each}
      </ol>
    </Accordion>
  </section>

  <section>
    <h4>{word('report.notfound')}</h4>
    <p class="research-meta">{word('report.notfound.note')}</p>
    {#if report.not_found.length}
      <ul>
        {#each report.not_found as line, index (index)}<li dir="auto">{line}</li>{/each}
      </ul>
    {:else}
      <p>{word('report.notfound.none')}</p>
    {/if}
  </section>
</article>

<style>
  .report, section, header, figure, div { display: flex; flex-direction: column; min-width: 0; margin: 0; }
  .report { gap: var(--spacing-xlarge); }
  header, figure { gap: var(--spacing-2xsmall); }
  section { gap: var(--spacing-small); }
  h4, h5 { margin: 0; font-size: var(--lc-font-size); font-weight: 600; }
  h5 { color: var(--text-secondary); }
  ul, ol { margin: 0; padding-inline-start: 20px; display: flex; flex-direction: column; gap: var(--spacing-2xsmall); }
  blockquote { margin: 0; }
  .report-quote {
    padding-inline-start: var(--spacing-small);
    border-inline-start: var(--border-width-thick) solid var(--border-default);
  }
  figcaption { font-size: var(--lc-font-size-sm); }
  .report-banner {
    display: flex; gap: var(--spacing-small); align-items: flex-start; margin: 0;
    padding: var(--spacing-small) var(--spacing-medium); border-radius: var(--radius-small);
    background: var(--feedback-info-background); color: var(--feedback-info-text);
  }
</style>
