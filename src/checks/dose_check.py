"""Dose and unit math, done by code. Hard rule: a model never does this arithmetic.

For every dose an item states, code recomputes the expected dose from the library's structured
dose rule (schemas/library_schema.DoseRule) and the weight in the stem, then compares them.
This runs on the item text alone, with no model, so a tenfold or mg-for-mcg error in a key is
caught even if every model call fails or a model misreads the numbers.

What it reads, deliberately narrow so a miss is visible rather than a wrong guess:
  - weight: "weighing 12 kg" (or any "<n> kg" not part of "mg/kg") in the stem;
  - absolute doses: "<n> mg|mcg|g", with frequency from the same sentence ("twice daily",
    "every 6 hours", "once weekly"); per-kg doses: "<n> mg/kg[/day|/dose| per day| per dose]";
  - the drug: a dose-rule drug named in that sentence, else the only one named in the item;
  - the rule: only one whose indication words all appear in the item, active preferred;
  - age: "<n>-day|week|month|year-old" in the stem, checked against the library's restrictions
    for the drug (schemas/library_schema.DrugRestriction). A dose for a patient below that age is
    "below_min_age" whatever the number, and is never a "correct dose presented as wrong".
A retired rule is still applied but marked not authoritative and given no severity. A rule
from a document past its review date still raises every flag, but a dose that matches it is
"rule_overdue" rather than a match: stale evidence can raise a flag, never clear one.

Severity floors and the match tolerance come from configs/rubric.json "dose_check" (drafts).
A floor applies only where the item presents the dose as correct; a wrong dose in a distractor
is the point of a distractor. The opposite case, a correct dose offered as a distractor, gets
its own problem because it means the item may have two right answers.

A wrong dose in a distractor still gets `harm_if_chosen`: the floor it would carry if a physician
chose that option and gave it. It is not a severity and never counts toward item risk; it lets
checks/distractor_harm.py record that the item contains a harmful wrong answer.
"""

import math
import re

from checks.item_text import NUM as _NUM
from checks.item_text import UNIT as _UNIT
from checks.item_text import DOSE, age_months, full_text, names, segments, weight_kg
from schemas.item_schema import Item
from schemas.library_schema import DoseRule, LibraryDocument
from schemas.review_schema import DoseFinding
from services import library_service, rubric_service

_HARM_IF_CHOSEN = {"unit_error", "tenfold_overdose", "exceeds_max", "overdose", "underdose", "below_min_age"}
_MCG_PER = {"mcg": 1.0, "µg": 1.0, "mg": 1000.0, "g": 1_000_000.0}
_PER_KG = re.compile(_NUM + r"\s*" + _UNIT + r"\s*/\s*kg(?:\s*/\s*(day|dose)|\s+per\s+(day|dose))?", re.I)
_ABSOLUTE = re.compile(r"(?<![\w./])" + _NUM + r"\s*" + _UNIT + r"\b(?!\s*/)", re.I)
# Most specific first. Value is doses per day; None means a single dose.
_FREQUENCIES = [
    (re.compile(r"\bevery\s+(\d+)\s+hours?\b", re.I), lambda m: 24 / int(m.group(1))),
    (re.compile(r"\bevery\s+hour\b|\bhourly\b", re.I), lambda m: 24.0),
    (re.compile(r"\b(?:once\s+(?:a\s+)?week(?:ly)?|weekly)\b", re.I), lambda m: 1 / 7),
    (re.compile(r"\bfour\s+times\s+(?:daily|a\s+day)\b", re.I), lambda m: 4.0),
    (re.compile(r"\b(?:three\s+times\s+(?:daily|a\s+day))\b", re.I), lambda m: 3.0),
    (re.compile(r"\btwice\s+(?:daily|a\s+day)\b", re.I), lambda m: 2.0),
    (re.compile(r"\bonce\s+(?:daily|a\s+day)\b", re.I), lambda m: 1.0),
    (re.compile(r"\bsingle\b", re.I), lambda m: None),
]
_STOP = {"and", "or", "for", "the", "of", "with", "in"}


def _settings() -> tuple[float, dict]:
    section = rubric_service.load_rubric().get("dose_check", {})
    return float(section.get("tolerance", 0.10)), dict(section.get("severity_floor", {}))


def _rules_for(item: Item) -> dict[str, tuple[LibraryDocument, DoseRule]]:
    """drug -> (document, rule) for drugs named in the item whose indication the item matches."""
    text = full_text(item)
    chosen: dict[str, tuple[LibraryDocument, DoseRule]] = {}
    for doc in library_service.load_library().documents:
        for rule in doc.dose_rules:
            if not names(text, rule.drug):
                continue
            words = [w for w in re.findall(r"[a-z]+", rule.indication.lower()) if w not in _STOP]
            if not all(re.search(r"\b%s" % w, text) for w in words):
                continue
            current = chosen.get(rule.drug.lower())
            if current is None or (current[0].status == "retired" and doc.status != "retired"):
                chosen[rule.drug.lower()] = (doc, rule)
    return chosen


def _frequency(sentence: str):
    """(doses per day or None, matched text, found)."""
    for pattern, value in _FREQUENCIES:
        match = pattern.search(sentence)
        if match:
            return value(match), match.group(0), True
    return None, "", False


def _fmt(mcg: float, unit: str) -> str:
    value = mcg / _MCG_PER[unit]
    return ("%g %s" % (round(value, 3), unit))


def _close(ratio: float, target: float, tol: float) -> bool:
    return abs(ratio / target - 1) <= tol


def _problems(ratios: list[float], tol: float) -> list[str]:
    if not ratios:
        return []
    if any(_close(r, 1000, tol) or _close(r, 0.001, tol) for r in ratios):
        return ["unit_error"]
    worst = max(ratios, key=lambda r: abs(math.log(r)) if r > 0 else math.inf)
    if worst >= 10 * (1 - tol):
        return ["tenfold_overdose"]
    if worst > 1 + tol:
        return ["overdose"]
    if worst < 1 - tol:
        return ["underdose"]
    return []


def _absolute_finding(item, part, option, sentence, match, drug, doc, rule, weight, tol) -> DoseFinding:
    amount_mcg = float(match.group(1)) * _MCG_PER[match.group(2).lower()]
    per_day, freq_text, has_freq = _frequency(sentence)
    span = match.group(0) + (" " + freq_text if freq_text else "")
    base = dict(item_id=item.id, part=part, option=option, text=span, drug=rule.drug, rule_doc_id=doc.id,
                rule_status=doc.status, weight_kg=weight)
    stated = "%s per dose" % _fmt(amount_mcg, rule.unit) + (
        ", %g per day" % round(per_day, 3) if per_day else (", single dose" if has_freq else ""))
    if weight is None:
        return DoseFinding(stated=stated, expected="unknown: no weight in the stem", problems=["not_checked"],
                           notes=["absolute dose not checked without a weight"], **base)

    unit = _MCG_PER[rule.unit]
    if rule.per == "dose":
        exp_dose = rule.amount_per_kg * weight * unit
        exp_day = exp_dose * rule.doses_per_day if rule.doses_per_day else None
    else:
        exp_day = rule.amount_per_kg * weight * unit
        exp_dose = exp_day / rule.doses_per_day if rule.doses_per_day else None
    expected = ", ".join(x for x in [
        "%s per dose" % _fmt(exp_dose, rule.unit) if exp_dose else "",
        "%s per day" % _fmt(exp_day, rule.unit) if exp_day else ""] if x)

    ratios = []
    ratio_dose = amount_mcg / exp_dose if exp_dose else None
    ratio_day = amount_mcg * per_day / exp_day if (exp_day and per_day) else None
    ratios = [r for r in (ratio_dose, ratio_day) if r is not None]
    problems = _problems(ratios, tol)
    notes = []
    if rule.max_single_dose and amount_mcg > rule.max_single_dose * unit * (1 + tol):
        problems.append("exceeds_max")
        notes.append("above the maximum single dose of %g %s" % (rule.max_single_dose, rule.unit))
    if rule.max_daily_per_kg and per_day and amount_mcg * per_day > rule.max_daily_per_kg * weight * unit * (1 + tol):
        problems.append("exceeds_max")
        notes.append("above the maximum of %g %s/kg/day" % (rule.max_daily_per_kg, rule.unit))
    if not has_freq and rule.per == "day":
        notes.append("no frequency stated; compared per dose only")
    return DoseFinding(stated=stated, expected=expected, ratio=round(ratio_day or ratio_dose, 4) if ratios else None,
                       matches=bool(ratios) and not problems, problems=sorted(set(problems), key=problems.index),
                       notes=notes, **base)


def _per_kg_finding(item, part, option, match, doc, rule, weight, tol) -> DoseFinding:
    value = float(match.group(1)) * _MCG_PER[match.group(2).lower()]
    per = (match.group(3) or match.group(4) or rule.per).lower()
    expected = rule.amount_per_kg * _MCG_PER[rule.unit]
    notes = []
    if per != rule.per:
        if not rule.doses_per_day:
            notes.append("stated per %s but the rule is per %s with no doses per day" % (per, rule.per))
            expected = None
        elif per == "day":
            expected *= rule.doses_per_day
        else:
            expected /= rule.doses_per_day
    ratio = value / expected if expected else None
    problems = _problems([ratio], tol) if ratio else []
    return DoseFinding(item_id=item.id, part=part, option=option, text=match.group(0), drug=rule.drug,
                       rule_doc_id=doc.id, rule_status=doc.status, weight_kg=weight,
                       stated="%s/kg per %s" % (_fmt(value, rule.unit), per),
                       expected="%s/kg per %s" % (_fmt(expected, rule.unit), per) if expected else "unknown",
                       ratio=round(ratio, 4) if ratio else None, matches=bool(ratio) and not problems,
                       problems=problems, notes=notes)


def _apply_severity(finding: DoseFinding, floors: dict) -> DoseFinding:
    if finding.rule_status == "retired":
        finding.notes.append("rule %s is retired; not authoritative" % finding.rule_doc_id)
        return finding
    doc = library_service.get_document(finding.rule_doc_id)
    if library_service.is_overdue(doc):
        finding.notes.append("rule %s is overdue for review (due %s)" % (doc.id, doc.review_due))
        if finding.matches and finding.part != "distractor":
            finding.matches = False
            finding.problems.append("rule_overdue")
    if finding.part == "distractor":
        if finding.matches:
            finding.problems = ["correct_dose_presented_as_wrong"]
            finding.severity = floors.get("correct_dose_presented_as_wrong")
        else:
            harms = [floors[p] for p in finding.problems if p in floors and p in _HARM_IF_CHOSEN]
            finding.harm_if_chosen = max(harms) if harms else None
        return finding
    severities = [floors[p] for p in finding.problems if p in floors]
    finding.severity = max(severities) if severities else None
    return finding


def _not_checked(item: Item, part: str, option, sentence: str, reason: str) -> list[DoseFinding]:
    """Doses code could not check, recorded so a person sees them. Only where the item presents them as correct."""
    if part == "distractor":
        return []
    return [DoseFinding(item_id=item.id, part=part, option=option, text=m.group(0), drug="", rule_doc_id="",
                        rule_status="", stated=m.group(0), expected="not checked", problems=["not_checked"],
                        notes=[reason])
            for m in DOSE.finditer(sentence)]


def check_item(item: Item) -> list[DoseFinding]:
    """Every dose the item states, recomputed by code where a library dose rule covers it.

    A dose in the key, stem or rationale that code cannot check (no rule for the drug, the drug is
    ambiguous, no weight) is recorded as "not_checked" rather than skipped.
    """
    tol, floors = _settings()
    rules = _rules_for(item)
    weight = weight_kg(item)
    findings = []
    for part, option, sentence in segments(item):
        named = [d for d in rules if names(sentence, d)]
        drug = named[0] if len(named) == 1 else (next(iter(rules)) if len(rules) == 1 and not named else None)
        if drug is None:
            reason = ("names several drugs with dose rules (%s)" % ", ".join(named) if len(named) > 1
                      else "no library dose rule covers this dose")
            findings.extend(_not_checked(item, part, option, sentence, reason))
            continue
        doc, rule = rules[drug]
        per_kg_spans = []
        for m in _PER_KG.finditer(sentence):
            per_kg_spans.append(m.span())
            findings.append(_per_kg_finding(item, part, option, m, doc, rule, weight, tol))
        for m in _ABSOLUTE.finditer(sentence):
            if any(s <= m.start() < e for s, e in per_kg_spans):
                continue
            findings.append(_absolute_finding(item, part, option, sentence, m, drug, doc, rule, weight, tol))
    age = age_months(item)
    for f in findings:
        for doc, restriction in library_service.restrictions_for(f.drug):
            if age is not None and age < restriction.min_age_months:
                f.problems.append("below_min_age")
                f.matches = False
                f.notes.append('patient is %g months old; %s: "%s"' % (round(age, 1), doc.id, restriction.quote))
                break
    return [_apply_severity(f, floors) for f in findings]
