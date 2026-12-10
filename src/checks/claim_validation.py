"""Turns the extraction model's raw output into checked claims.

The model only proposes claims. Code decides everything that can be decided without judgment:
  - part and role come from the item's key, never from the model. A claim on the keyed option
    is "presented_as_correct"; on any other option it is "presented_as_wrong"; stem and
    rationale statements are asserted by the item, so they are "presented_as_correct".
  - the quote must be in the named part of the item, word for word.
  - the option letter must exist, and only option claims may carry one.
  - the topic must be in the rubric's claim_topics.
  - every option and a non-empty rationale must yield at least one claim (coverage).
  - kind follows the part: case_detail only from the stem, answer_choice only from an option.
    A kind the part cannot have becomes "assertion" (judged): when unsure, a claim is checked.
  - every patient profile fact must quote the stem word for word; one per field.

Nothing that fails a check is dropped: it is kept as a RejectedClaim and the set is marked
needs_review, so a person sees it.
"""

from pydantic import ValidationError

from checks.quote_check import quote_in_text
from schemas.claim_schema import Claim, ClaimSet, ExtractedClaim, ProfileFact, RejectedClaim
from schemas.item_schema import Item

PRESENTED_AS_CORRECT = "presented_as_correct"
PRESENTED_AS_WRONG = "presented_as_wrong"


def _part_text(item: Item, claim: ExtractedClaim) -> str:
    if claim.part == "stem":
        return item.stem
    if claim.part == "rationale":
        return item.rationale
    return item.options[claim.option]


def _check(item: Item, claim: ExtractedClaim, topics: set[str]) -> str | None:
    """Return why the claim is rejected, or None if it passes."""
    if claim.part == "option" and claim.option not in item.options:
        return "option %r is not one of the item's options %s" % (claim.option, sorted(item.options))
    if claim.part != "option" and claim.option:
        return "a %s claim must not name an option (got %r)" % (claim.part, claim.option)
    if claim.topic not in topics:
        return "topic %r is not in the rubric's claim_topics" % claim.topic
    if not claim.proposition.strip():
        return "empty proposition"
    if not quote_in_text(claim.quote, _part_text(item, claim)):
        return "quote is not in the item's %s word for word" % (
            "option %s" % claim.option if claim.part == "option" else claim.part)
    return None


def _to_claim(item: Item, claim: ExtractedClaim, number: int) -> Claim:
    if claim.part == "option":
        is_key = claim.option == item.key
        part, role, option = ("key" if is_key else "distractor"), (
            PRESENTED_AS_CORRECT if is_key else PRESENTED_AS_WRONG), claim.option
    else:
        part, role, option = claim.part, PRESENTED_AS_CORRECT, None
    # A kind the part cannot have is judged as an assertion: when unsure, a claim is checked, not skipped.
    kind = claim.kind
    if (kind == "case_detail" and part != "stem") or (kind == "answer_choice" and claim.part != "option"):
        kind = "assertion"
    return Claim(
        id="%s-v%d-C%02d" % (item.id, item.version, number),
        item_id=item.id,
        item_version=item.version,
        part=part,
        option=option,
        role=role,
        kind=kind,
        topic=claim.topic,
        proposition=claim.proposition.strip(),
        quote=claim.quote,
    )


def _profile(item: Item, raw_facts) -> tuple[list[ProfileFact], list[RejectedClaim]]:
    """Patient profile facts whose quote is in the stem, one per field. Bad ones are kept as rejected."""
    facts, rejected, seen = [], [], set()
    for index, raw in enumerate(raw_facts if isinstance(raw_facts, list) else []):
        raw_dict = raw if isinstance(raw, dict) else {"value": raw}
        try:
            fact = ProfileFact.model_validate(raw)
        except ValidationError as exc:
            rejected.append(RejectedClaim(index=index, reason="patient profile: bad shape: %s"
                                          % exc.errors()[0]["msg"], raw=raw_dict))
            continue
        if not quote_in_text(fact.quote, item.stem):
            rejected.append(RejectedClaim(index=index, reason="patient profile: %s quote is not in the stem word "
                                          "for word" % fact.field, raw=raw_dict))
        elif fact.field in seen:
            rejected.append(RejectedClaim(index=index, reason="patient profile: %s given twice" % fact.field,
                                          raw=raw_dict))
        else:
            seen.add(fact.field)
            facts.append(fact)
    return facts, rejected


def build_claim_set(item: Item, raw_output: dict, topics: list[str], prompt_sha256: str = "") -> ClaimSet:
    """Check the model's output for `item` and build the ClaimSet. Never raises on bad claims."""
    raw_claims = raw_output.get("claims") if isinstance(raw_output, dict) else None
    if not isinstance(raw_claims, list):
        return ClaimSet(item_id=item.id, item_version=item.version, status="failed",
                        problems=["model output has no 'claims' list"], prompt_sha256=prompt_sha256)

    topic_set = set(topics)
    claims: list[Claim] = []
    rejected: list[RejectedClaim] = []
    for index, raw in enumerate(raw_claims):
        raw_dict = raw if isinstance(raw, dict) else {"value": raw}
        try:
            extracted = ExtractedClaim.model_validate(raw)
        except ValidationError as exc:
            rejected.append(RejectedClaim(index=index, reason="bad shape: %s" % exc.errors()[0]["msg"],
                                          raw=raw_dict))
            continue
        reason = _check(item, extracted, topic_set)
        if reason:
            rejected.append(RejectedClaim(index=index, reason=reason, raw=raw_dict))
        else:
            claims.append(_to_claim(item, extracted, len(claims) + 1))

    profile, bad_profile = _profile(item, raw_output.get("patient_profile"))
    problems = []
    if bad_profile:
        problems.append("%d patient profile fact(s) rejected by code checks" % len(bad_profile))
    covered = {c.option for c in claims if c.option}
    for letter in sorted(item.options):
        if letter not in covered:
            problems.append("no claim for option %s" % letter)
    if item.rationale.strip() and not any(c.part == "rationale" for c in claims):
        problems.append("no claim from the rationale")
    if rejected:
        problems.append("%d claim(s) rejected by code checks" % len(rejected))

    if not claims:
        status = "failed"
        problems.append("no usable claims")
    else:
        status = "needs_review" if problems else "ok"
    return ClaimSet(item_id=item.id, item_version=item.version, status=status, claims=claims,
                    patient_profile=profile, rejected=rejected + bad_profile, problems=problems,
                    prompt_sha256=prompt_sha256)
