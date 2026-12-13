# Competitive benchmark (X3)

Compares LA with other products on one question set. Built and unit-tested without any model call.

- `schema.py`: `Question` (id, question, persona, beginner flag, rubric) and `load_dataset`. Rubrics are written by a scholar and hold no gold answer text. `cases.example.jsonl` shows the shape; the real set is not in the repo.
- `adapters.py`: `LAAdapter` and `ClaudeAdapter` take an injected transport. `GeminiAdapter` and `ChatGPTAdapter` raise until Yotam approves keys and a dollar cap.
- `domains.py`: deterministic classifier that buckets every URL in an answer (sefaria, jewish, wikipedia, academic, christian, other).
- `judge.py`: `blind` strips product names, relabels and shuffles; a `Judge` sees only a `BlindItem` and returns one pass/fail per rubric item.

Tests: `cd evals && python -m pytest competitive`. Nothing here may run against a real endpoint without an approved spend cap.
