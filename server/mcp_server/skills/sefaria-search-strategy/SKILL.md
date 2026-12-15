---
name: sefaria-search-strategy
description: Choose between semantic_search, specific_keyword_search and agentic (multi-step) search on the Sefaria library. Use before searching Jewish texts, when a first search returns little, or when a question needs several passages.
---

# Searching the Sefaria library

Pick the first tool by the shape of the question.

- **Conceptual or thematic question** ("what do the sources say about forgiveness before Yom Kippur"): start with `semantic_search`. It matches meaning, in English or Hebrew.
- **Exact Hebrew or Aramaic term, name or quoted phrase**: use `specific_keyword_search`. Use it only when the exact words matter.
- **A named book or passage**: skip search. Use `get_text` with the reference; if the name is unclear, call `clarify_name_argument` first.
- **Within one book**: use `search_in_book`.

## When one search is not enough

Search again in several steps when the question compares sources, asks for a development across periods, or the first results are off-topic.

1. Run `semantic_search` with the question in plain words.
2. Read the best results with `get_text`; do not answer from snippets alone.
3. Follow connections with `get_links_between_texts` or `get_topic_details`.
4. Narrow with `clarify_search_path_filter` and search again, or switch to `specific_keyword_search` for a term you found.
5. Stop when the sources answer the question. Say what you could not find.

## If a search fails

If `semantic_search` returns an error, fall back to `specific_keyword_search` with the key terms, without telling the user about the failure unless nothing works.
