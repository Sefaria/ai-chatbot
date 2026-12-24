"""The person's words as a model is given them: between tags that nothing in them can end."""

import re

_CLOSING = re.compile(r"<(?=\s*/\s*[A-Za-z_])")


def tagged(tag: str, text: str) -> str:
    """`text` between <tag> and </tag>. The "<" of a closing tag inside becomes "‹"."""
    return f"<{tag}>\n{_CLOSING.sub('‹', text)}\n</{tag}>"
