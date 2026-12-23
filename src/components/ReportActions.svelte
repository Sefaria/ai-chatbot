<script>
  import { tick } from 'svelte';
  import { _ } from '../i18n/index.js';
  import { exportFileName, exportReport, exportSources, printablePage } from '../lib/researchExport.js';
  import { tooltip } from '../lib/tooltip.js';
  import ResearchIcon from './ResearchIcon.svelte';

  // What can be done with a report: make a source sheet, copy, download. Under the report's
  // title and on its card. `lang` words the buttons; what is taken away is in the report's own.
  // `end`: what stands at the end of the row, and under it where there is no room.
  let { report, runId, research, banner = null, limitMinutes = 0, lang, end = null } = $props();
  let id = $props.id();

  let menu = $state(null); // 'copy', 'download' or null
  let said = $state(null); // { key, failed }, or 'sheet' for what became of the sheet
  let openedTab = $state(false);
  let list = $state(null);
  const triggers = {};
  let printFrame = null;

  const word = (key, values) => $_(`assistant.research.${key}`, { locale: lang, values });
  const reportWord = (key, values) =>
    $_(`assistant.research.${key}`, { locale: report.lang === 'he' ? 'he' : 'en', values });
  let sheet = $derived(research.sheet(runId));
  let sheetName = $derived(word(sheet.url ? 'actions.sheet.open' : 'actions.sheet'));

  const MENUS = {
    copy: [['copy.report', 'report', () => copy('report')], ['copy.sources', 'list', () => copy('sources')]],
    download: [['download.pdf', 'report', print], ['download.md', 'report', downloadMarkdown]]
  };

  const exported = () => exportReport(report, { word: reportWord, banner, limitMinutes, base: research.sefariaBase });

  /** The clipboard as it was before its API: a selected field, and both forms set on the event. */
  function copyOldWay(html, text) {
    const field = document.createElement('textarea');
    field.value = text;
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;top:0;opacity:0';
    field.addEventListener('copy', (e) => {
      e.clipboardData.setData('text/html', html);
      e.clipboardData.setData('text/plain', text);
      e.preventDefault();
    });
    document.body.append(field);
    field.select();
    try {
      return document.execCommand('copy');
    } finally {
      field.remove();
    }
  }

  async function write(html, text) {
    try {
      const blob = (value, type) => new Blob([value], { type });
      // Asked for at once: a browser may refuse it after the click has passed
      await navigator.clipboard.write([new ClipboardItem({
        'text/html': blob(html, 'text/html'), 'text/plain': blob(text, 'text/plain')
      })]);
      return true;
    } catch {
      // Older, or not allowed here
    }
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return copyOldWay(html, text);
    }
  }

  async function copy(what) {
    const { html, text } = what === 'report' ? exported() : exportSources(report, { base: research.sefariaBase });
    const done = await write(html, text);
    // Gone if the report or card was closed while the clipboard was written
    triggers.copy?.focus({ preventScroll: true });
    said = done ? { key: `actions.copied.${what}` } : { key: 'actions.copy.failed', failed: true };
  }

  function downloadMarkdown() {
    try {
      const url = URL.createObjectURL(new Blob([exported().markdown], { type: 'text/markdown;charset=utf-8' }));
      // Not added to the page, so the host's link handling never sees it
      const link = document.createElement('a');
      link.href = url;
      link.download = exportFileName(report.title, 'md');
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      said = { key: 'actions.downloaded' };
    } catch {
      said = { key: 'actions.download.failed', failed: true };
    }
  }

  /** A PDF is made by the browser's own print, of a frame that holds the report alone. */
  function print() {
    printFrame?.remove();
    const frame = document.createElement('iframe');
    frame.setAttribute('aria-hidden', 'true');
    frame.tabIndex = -1;
    // Sized to nothing, not hidden: some browsers print a hidden frame as a blank page
    frame.style.cssText = 'position:fixed;width:0;height:0;border:0;bottom:0;right:0';
    frame.onload = () => {
      try {
        frame.contentWindow.focus();
        frame.contentWindow.print();
        said = { key: 'actions.printing' };
      } catch {
        said = { key: 'actions.print.failed', failed: true };
      }
    };
    frame.srcdoc = printablePage(exported().html, {
      title: exportFileName(report.title, 'pdf'), lang: report.lang === 'he' ? 'he' : 'en'
    });
    printFrame = frame;
    document.body.append(frame);
  }

  async function createSheet() {
    said = 'sheet';
    if (sheet.url) {
      window.open(sheet.url, '_blank', 'noopener,noreferrer');
      openedTab = true;
      return;
    }
    if (sheet.busy) return;
    // Opened inside the click, or a popup blocker stops it
    const tab = window.open('', '_blank');
    if (tab) tab.opener = null;
    openedTab = false;
    const url = await research.makeSheet(runId);
    if (!url) tab?.close();
    else if (tab && !tab.closed) {
      tab.location.replace(url);
      openedTab = true;
    }
  }

  const items = () => [...list.querySelectorAll('[role="menuitem"]')];

  /** Below the button, or above when there is no room there; 8px inside the panel. */
  function place(name) {
    const button = triggers[name].getBoundingClientRect();
    const panel = triggers[name].closest('.lc-chatbot-panel').getBoundingClientRect();
    const { offsetWidth: width, offsetHeight: height } = list;
    const edge = 8;
    const top = Math.max(panel.top, 0) + edge;
    const bottom = Math.min(panel.bottom, window.innerHeight) - edge;
    const below = button.bottom + 4;
    const start = getComputedStyle(triggers[name]).direction === 'rtl' ? button.right - width : button.left;
    list.style.top = `${below + height <= bottom ? below : Math.max(top, button.top - 4 - height)}px`;
    list.style.left = `${Math.max(panel.left + edge, Math.min(start, panel.right - edge - width))}px`;
  }

  async function toggle(name) {
    if (menu === name) return close();
    menu = name;
    await tick();
    // In the top layer, so the card cannot cut it off
    list.showPopover?.();
    place(name);
    items()[0].focus({ preventScroll: true });
  }

  function close(refocus = true) {
    const name = menu;
    menu = null;
    if (refocus && name) triggers[name].focus({ preventScroll: true });
  }

  function choose(action) {
    close();
    action();
  }

  function onKeydown(e) {
    if (e.key === 'Tab') return close(false);
    const all = items();
    const at = all.indexOf(e.currentTarget.getRootNode().activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: -1 }[e.key];
    if (e.key !== 'Escape' && to === undefined) return;
    e.preventDefault();
    e.stopPropagation(); // or Escape would close the report too
    if (e.key === 'Escape') close();
    else all.at(to % all.length).focus();
  }

  // A click elsewhere closes the menu, and so does anything that would move it from its button
  $effect(() => {
    if (!menu) return;
    const outside = (e) => {
      const path = e.composedPath();
      if (!path.includes(list) && !path.includes(triggers[menu])) close(false);
    };
    const moved = () => close(false);
    window.addEventListener('pointerdown', outside, true);
    window.addEventListener('scroll', moved, true);
    window.addEventListener('resize', moved);
    return () => {
      window.removeEventListener('pointerdown', outside, true);
      window.removeEventListener('scroll', moved, true);
      window.removeEventListener('resize', moved);
    };
  });
  $effect(() => () => printFrame?.remove());
</script>

{#snippet trigger(name, icon)}
  <button type="button" class="icon" bind:this={triggers[name]} aria-label={word(`actions.${name}`)}
    use:tooltip={menu ? '' : word(`actions.${name}`)} aria-haspopup="menu" aria-expanded={menu === name}
    aria-controls={menu === name ? `${id}-menu` : undefined} onclick={() => toggle(name)}>
    <ResearchIcon name={icon} size={20} />
  </button>
{/snippet}

<div class="actions" dir={lang === 'he' ? 'rtl' : 'ltr'}>
  <div class="row">
    <button type="button" class="icon" aria-label={sheetName} use:tooltip={sheetName}
      aria-disabled={sheet.busy || undefined} onclick={(e) => {
        // The tooltip would cover what the line below says
        e.currentTarget.dispatchEvent(new PointerEvent('pointerleave'));
        createSheet();
      }}>
      <ResearchIcon name={sheet.busy ? 'spinner' : 'plus'} size={20} />
    </button>
    {@render trigger('copy', 'copy')}
    {@render trigger('download', 'download')}
    {#if end}<span class="end">{@render end()}</span>{/if}
  </div>
  {#if menu}
    <div class="menu" id={`${id}-menu`} role="menu" tabindex="-1" popover="manual" bind:this={list} onkeydown={onKeydown}
      aria-label={word(`actions.${menu}`)} dir={lang === 'he' ? 'rtl' : 'ltr'}>
      {#each MENUS[menu] as [key, icon, action] (key)}
        <button type="button" role="menuitem" tabindex="-1" onclick={() => choose(action)}>
          <ResearchIcon name={icon} size={16} /><bdi>{word(`actions.${key}`)}</bdi>
        </button>
      {/each}
    </div>
  {/if}
  <div role="status">
    {#if said === 'sheet'}
      {#if sheet.busy}
        <p class="note">{word('actions.sheet.working')}</p>
      {:else if sheet.url}
        <p class="note">
          <ResearchIcon name="check" size={16} />
          <span>
            {word(openedTab ? 'actions.sheet.done' : 'actions.sheet.ready')}
            {word('actions.sheet.public')}
            {#if sheet.skipped}{word('actions.sheet.skipped', { count: sheet.skipped })}{/if}
            <a href={sheet.url} target="_blank" rel="noopener noreferrer" data-plain-link>{word('actions.sheet.link')}</a>
          </span>
        </p>
      {:else if sheet.failed}
        <p class="note failed">
          <ResearchIcon name="info" size={16} />
          <span>{word('actions.sheet.failed')} <button type="button" class="retry" onclick={createSheet}>{word('actions.retry')}</button></span>
        </p>
      {/if}
    {:else if said}
      <p class="note" class:failed={said.failed}>
        <ResearchIcon name={said.failed ? 'info' : 'check'} size={16} /><span>{word(said.key)}</span>
      </p>
    {/if}
  </div>
</div>

<style>
  .actions { display: flex; flex-direction: column; gap: var(--spacing-small); font-family: var(--lc-font); font-size: var(--lc-font-size); }
  .row { display: flex; flex-wrap: wrap; align-items: center; gap: var(--spacing-small); }
  .end { display: flex; margin-inline-start: auto; }
  [role='status']:empty { display: none; }
  .row .icon {
    display: grid; place-items: center; flex: none; width: var(--lc-send-size); height: var(--lc-send-size); padding: 0;
    border: 0; border-radius: var(--lc-radius-sm); background: none; color: var(--action-primary); cursor: pointer;
  }
  .icon[aria-expanded='true'] { background: var(--surface-highlighted); }
  .icon[aria-disabled='true'] { cursor: progress; }
  @media (pointer: coarse) { .row .icon, .menu button { min-width: 44px; min-height: 44px; } }
  @media (hover: hover) { .icon:hover, .menu button:hover { background: var(--surface-hover); } }
  .menu {
    position: fixed; inset: auto; margin: 0; min-width: 200px; max-width: calc(100vw - 16px);
    padding: var(--spacing-xsmall) 0; border: var(--border-width-thin) solid var(--lc-border); border-radius: var(--lc-radius-sm);
    background: var(--surface-page); color: var(--text-primary); box-shadow: var(--lc-shadow);
    font-family: var(--lc-font); font-size: var(--lc-font-size);
  }
  .menu button {
    display: flex; align-items: center; gap: var(--spacing-small); width: 100%; min-height: var(--lc-send-size); padding: 0 var(--spacing-large);
    border: 0; background: none; color: inherit; font: inherit; text-align: start; cursor: pointer;
  }
  .icon:focus-visible, .retry:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  .menu button:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: calc(-1 * var(--border-width-thick)); }
  .note {
    display: flex; align-items: flex-start; gap: 6px; margin: 0; padding: var(--spacing-small) var(--spacing-medium);
    border-radius: var(--lc-radius-sm); background: var(--surface-highlighted); font-size: var(--lc-font-size-sm);
  }
  .note.failed { background: var(--feedback-error-background); color: var(--feedback-error-text); }
  .note :global(svg) { margin-block-start: 2px; }
  .note a { color: var(--text-link); }
  .retry { padding: 0; border: 0; background: none; color: inherit; font: inherit; text-decoration: underline; cursor: pointer; }
</style>
