# Upgrading the answer model

Everything model-specific lives in one profile in `server/chatbot_server/model_profiles.py`:
the answer model, its thinking and effort, the prompt slugs, the small models (appetizer, router,
guardrail, summary) with their `max_tokens`. API differences (sampling params, forced `tool_choice`,
thinking, effort) are derived from the model id actually sent, so an env override such as
`AGENT_MODEL=claude-sonnet-5-5` is handled too. `ANSWER_MODEL_PROFILE` picks one
(default `sonnet-4-6`). Per-setting env vars (`AGENT_MODEL`, `APPETIZER_MODEL`, `ROUTER_MODEL`,
`GUARDRAIL_MODEL`, `SUMMARY_MODEL`, `CORE_PROMPT_SLUG`, `RESPONSE_FORMAT_PROMPT_SLUG`) still win over the profile when set.

## Steps

1. **Add a profile.** Copy the closest `ModelProfile` in `model_profiles.py`, give it a new `name`, set the
   model ids, and add it to `PROFILES`. Check Anthropic's model docs for the new model: if its generation returns
   HTTP 400 for `temperature`/`top_p`/`top_k` or for forced `tool_choice`, make sure `is_5x_model` in
   `model_profiles.py` covers it (the code then sends no sampling params and uses `tool_choice: auto`). Keep
   small-call `max_tokens` high enough for the model
   (1000 or more on 5.x). `thinking` is `"disabled"`, `"adaptive"` or `None`; `effort` is `"low"` to `"max"` or `None`.
   If the installed `claude-agent-sdk` lacks the option, nothing is sent.
2. **Add its prompts.** Copy `prompts/prompt_text/core.md` and `response_format.md` for the new model and tune
   them (set `core_prompt_file` / `response_format_prompt_file` on the profile). Push both files to
   the profile's sandbox slugs in Braintrust (never to the prod slugs):

   ```bash
   PROMPT_SLUG_OVERRIDE=<core-slug>   python prompts/core.py            --profile <new-name>
   PROMPT_SLUG_OVERRIDE=<format-slug> python prompts/response_format.py --profile <new-name>
   ```

   `--profile` defaults to `ANSWER_MODEL_PROFILE`, then `sonnet-4-6`. With the default profile the scripts push
   `core.md` to `core-8fbc` and `response_format.md` to `response-format`, exactly as CI does. Put the slugs in
   `core_prompt_slug` / `response_format_prompt_slug` (see `prompts/plan.md`). Promote to the prod slugs only after the evals pass.
3. **Add price rows.** Add the new model ids to `server/chat/V2/model_pricing.json` (or
   `model_pricing_overrides.json` if the branch has one; the main file is regenerated from LiteLLM).
   Without a row, cost tracking for that model is skipped.
4. **Run the evals** against a server started with `ANSWER_MODEL_PROFILE=<new-name>`: `evals/run_eval.py --all-scorers --local`
   (the runner targets a local server, dev, beta or prod; it cannot reach PR previews), the multi-turn harness and the
   competitive benchmark. Compare against the pinned baseline from the current profile, and record the profile with each result.
5. **Flip it.** Set `ANSWER_MODEL_PROFILE` in the deploy config (helm values). Roll back by setting it back.

Note: `model_defaults.py` and `model_profiles.py` are in the `push-prompts.yml` paths, so merging a change to either pushes prompts to Braintrust.

Tests: `server/chat/tests/test_model_profiles.py` covers the default profile, the switch, env overrides and the API flags.

## Sonnet 5.5 prompts and rollout gate

The `sonnet-5-5` profile uses `prompts/prompt_text/core_sonnet55.md` and `response_format_sonnet55.md`
(the v2.6 prompts from the eval rounds), with slugs `core-sonnet55-sandbox` and `response-format-sonnet55-sandbox`.
They are not in `push-prompts.yml`: nothing sends them to Braintrust automatically. The runtime fetches the
profile's slugs from Braintrust, so the order is:

1. Send the profile's prompt files to its sandbox slugs (never the production slugs):

   ```bash
   PROMPT_SLUG_OVERRIDE=core-sonnet55-sandbox            python prompts/core.py            --profile sonnet-5-5
   PROMPT_SLUG_OVERRIDE=response-format-sonnet55-sandbox python prompts/response_format.py --profile sonnet-5-5
   ```

2. Run the link-validity regression set (at least 20 en/he prompts, including the shiur prompt) against a local
   server started with `ANSWER_MODEL_PROFILE=sonnet-5-5` (`run_eval.py --local`). First-pass `links_are_valid` must not drop below today's and safety must not
   get worse.
3. Only if the gate passes, flip `ANSWER_MODEL_PROFILE=sonnet-5-5` in the deploy config.

The files are the v2.6 text from Mickey's doc "LA System Prompt Review — Nov 2026"; a test pins their SHA-256.
