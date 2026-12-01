<script>
  import { _ } from '../i18n/index.js';
  import { OFFER_MS } from '../lib/voice/voiceMode.svelte.js';

  // voice: the VoiceMode controller (lib/voice/voiceMode.svelte.js). The bar replaces the
  // input bar while voice mode is on; the chat above stays as it is.
  let { voice } = $props();

  let orbLabel = $derived({
    listening: voice.heard ? $_('assistant.voice.orb.send') : $_('assistant.voice.orb.stop_listening'),
    thinking: $_('assistant.voice.thinking'),
    speaking: $_('assistant.voice.orb.interrupt'),
    reading: $_('assistant.voice.orb.interrupt'),
    offering: $_('assistant.voice.read_it'),
    idle: $_('assistant.voice.tap_to_talk'),
  }[voice.phase]);

  // Announced to screen readers: the state, never the answer text (that would talk over the speech).
  let status = $derived({
    listening: $_('assistant.voice.listening'),
    thinking: $_('assistant.voice.thinking'),
    offering: $_('assistant.voice.read_it'),
    idle: $_('assistant.voice.tap_to_talk'),
  }[voice.phase] || '');
</script>

<div class="voice-bar" role="region" aria-label={$_('assistant.voice.region')} data-phase={voice.phase} data-testid="la-voice-bar">
  <button type="button" class="voice-side voice-lang" onclick={() => voice.toggleLang()}
    aria-label={$_('assistant.voice.lang_aria', { values: { lang: voice.lang === 'he' ? 'עברית' : 'English' } })}>
    {voice.lang === 'he' ? 'עב' : 'EN'}
  </button>

  <div class="voice-center">
    <button type="button" class="voice-orb" onclick={() => voice.tapOrb()} aria-label={orbLabel}>
      {#if voice.phase === 'offering' && voice.offerCounting}
        {#key voice.offerCount}
          <svg class="voice-ring" viewBox="0 0 80 80" aria-hidden="true" style="--offer-ms: {OFFER_MS}ms">
            <circle cx="40" cy="40" r="37" pathLength="100" />
          </svg>
        {/key}
      {/if}
      {#if voice.phase === 'offering'}
        <span class="voice-read-it">{$_('assistant.voice.read_it')}</span>
      {:else if voice.phase === 'speaking' || voice.phase === 'reading'}
        <svg width="28" height="28" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <rect x="4" y="9" width="3" height="6" rx="1.5" /><rect x="10.5" y="5" width="3" height="14" rx="1.5" /><rect x="17" y="8" width="3" height="8" rx="1.5" />
        </svg>
      {:else}
        <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="9" y="2" width="6" height="12" rx="3" /><path d="M5 10a7 7 0 0 0 14 0" /><line x1="12" y1="17" x2="12" y2="22" />
        </svg>
      {/if}
    </button>
    <p class="voice-caption" class:heard={!!voice.heard} data-testid="la-voice-caption">{voice.heard || voice.caption}</p>
    <span class="visually-hidden" aria-live="polite">{status}</span>
  </div>

  <button type="button" class="voice-side voice-exit" onclick={() => voice.exit('button')} aria-label={$_('assistant.voice.exit')}>
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
      <line x1="6" y1="6" x2="18" y2="18" /><line x1="18" y1="6" x2="6" y2="18" />
    </svg>
  </button>
</div>

<style>
  * {
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }

  .voice-bar {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 8px;
    padding: 12px 16px calc(12px + env(safe-area-inset-bottom));
    border-top: 1px solid var(--lc-border);
    font-family: var(--lc-font);
  }

  .voice-side {
    flex: none;
    width: 44px;
    height: 44px;
    margin-top: 14px;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 1px solid var(--lc-border);
    border-radius: 50%;
    background: var(--lc-bg);
    color: var(--lc-text-secondary);
    font: 600 var(--lc-font-size-sm) / 1 var(--lc-font);
    cursor: pointer;
  }

  .voice-center {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 8px;
  }

  .voice-orb {
    position: relative;
    width: 72px;
    height: 72px;
    display: flex;
    align-items: center;
    justify-content: center;
    border: none;
    border-radius: 50%;
    background: var(--action-primary, #18345D);
    color: white;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
  }

  [data-phase='listening'] .voice-orb {
    animation: voice-breathe 1.6s ease-in-out infinite;
  }

  [data-phase='thinking'] .voice-orb {
    opacity: 0.7;
    animation: voice-breathe 0.9s ease-in-out infinite;
  }

  [data-phase='idle'] .voice-orb {
    background: var(--lc-bg);
    color: var(--action-primary, #18345D);
    border: 2px solid currentColor;
  }

  .voice-read-it {
    font: 600 var(--lc-font-size-sm) / 1.1 var(--lc-font);
  }

  /* The offer's 3 seconds, as a ring that empties */
  .voice-ring {
    position: absolute;
    inset: -6px;
    width: calc(100% + 12px);
    height: calc(100% + 12px);
    transform: rotate(-90deg);
  }

  .voice-ring circle {
    fill: none;
    stroke: var(--action-primary, #18345D);
    stroke-width: 4;
    stroke-dasharray: 100;
    stroke-dashoffset: 0;
    animation: voice-countdown var(--offer-ms) linear forwards;
  }

  .voice-caption {
    width: 100%;
    min-height: 2.6em;
    text-align: center;
    color: var(--lc-text-secondary);
    font-size: var(--lc-font-size-sm);
    line-height: 1.3;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }

  .voice-caption.heard {
    color: var(--lc-text);
    font-size: var(--lc-font-size);
  }

  .visually-hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }

  @keyframes voice-breathe {
    50% { transform: scale(1.06); }
  }

  @keyframes voice-countdown {
    to { stroke-dashoffset: 100; }
  }

  @media (prefers-reduced-motion: reduce) {
    .voice-orb { animation: none !important; }
  }
</style>
