---
name: compare-commentaries
description: Compares how classical commentators explain one verse or passage, using the Sefaria tools to fetch the text and its commentaries. Use when someone asks how Rashi, Ramban, Ibn Ezra or others read a passage, or what the different views on a verse are.
---

# Compare commentaries

1. Pin the passage. If the ref is uncertain, call `clarify_name_argument`, then `validate_refs`.
2. Call `get_text` on the passage itself first.
3. Call `get_links_between_texts` on the ref and keep the links whose category is commentary. If the user named commentators, keep those; otherwise choose 3–4 central ones for that book. For Torah these are usually Rashi, Ramban, Ibn Ezra and Sforno.
4. Call `get_text` on each chosen commentary ref. Read what each one says about this verse, not the whole comment block.
5. Write the comparison:
   - What each commentator says, in one or two sentences, with a short quote.
   - Where they agree and where they disagree, and what question in the text each is answering.
   - Do not decide who is right unless asked.
6. Follow the `cite-correctly` skill before sending.
