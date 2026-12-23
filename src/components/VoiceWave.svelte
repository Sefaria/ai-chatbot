<script>
  import { openMeter } from '../lib/voiceLevel.js';

  // The bars beside "Listening". With a level they are as tall as the voice is loud; without
  // one they move while the recognizer reports hearing something. Mounted only while the
  // microphone is wanted: `open` is when it has really opened.
  let { open } = $props();

  // How much of the level each bar takes
  const SHAPE = [0.5, 0.8, 1, 0.8, 0.5];
  // Words arriving, or a loud moment, count as hearing for this long
  const HOLD_MS = 700;
  const HEARD = 0.08;

  let level = $state(null);
  let hearing = $state(false);
  let hold;
  let speaking = false;

  function hearFor(on, ms) {
    clearTimeout(hold);
    hearing = on;
    if (on && ms) hold = setTimeout(() => { hearing = false; }, ms);
  }

  /** What the recognizer reports: 'start', 'end', or 'words'. */
  export function heard(kind) {
    if (kind !== 'words') speaking = kind === 'start';
    // Words in the middle of speech change nothing: it is heard until the recognizer says not
    if (level !== null || (kind === 'words' && speaking)) return;
    hearFor(kind !== 'end', kind === 'words' ? HOLD_MS : 0);
  }

  $effect(() => {
    if (!open) return;
    const close = openMeter((next) => {
      level = next;
      if (next > HEARD) hearFor(true, HOLD_MS);
    });
    return () => {
      close();
      level = null;
    };
  });

  $effect(() => () => clearTimeout(hold));
</script>

<span class="wave" class:measured={level !== null} class:hearing aria-hidden="true"
  data-testid="la-dictation-wave" data-hearing={hearing}>
  {#each SHAPE as share, i}
    <span style:--share={share} style:--i={i} style:--level={level ?? 0}></span>
  {/each}
</span>

<style>
  .wave { display: inline-flex; align-items: center; gap: 2px; height: 16px; }
  .wave > span {
    width: 3px; height: 16px; border-radius: var(--radius-full); background: var(--action-primary);
    transform: scaleY(0.2);
  }
  .measured > span { transform: scaleY(calc(0.2 + 0.8 * var(--level) * var(--share))); transition: transform 0.08s linear; }
  .hearing:not(.measured) > span { animation: speaking 0.6s ease-in-out infinite alternate; animation-delay: calc(var(--i) * -0.17s); }
  @keyframes speaking {
    from { transform: scaleY(0.25); }
    to { transform: scaleY(calc(0.3 + 0.7 * var(--share))); }
  }
  /* A still sign: flat in silence, one shape while hearing */
  @media (prefers-reduced-motion: reduce) {
    .wave > span { transition: none; transform: scaleY(0.2); }
    .wave.hearing > span { animation: none; transform: scaleY(calc(0.3 + 0.5 * var(--share))); }
  }
  @media (forced-colors: active) { .wave > span { background: CanvasText; } }
</style>
