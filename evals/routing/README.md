# Cheap-route evals (R19e)

Scaffolding only. It holds the schema, loaders and the way cases are collected. The real sets are not in the repo, and no model is called here.

- `schema.py`: `RouterCase` (message, expected route, optional prior assistant turn) and `TranslationCase` (query, sub-type, expected answer language, whether Sefaria has a published translation). `load_router_cases` and `load_translation_cases` validate rows and reject duplicate ids. `TranslationCase.scorer_input()` gives the `query`, `page_url` and `summary` fields that `evals/scorers/llm_scorers/sefaria_translation_scorer.py` fills into its prompt; the response under test is added by the run.
- `router_cases.example.jsonl`, `translation_cases.example.jsonl`: a handful of rows marked `"example": true`, showing the shape. They are not eval data.

## Router set (target 150)

Routes are `discovery`, `translation`, `other` (greetings, thanks, off-topic; the future `smalltalk` route will be split out of `other`). Collect from real Braintrust traces (with approval to read them), then have a person label the correct route. Cover: bare greetings and thanks, short follow-ups that need the previous assistant turn ("yes", "thanks, and the second one?"), translation requests with and without Hebrew text, and borderline questions. `route_counts` and `router_target_gap` show how far a draft is from 150 and from balance.

## Translation set

Sub-types: `ref_only` (a reference or well-known phrase, a published translation usually exists), `inline_text` (Hebrew or Aramaic pasted in the message, often no published translation), `definition` ("what does X mean"), `other_language` (answer language differs from English). Include the known failure modes: a half-answered request, an answer in the wrong language, a refusal. Held-out items need human review of judge disagreements; pin the prompt version in the experiment.

Collection rules: no gold answer text in the file, no user personal data, a person labels every row, and the real files stay in Braintrust or a private store until the team approves adding them here.

Tests: `cd evals && python -m pytest routing`.
