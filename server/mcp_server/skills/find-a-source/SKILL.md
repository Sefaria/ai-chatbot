---
name: find-a-source
description: Finds where an idea, phrase, law or story appears in Jewish texts using the Sefaria tools, and returns the primary sources with their text and links. Use when someone asks "where does it say", "what is the source for", or wants texts on a theme.
---

# Find a source

1. Decide what kind of question it is:
   - **A theme or idea** ("sources on forgiveness"): call `semantic_search` first.
   - **An exact Hebrew or Aramaic phrase**: call `specific_keyword_search`.
   - **A known book** ("where in Pirkei Avot…"): call `clarify_search_path_filter` with the book name, then `search_in_book`.
   - **A topic name** ("what is Shabbat"): call `get_topic_details`. Its sources are a good starting list.
2. If a book or person's name is unclear or misspelled, call `clarify_name_argument` before searching.
3. Choose the 3–5 strongest hits. Prefer primary texts (Tanakh, Mishnah, Talmud, codes) over later citations of them.
4. Call `get_text` on each chosen ref. Read it before you quote it, because search snippets can mislead.
5. Before answering, follow the `cite-correctly` skill: every ref and link must pass validation.

Answer with the ref, a short quote (Hebrew and English when both exist) and one line on why it answers the question. Say plainly when the search found nothing convincing; do not invent a source.
