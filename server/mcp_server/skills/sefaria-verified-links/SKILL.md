---
name: sefaria-verified-links
description: Link to Sefaria passages only with verified references and links returned by the tools. Use whenever an answer cites a source or contains a sefaria.org link.
---

# Verified links only

Never build a reader URL yourself from a guess. A guessed link can point at the wrong passage or at nothing.

1. Take references from tool results (`get_text`, `semantic_search`, `get_links_between_texts`), not from memory.
2. If you only have a name or a loose reference, call `validate_refs` to resolve it to a canonical reference.
3. Draft the answer, then call `validate_response_links` on the draft. Fix or remove every link it reports as invalid.
4. Use only the links the tools returned. If no verified link exists for a source, cite it by reference in text without a link.

Quote text exactly as the tool returned it, and say which translation or version it is when the result names one.
