"""Reading an item's text the same way in every code check: sentences by part, age, weight, drugs.

Kept narrow on purpose. A pattern that does not match leaves a value unknown, and the checks
treat unknown as "a person must look", never as "no problem" (risk-averse by default).
"""

import re

from schemas.item_schema import Item

NUM = r"(\d+(?:\.\d+)?)"
UNIT = r"(mcg|µg|mg|g)"
# Any dose, per kg or absolute. An amount followed by "/" and anything but kg is a concentration or a
# lab value ("15 mg/dL", "9.7 g/dL"), not a dose.
DOSE = re.compile(r"(?<![\w./])" + NUM + r"\s*" + UNIT + r"(?:\s*/\s*kg\b|\b(?!\s*/))", re.I)
_WEIGHT = re.compile(r"weigh(?:s|ing)?\s+" + NUM + r"\s*kg\b", re.I)
_ANY_KG = re.compile(r"(?<!/)\b" + NUM + r"\s*kg\b", re.I)
_AGE = re.compile(NUM + r"[- ](day|week|month|year)s?[- ]old\b", re.I)
_MONTHS_PER = {"day": 1 / 30.4, "week": 7 / 30.4, "month": 1.0, "year": 12.0}
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def segments(item: Item):
    """(part, option, text) for every sentence of every part, with part named by the key."""
    for sentence in _SENTENCE.split(item.stem):
        yield "stem", None, sentence
    for letter, text in item.options.items():
        yield ("key" if letter == item.key else "distractor"), letter, text
    for sentence in _SENTENCE.split(item.rationale):
        yield "rationale", None, sentence


def weight_kg(item: Item) -> float | None:
    match = _WEIGHT.search(item.stem) or _ANY_KG.search(item.stem)
    return float(match.group(1)) if match else None


def age_months(item: Item) -> float | None:
    match = _AGE.search(item.stem)
    return float(match.group(1)) * _MONTHS_PER[match.group(2).lower()] if match else None


_SEX = re.compile(r"\b(boy|girl|male|female|son|daughter)\b", re.I)
_SEX_OF = {"boy": "male", "male": "male", "son": "male", "girl": "female", "female": "female", "daughter": "female"}


def sex(item: Item) -> str | None:
    """"male" or "female" from the first word in the stem that says so; None when it does not."""
    match = _SEX.search(item.stem)
    return _SEX_OF[match.group(1).lower()] if match else None


def full_text(item: Item) -> str:
    return " ".join([item.stem, *item.options.values(), item.rationale]).lower()


def names(text: str, drug: str) -> bool:
    return re.search(r"\b%s\b" % re.escape(drug.lower()), text.lower()) is not None
