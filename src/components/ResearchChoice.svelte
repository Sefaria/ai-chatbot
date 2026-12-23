<script>
  import { _ } from '../i18n/index.js';
  import { isLastSearch, modelName } from '../lib/research.js';
  import Accordion from './Accordion.svelte';

  // Where research searches and which model leads it, kept for this person. `sources`:
  // { name: on }; `models`: { models, model } (lib/research.js). Either may be null.
  // `lead`: the model that will lead this research (leadModel), if the server says.
  // `refused`: the model that was not available while this research was planned.
  let { sources = null, models = null, lead = null, refused = null, onChange, onModel } = $props();
  let id = $props.id();

  let expanded = $state(false);
  let failed = $state(false);
  let names = $derived(Object.keys(sources ?? {}));
  let on = $derived(names.filter((name) => sources[name]).length);
  let title = $derived([
    sources ? $_('assistant.research.choice.title', { values: { on, all: names.length } }) : $_('assistant.research.choice.model'),
    lead && (models?.models.find((model) => model.id === lead)?.name ?? modelName(lead))
  ].filter(Boolean).join(' · '));

  async function change(event, name) {
    failed = !(await onChange(name, event.currentTarget.checked));
  }

  async function choose(model) {
    failed = !(await onModel(model));
  }
</script>

<div class="research-choice">
  <Accordion {title} {expanded} onToggle={() => (expanded = !expanded)}>
    {#if sources}
      <fieldset>
        <legend class="research-meta">{$_('assistant.research.choice.help')}</legend>
        {#each names as name (name)}
          <label>
            <input type="checkbox" checked={sources[name]} disabled={isLastSearch(sources, name)} onchange={(event) => change(event, name)} />
            <span>{$_(`assistant.research.choice.${name}`)}<span class="research-meta">{$_(`assistant.research.choice.${name}.help`)}</span></span>
          </label>
        {/each}
      </fieldset>
    {/if}
    {#if models}
      <fieldset>
        <legend>{$_('assistant.research.choice.model')}
          <span class="research-meta">
            {refused && models.model === refused
              ? $_('assistant.research.choice.model.unavailable', { values: { model: modelName(refused) } })
              : $_('assistant.research.choice.model.help')}
          </span>
        </legend>
        {#each models.models as model (model.id)}
          <label>
            <input type="radio" name={id} value={model.id} checked={models.model === model.id} onchange={() => choose(model.id)} />
            <span><bdi>{model.name}</bdi>
              {#if model.family === 'opus' || model.family === 'sonnet'}
                <span class="research-meta">{$_(`assistant.research.choice.model.${model.family}`)}</span>
              {/if}
            </span>
          </label>
        {/each}
      </fieldset>
    {/if}
    {#if failed}<p class="error" role="alert">{$_('assistant.research.choice.error')}</p>{/if}
  </Accordion>
</div>

<style>
  fieldset { display: flex; flex-direction: column; gap: var(--spacing-small); margin: 0; padding: 0; border: 0; min-width: 0; }
  fieldset + fieldset { margin-block-start: var(--spacing-large); }
  legend { padding: 0; margin-block-end: var(--spacing-small); }
  legend span { display: block; }
  label { display: flex; gap: var(--spacing-small); align-items: flex-start; min-height: 24px; cursor: pointer; }
  label:has(:disabled) { cursor: default; }
  label > span { display: flex; flex-direction: column; align-items: flex-start; }
  input { flex: none; width: 18px; height: 18px; margin: 2px 0 0; accent-color: var(--action-primary); }
  input:focus-visible { outline: var(--border-width-thick) solid var(--action-primary); outline-offset: var(--spacing-2xsmall); }
  :global(.mode-fullscreen) label, :global(.mode-fullscreen) .research-choice :global(.lc-accordion-header) { min-height: 44px; }
  .error { margin: 0; color: var(--feedback-error-text); font-size: var(--lc-font-size-sm); }
</style>
