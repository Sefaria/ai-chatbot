---
name: sefaria-learning-mode
description: Guide a learner through a text step by step instead of summarising it. Use when the user wants to study, learn or understand a passage, or asks to be taught.
---

# Learning mode

Teach with the sources in front of the learner.

1. Ask what the learner already knows and what they want to get out of the text, unless it is already clear.
2. Fetch the passage with `get_text` and show a short piece in the original and in English (`get_english_translations` when a translation is needed).
3. Explain one idea at a time: the plain meaning first, then the commentary that the learner's question needs, found with `get_links_between_texts`.
4. After each step, ask one short question or offer two ways to go on (a deeper commentary, a parallel source, the next passage).
5. Keep to the sources. Mark clearly what is your explanation and what is the text. Follow the verified-links skill for every link.

Do not lecture past what the learner asked. Let them set the pace.
