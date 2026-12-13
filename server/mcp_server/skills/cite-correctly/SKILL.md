---
name: cite-correctly
description: Checks every Sefaria reference and link in a draft answer before it is sent, using validate_refs and validate_response_links, and fixes or removes any that fail. Use before sending any answer that cites Jewish texts or links to Sefaria.
---

# Cite correctly

1. Collect every text reference in the draft (for example `Genesis 1:1`, `Berakhot 2a`, `Mishneh Torah, Repentance 2:2`).
2. Call `validate_refs` with every ref that a Sefaria tool did not return directly, in one call.
   - For a ref marked invalid, call `clarify_name_argument` to find the right name, and validate again.
   - If a ref still fails, remove the claim that depends on it. Do not cite it.
3. Make sure every quote matches what `get_text` returned for that ref. Never quote from memory.
4. Link each ref with the canonical Sefaria URL that `validate_refs` returned, or the link a tool returned. Do not build URLs by hand.
5. Last, call `validate_response_links` with the finished draft, HTML included. Fix every link it reports, and run it again after any change that touches a link.

An answer with fewer, correct citations is better than one with more, unchecked ones.
