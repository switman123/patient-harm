"""Word-for-word quote verification.

Models invent quotations. Every claim must point at text that really is in the item, and in
step 2 every citation must point at text that really is in the library document. This is the
single place that decides "is this quote really there", so items and library citations are
held to the same rule.

Normalization is deliberately narrow: Unicode compatibility forms, curly vs straight quotes,
dash variants, non-breaking spaces and runs of whitespace. Case, words, numbers and units must
match exactly. The match must also start and end on word boundaries, so a quote of "6 mg"
does not match inside "16 mg", and "mg" does not match inside "mcg".
"""

import re
import unicodedata

_TRANSLATE = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    " ": " ", " ": " ",
})


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).translate(_TRANSLATE).split())


def quote_in_text(quote: str, text: str) -> bool:
    """True when `quote` appears in `text` word for word, on word boundaries."""
    needle = normalize(quote)
    if not needle:
        return False
    pattern = r"(?<!\w)" + re.escape(needle) + r"(?!\w)"
    return re.search(pattern, normalize(text)) is not None
