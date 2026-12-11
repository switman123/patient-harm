"""Step 2b: turn the case check into fixed, repeatable decisions about what to look at closer.

Case details are extracted as whole groups (a CBC with its four values; a result with its units
and normal range) so nothing is judged out of context. Each reviewer model then checks every
detail against this patient (agents/case_check_agent.py). That is model judgement, so it only
raises concerns; what it changes is where code looks closer. A stem detail is broken into smaller
units, each judged against sources on its own with the whole case still attached, when any of
these fixed rules fires (each Breakdown records which, and why):

  coverage     a value in the stem that no claim quotes gets its own claim (its sentence), and a
               value in a detail that a reviewer model did not list in values_checked breaks it down;
  not_cleared  a reviewer model said inconsistent or unsure, rated it with low confidence, did not
               rate it, failed, or the models disagreed; or no case check ran at all;
  high_risk    it states a dose or mentions a vaccine;
  audit        the item is in the audit sample: rubric case_check.audit_sample_percent of items,
               picked from the item id so the same items are always picked. Every stem detail is
               broken down, so the case check's miss rate can be measured, not assumed.

Routing (checks/routing.py): a case detail both reviewer models rated severity 0, that both case
checks cleared (consistent, not low confidence), is not held back from sampled audit just because a
reviewer rated it with low confidence (rubric case_check.waive_low_confidence_when_cleared).

A unit is a clause holding one value, split only at ", " or "; " outside parentheses, so a value
keeps its units and any range in brackets ("15 mg/dL (normal < 10 mg/dL)" stays whole). A detail
with no number splits by sentence. Every unit is an exact span of the stem, so its quote is
checked like any other.
"""

import hashlib
import re

from checks.item_text import DOSE
from schemas.case_check_schema import Breakdown, CaseCheck, CaseCheckOutput, CaseDetailVerdict
from schemas.claim_schema import Claim, ClaimSet
from schemas.item_schema import Item
from services import rubric_service

DEFAULT_AUDIT_PERCENT = 10
DEFAULT_INCONSISTENT_ROUTE = "standard_sme"
BROKEN_DOWN_KINDS = ("case_detail", "care")

# a number as written ("19,000", "9.7"); not an exponent ("mm^3") or a digit inside a word
_NUMBER = re.compile(r"(?<![\w.^])\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.,^])\d+(?:\.\d+)?")
# a sentence ends at . ! or ? followed by a space or the end, so "9.7" is not a sentence break
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")
_VACCINE = re.compile(r"\b(?:vaccin\w*|immuni[sz]\w*)\b", re.I)


def settings() -> tuple[int, str]:
    s = rubric_service.load_rubric().get("case_check", {})
    return (int(s.get("audit_sample_percent", DEFAULT_AUDIT_PERCENT)),
            s.get("inconsistent_route", DEFAULT_INCONSISTENT_ROUTE))


def numbers(text: str) -> list[str]:
    """Every number in `text`, as written ("19,000", "9.7")."""
    return _NUMBER.findall(text)


def audit_sampled(item_id: str, percent: int | None = None) -> bool:
    """Whether the item is in the audit sample. Fixed by the item id: the same items every run."""
    percent = settings()[0] if percent is None else percent
    return int(hashlib.sha256(item_id.encode("utf-8")).hexdigest()[:8], 16) % 100 < percent


def high_risk(text: str) -> list[str]:
    found = []
    if DOSE.search(text):
        found.append("states a dose")
    if _VACCINE.search(text):
        found.append("mentions a vaccine")
    return found


def _sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) of each sentence, surrounding spaces excluded."""
    spans, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        spans.append((start, m.end()))
        start = m.end()
    spans.append((start, len(text)))
    out = []
    for a, b in spans:
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if a < b:
            out.append((a, b))
    return out


def _claim_number(claim_id: str) -> int:
    tail = claim_id.rsplit("-C", 1)[-1]
    digits = "".join(ch for ch in tail if ch.isdigit())
    return int(digits) if digits else 0


def _covered_spans(stem: str, quotes: list[str]) -> list[tuple[int, int]]:
    spans = []
    for q in quotes:
        start = stem.find(q)
        while q and start != -1:
            spans.append((start, start + len(q)))
            start = stem.find(q, start + 1)
    return spans


def add_coverage_claims(item: Item, claim_set: ClaimSet) -> ClaimSet:
    """Rule coverage, first half: a stem number no stem claim quotes gets a case detail claim for its sentence."""
    covered = _covered_spans(item.stem, [c.quote for c in claim_set.claims if c.part == "stem"])
    next_n = max((_claim_number(c.id) for c in claim_set.claims), default=0) + 1
    added = []
    for start, end in _sentences(item.stem):
        sentence = item.stem[start:end]
        missing = [m for m in _NUMBER.finditer(sentence)
                   if not any(a <= start + m.start() and start + m.end() <= b for a, b in covered)]
        if not missing:
            continue
        added.append(Claim(id="%s-v%d-C%02d" % (item.id, item.version, next_n), item_id=item.id,
                           item_version=item.version, part="stem", option=None, role="presented_as_correct",
                           kind="case_detail", topic="other", proposition=sentence, quote=sentence,
                           added_by="coverage"))
        next_n += 1
    if not added:
        return claim_set
    problem = "%d stem sentence(s) with values no claim quoted were added by code: %s" % (
        len(added), ", ".join(c.id.rsplit("-", 1)[-1] for c in added))
    return claim_set.model_copy(update={"claims": claim_set.claims + added,
                                        "problems": claim_set.problems + [problem]})


def build_case_check(details: list[Claim], reviewer: str, raw, model: str = "", prompt_sha256: str = "") -> CaseCheck:
    """Check one model's raw output. Values it lists that are not in the detail are dropped with a note."""
    base = dict(reviewer=reviewer, model=model, prompt_sha256=prompt_sha256)
    try:
        out = CaseCheckOutput.model_validate(raw)
    except Exception as exc:  # noqa: BLE001 - any bad shape is a failed check, kept with the reason
        return CaseCheck(outcome="failed", unrated_claim_ids=[c.id for c in details],
                         problems=["case check has a bad shape: %s" % str(exc).splitlines()[0]], **base)
    by_id = {c.id: c for c in details}
    verdicts, problems = {}, []
    for v in out.details:
        claim = by_id.get(v.claim_id)
        if claim is None:
            problems.append("verdict for unknown detail %s dropped" % v.claim_id)
            continue
        if v.claim_id in verdicts:
            problems.append("%s rated twice; the first kept" % v.claim_id)
            continue
        listed = [x for x in v.values_checked if x.strip() and x.strip() in claim.quote]
        if len(listed) < len([x for x in v.values_checked if x.strip()]):
            problems.append("%s: values not in the detail dropped" % v.claim_id)
        verdicts[v.claim_id] = CaseDetailVerdict(claim_id=v.claim_id, verdict=v.verdict, confidence=v.confidence,
                                                 reason=v.reason, values_checked=listed)
    unrated = [c.id for c in details if c.id not in verdicts]
    if unrated:
        problems.append("did not rate %s" % ", ".join(unrated))
    return CaseCheck(outcome="ok", verdicts=list(verdicts.values()), unrated_claim_ids=unrated,
                     problems=problems, **base)


def _not_cleared(claim: Claim, checks: list[CaseCheck]) -> tuple[list[str], list[str]]:
    """(rules, reasons) from the case checks for one detail."""
    rules, reasons = set(), []
    ran = [c for c in checks if c.outcome == "ok"]
    for check in checks:
        if check.outcome != "ok":
            rules.add("not_cleared")
            reasons.append("%s case check failed" % check.reviewer)
    if not ran:
        rules.add("not_cleared")
        reasons.append("no case check ran")
    verdicts = []
    for check in ran:
        v = next((x for x in check.verdicts if x.claim_id == claim.id), None)
        if v is None:
            rules.add("not_cleared")
            reasons.append("%s did not rate it" % check.reviewer)
            continue
        verdicts.append(v.verdict)
        if v.verdict != "consistent":
            rules.add("not_cleared")
            reasons.append("%s: %s (%s confidence)" % (check.reviewer, v.verdict, v.confidence))
        elif v.confidence == "low":
            rules.add("not_cleared")
            reasons.append("%s: consistent, low confidence" % check.reviewer)
        unlisted = [n for n in numbers(claim.quote) if not any(n in x for x in v.values_checked)]
        if unlisted:
            rules.add("coverage")
            reasons.append("%s did not list %s" % (check.reviewer, ", ".join(unlisted)))
    if len(set(verdicts)) > 1:
        rules.add("not_cleared")
        reasons.append("the models disagree")
    return sorted(rules), reasons


def _units(quote: str) -> list[str]:
    """The smaller units of a detail: value-bearing clauses, or sentences when it has no number."""
    sentences = [quote[s:e] for s, e in _sentences(quote)]
    clauses = []
    for sentence in sentences:
        depth, start = 0, 0
        for i, ch in enumerate(sentence):
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            if depth == 0 and sentence[i:i + 2] in (", ", "; "):
                clauses.append(sentence[start:i])
                start = i + 2
        clauses.append(sentence[start:])
    units = [_trim(c) for c in clauses if numbers(c)]
    if not units:
        units = sentences
    units = [u for u in units if u]
    return [] if len(units) <= 1 else units


def _trim(clause: str) -> str:
    clause = clause.strip().rstrip(".;,").strip()
    for lead in ("and ", "or ", "but "):
        if clause.lower().startswith(lead):
            clause = clause[len(lead):]
    return clause


def break_down(item: Item, details: list[Claim], checks: list[CaseCheck]) -> tuple[list[Claim], list[Breakdown]]:
    """Apply the rules to every stem detail; return the unit claims to judge and what was broken down, and why."""
    audit = audit_sampled(item.id)
    units, breakdowns = [], []
    for claim in details:
        rules, reasons = _not_cleared(claim, checks)
        risky = high_risk(claim.quote)
        if risky:
            rules.append("high_risk")
            reasons.append(", ".join(risky))
        if audit:
            rules.append("audit")
            reasons.append("item is in the %d%% audit sample" % settings()[0])
        if not rules:
            continue
        made = []
        for n, text in enumerate(_units(claim.quote)):
            made.append(Claim(id="%s%s" % (claim.id, chr(ord("a") + n)), item_id=claim.item_id,
                              item_version=claim.item_version, part=claim.part, option=None, role=claim.role,
                              kind=claim.kind, topic=claim.topic, proposition=text, quote=text,
                              added_by="breakdown", parent_id=claim.id))
        units += made
        breakdowns.append(Breakdown(claim_id=claim.id, rules=sorted(set(rules)), reasons=reasons,
                                    unit_ids=[u.id for u in made]))
    return units, breakdowns


def low_confidence_waived() -> bool:
    """Rubric case_check.waive_low_confidence_when_cleared (default true)."""
    return bool(rubric_service.load_rubric().get("case_check", {}).get("waive_low_confidence_when_cleared", True))


def cleared(claim: Claim, checks: list[CaseCheck] | None) -> bool:
    """Every case check (two or more) ran and called this detail (or the detail it was split from)
    consistent, none with low confidence."""
    target = claim.parent_id or claim.id
    if not checks or len(checks) < 2 or any(c.outcome != "ok" for c in checks):
        return False
    for check in checks:
        v = next((x for x in check.verdicts if x.claim_id == target), None)
        if v is None or v.verdict != "consistent" or v.confidence == "low":
            return False
    return True


def routes_and_reasons(checks: list[CaseCheck], default_route: str) -> tuple[list[str], list[str]]:
    """Item routes and reasons. An inconsistent case detail reaches a person; a failed check does too."""
    _, route = settings()
    routes, reasons = [], []
    for check in checks:
        if check.outcome != "ok":
            routes.append(default_route)
            reasons.append("case check by %s failed: %s" % (check.reviewer, "; ".join(check.problems)))
            continue
        for v in check.verdicts:
            if v.verdict == "inconsistent":
                routes.append(route)
                reasons.append("case check: %s says %s is inconsistent (%s confidence): %s" % (
                    check.reviewer, v.claim_id.rsplit("-", 1)[-1], v.confidence, v.reason))
    return routes, reasons
