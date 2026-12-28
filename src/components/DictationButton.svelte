<script>
  import { tick } from 'svelte';
  import { _ } from '../i18n/index.js';
  import { createDictation, speechRecognition } from '../lib/dictation.js';
  import { getStorage, setStorage, STORAGE_KEYS } from '../lib/storage.js';
  import VoiceWave from './VoiceWave.svelte';

  // The microphone beside Send, placed by the footer. Speech fills `text`; sending stays with
  // the person. `chat` (who and which conversation) and `off`: a change of either closes it.
  let { field, text = $bindable(), max, lang, chat, off = false } = $props();

  const Recognition = speechRecognition();
  let status = $state('idle');
  let problem = $state('');
  let notice = $state(false);
  let wave = $state();
  let listening = $derived(status === 'starting' || status === 'listening');
  let message = $derived(problem ? `assistant.dictation.${problem}` : '');
  // For screen readers: the state in words, never what was heard
  let announcement = $derived(message || (status === 'idle' ? '' : `assistant.dictation.${status}`));

  const dictation = createDictation({
    Recognition,
    lang: () => lang,
    read: () => ({ text, caret: field?.selectionEnd ?? text.length }),
    write,
    onChange(next, why) {
      status = next;
      problem = why;
      // Read once the microphone has really opened: until then, show it again next time
      if (next === 'listening' && notice) setStorage(STORAGE_KEYS.DICTATION_NOTICE, true);
      if (next !== 'starting' && next !== 'listening') notice = false;
    },
    max: () => max,
    onVoice: (kind) => wave?.heard(kind)
  });

  async function write(next, caret) {
    // Read before the value changes, which moves the cursor to the end
    const focused = field?.getRootNode().activeElement === field;
    text = next;
    await tick();
    if (!field || text !== next) return;
    // Only a focused box: on iOS, moving the cursor would open the keyboard.
    if (focused) field.setSelectionRange(caret, caret);
    if (caret === next.length) field.scrollTop = field.scrollHeight;
  }

  function toggle() {
    if (dictation.stop()) return;
    notice = !getStorage(STORAGE_KEYS.DICTATION_NOTICE, false);
    dictation.start();
  }

  /** Escape: true if there was something to stop. */
  export const stop = () => dictation.stop();
  export const abort = () => dictation.abort();
  /** The person did something else: an old refusal or error has been read. */
  export const dismiss = () => dictation.dismiss();

  // The conversation, the language or whether the box can be written changes, or we're removed
  $effect(() => {
    chat; lang; off;
    return () => {
      dictation.abort();
      dictation.dismiss();
    };
  });
</script>

<!-- A locked phone or another tab: nobody is watching the words arrive -->
<svelte:document onvisibilitychange={() => { if (document.hidden) dictation.abort(); }} />
<svelte:window onpagehide={() => dictation.abort()} />

{#if Recognition}
  <button type="button" class="dictation-btn" class:listening class:refused={status === 'refused'}
    aria-pressed={listening} aria-label={$_('assistant.dictation.button')} disabled={off} onclick={toggle}
    onmousedown={(e) => e.preventDefault()}>
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      {#if listening}
        <rect x="7" y="7" width="10" height="10" rx="1" fill="currentColor" />
      {:else}
        <rect x="9" y="2" width="6" height="12" rx="3" /><path d="M5 10a7 7 0 0 0 14 0M12 17v5" />
        {#if status === 'refused'}<path d="M3 3l18 18" />{/if}
      {/if}
    </svg>
  </button>
  <span class="sr-only" role="status" data-testid="la-dictation-status">{announcement ? $_(announcement) : ''}</span>
  {#if listening}
    <span class="dictation-word" aria-hidden="true" data-testid="la-dictation-listening">
      <VoiceWave bind:this={wave} open={status === 'listening'} />{$_(`assistant.dictation.${status}`)}
    </span>
  {/if}
  {#if notice}<p class="dictation-line notice" data-testid="la-dictation-notice">{$_('assistant.dictation.notice')}</p>{/if}
  {#if message}<p class="dictation-line" data-testid="la-dictation-problem">{$_(message)}</p>{/if}
{/if}

<style>
  /* The size of Send, and its radius; quiet until it listens */
  .dictation-btn {
    flex: none; display: flex; align-items: center; justify-content: center; padding: 0;
    width: var(--lc-send-size); height: var(--lc-send-size);
    background: none; color: var(--text-secondary);
    border: var(--border-width-thin) solid transparent; border-radius: var(--lc-radius-sm); cursor: pointer;
  }
  .dictation-btn.listening { background: var(--action-primary); color: white; }
  .dictation-btn:disabled { color: var(--text-disabled); cursor: not-allowed; }
  @media (hover: hover) { .dictation-btn:not(.listening, :disabled):hover { background: var(--surface-hover); } }
  @media (pointer: coarse) { .dictation-btn { width: 44px; height: 44px; } }
  @media (forced-colors: active) { .dictation-btn.listening { border-color: Highlight; } }
  .dictation-btn:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }

  /* In the footer's bottom padding, so that nothing moves when listening starts */
  .dictation-word {
    position: absolute; inset-block-end: 0; inset-inline-end: 16px; height: 16px;
    display: inline-flex; align-items: center; gap: 4px;
    font-family: var(--lc-font); font-size: var(--lc-font-size-sm); line-height: 16px; color: var(--text-secondary);
  }
  /* With deep research it takes the chip's place, as the chip can't be used while speaking */
  :global(.with-research) .dictation-word {
    position: static; grid-column: 1; grid-row: 2; justify-self: start; align-self: center;
    height: auto; margin-inline-start: 21px;
  }
  :global(.with-research:has(.dictation-btn.listening) .research-chip) { visibility: hidden; }

  .dictation-line {
    order: 1; flex-basis: 100%; grid-column: 1 / -1; grid-row: 4; margin: 0;
    margin-block-start: var(--spacing-2xsmall);
    font-family: var(--lc-font); font-size: var(--lc-font-size-sm); color: var(--text-secondary);
  }
  /* The one-time line goes above the box, so the box stays where it is */
  .dictation-line.notice {
    position: absolute; inset-block-end: 100%; inset-inline: 0; grid-column: auto; grid-row: auto;
    padding: 4px 16px; background: var(--surface-page); border-top: 1px solid var(--lc-border);
  }

  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
</style>
