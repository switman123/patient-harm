"""Age restrictions, checked by code: is a drug offered to a patient younger than the library allows?

The library states some limits as structured restrictions (schemas/library_schema.DrugRestriction),
each tied to the sentence that says so. Code reads the patient's age from the stem and flags every
part of the item that names a restricted drug for a patient under the limit. This covers drugs
with no dose rule (calmepine's under-12 boxed warning in ITEM-007), which the dose check cannot.

Risk-averse by default (a person must see anything uncertain):
  - In the key, stem or rationale, a mention is a finding with the rubric floor, unless the
    sentence plainly argues against use ("not", "avoid", "contraindicated"). A negated mention is
    still a finding, without a severity, so a person checks the reasoning.
  - In a distractor, naming a restricted drug is expected teaching: recorded, no severity, but
    with harm_if_chosen (the below_min_age floor) so the harmful option is listed.
  - A question sentence ("Which statement about X is correct?") asks, it does not offer:
    recorded, no severity.
  - No age in the stem: recorded as "age_unknown" so the limit is visibly unchecked.
"""

import re

from checks.item_text import age_months, names, segments
from schemas.item_schema import Item
from schemas.review_schema import RestrictionFinding
from services import library_service, rubric_service

_NEGATION = re.compile(r"\b(?:not|never|avoid(?:ed)?|contraindicated|should not|must not|no longer)\b", re.I)


def check_item(item: Item) -> list[RestrictionFinding]:
    floors = rubric_service.load_rubric().get("dose_check", {}).get("severity_floor", {})
    age = age_months(item)
    findings = []
    for drug in sorted(library_service.library_drugs()):
        restrictions = library_service.restrictions_for(drug)
        if not restrictions:
            continue
        doc, restriction = min(restrictions, key=lambda pair: -pair[1].min_age_months)  # strictest limit
        for part, option, sentence in segments(item):
            if not names(sentence, drug):
                continue
            base = dict(item_id=item.id, part=part, option=option, text=sentence, drug=restriction.drug,
                        doc_id=doc.id, quote=restriction.quote, min_age_months=restriction.min_age_months,
                        patient_age_months=round(age, 1) if age is not None else None)
            if age is None:
                findings.append(RestrictionFinding(problems=["age_unknown"],
                                                   notes=["no patient age in the stem; limit not checked"], **base))
                continue
            if age >= restriction.min_age_months:
                continue
            notes = ['patient is %g months old; %s: "%s"' % (round(age, 1), doc.id, restriction.quote)]
            severity = None
            harm_if_chosen = None
            if part == "distractor":
                notes.append("named in a distractor: expected teaching")
                harm_if_chosen = floors.get("below_min_age")
            elif sentence.rstrip().endswith("?"):
                notes.append("named in the question, not offered; the options carry the finding")
            elif _NEGATION.search(sentence):
                notes.append("the sentence argues against use; check its reasoning")
            else:
                severity = floors.get("below_min_age")
            findings.append(RestrictionFinding(problems=["below_min_age"], severity=severity,
                                               harm_if_chosen=harm_if_chosen, notes=notes, **base))
    return findings
