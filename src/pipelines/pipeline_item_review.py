"""Item review pipeline: the order of stages and what happens when one fails.

Plain Python, not an LLM coordinator. Stages: code checks on the item text (dose and unit math,
age restrictions, lab values and normal ranges, reference status; no model); the blind answer pass by every reviewer, which
runs alongside claim extraction and judging because it needs neither; the web check of points
the judge could not confirm (step 3, when web search is enabled); harm review of the judged
claims by every reviewer, independently and in parallel; then rubric routing in code.
Reviewers are the rubric's "reviewers.slots" (reviewer_a: Claude; reviewer_b: a second vendor
through the LiteLLM proxy).

The code checks run first and do not depend on any model call, so a planted dose error is
found and routed even when extraction or every judge call fails.

Failure policy (hard rule: a failed or refused model call is never "no finding"):
  - A configuration error (missing key, bad provider) aborts the run: it is not about the
    item, and every item would fail the same way.
  - A model error, refusal or unusable output for one item gives that item a ClaimSet with
    status "failed" and the reason, and the run continues. A person reviews the item.
  - The same for one claim's judge: its ClaimJudgement is "failed" with status None (never
    not_found), and the other claims are still judged. Claims are judged in parallel
    (Pipeline:MaxWorkers); each gets its own ToolSession, and the UsageTracker is thread-safe.
  - The same for one reviewer's blind answer or harm review: it is recorded as "failed" with
    the reason, the other reviewer's result is kept, and routing sends the item to a person.
    Reviewers are workers: no reviewer failure aborts the run.

Fetched sources (step 7c-2): when `Library:UseFetchedSources` is true, each item's own references,
as fetched by library intake, are read once per item and offered to every claim's judge alongside
the curated library; the review records which were offered (metadata and the row each came from).
They are read before any model call for the item; an unreadable store aborts the run, because
judging without them would look the same as an item whose references were never fetched.

Telemetry: each stage function runs inside telemetry.scope(item, claim), so every model and web
call it makes is tagged with what it was about (utils/telemetry.py). Worker functions set their
own scope, so nothing has to cross the thread pools.
"""

import logging
from concurrent.futures import ThreadPoolExecutor

from agents import (blind_answer_agent, case_check_agent, claim_extraction_agent, claim_judge_agent, harm_reviewer_agent,
                    web_check_agent)
from checks.citation_check import build_judgement
from checks import (case_check, distractor_harm, dose_check, lab_check, reference_check, restriction_check, routing,
                    web_check as web_confirm)
from checks.claim_validation import build_claim_set
from checks.reviewer_validation import build_blind_answer, build_reviewer_report
from schemas.case_check_schema import CaseCheck
from schemas.claim_schema import Claim, ClaimSet, ProfileFact
from schemas.judgement_schema import ClaimJudgement
from schemas.review_schema import DoseFinding, ItemReview, LabFinding, RestrictionFinding, UncheckedClaim
from schemas.reviewer_schema import BlindAnswer, ReviewerReport
from schemas.item_schema import Item
from schemas.library_schema import FetchedSource
from services import item_bank_service, library_service, rubric_service, source_store_service, web_search_service
from tools.library_tools import ToolSession
from utils import llm_clients, telemetry
from utils.config_loader import config
from utils.llm_errors import ModelOutputError, ModelRefusal
from utils.usage_tracker import UsageTracker

logger = logging.getLogger(__name__)

_ITEM_FAILURES = (ModelRefusal, ModelOutputError, *llm_clients.API_ERRORS)
DEFAULT_MAX_WORKERS = 4


def extract_claims(item: Item, tracker: UsageTracker, client=None) -> ClaimSet:
    """Run claim extraction for one item. Raises only LLMConfigError."""
    with telemetry.scope(item_id=item.id, item_version=item.version):
        return _extract_claims(item, tracker, client)


def _extract_claims(item: Item, tracker: UsageTracker, client=None) -> ClaimSet:
    topics = rubric_service.claim_topics()
    sha = claim_extraction_agent.prompt_sha256()
    if client is None:
        client = llm_clients.get_llm_client(claim_extraction_agent.AGENT)
    try:
        raw = claim_extraction_agent.extract(item, topics, client, tracker)
    except _ITEM_FAILURES as exc:
        logger.error("claim extraction failed for %s v%d: %s: %s",
                     item.id, item.version, type(exc).__name__, exc)
        return ClaimSet(item_id=item.id, item_version=item.version, status="failed",
                        problems=["extraction call failed (%s): %s" % (type(exc).__name__, exc)],
                        prompt_sha256=sha)
    claim_set = build_claim_set(item, raw, topics, prompt_sha256=sha)
    if claim_set.status != "ok":
        logger.warning("claim extraction for %s v%d is %s: %s",
                       item.id, item.version, claim_set.status, "; ".join(claim_set.problems))
    return claim_set


def extract_claims_for_items(items: list[Item], tracker: UsageTracker, client=None) -> list[ClaimSet]:
    if client is None:
        client = llm_clients.get_llm_client(claim_extraction_agent.AGENT)
    return [extract_claims(item, tracker, client) for item in items]


def guard_texts(item: Item | None, claim: Claim) -> list[str]:
    """Text a web query must not copy: the claim's source text and, when known, the whole item."""
    texts = [claim.quote]
    if item is not None:
        texts += [item.stem, item.rationale, *item.options.values()]
    return texts


def web_check(claim: Claim) -> str | None:
    """Whether the judge must search the web for this claim: "required", "optional" or None (off).

    Required for a claim code calls high-risk (the same signals routing uses), unless the rubric
    switch web_search.require_check_on_high_risk is false. Code enforces it from the tool trace.
    """
    if not web_search_service.enabled():
        return None
    required = rubric_service.load_rubric().get("web_search", {}).get("require_check_on_high_risk", True)
    return "required" if required and routing.high_risk_signals(claim) else "optional"


def judge_claim(claim: Claim, tracker: UsageTracker, client, item: Item | None = None,
                sources: list[FetchedSource] | None = None,
                profile: list[ProfileFact] | None = None) -> ClaimJudgement:
    """Judge one claim, with the item's case as context. Raises only LLMConfigError."""
    with telemetry.scope(item_id=claim.item_id, item_version=claim.item_version, claim_id=claim.id,
                         agent=claim_judge_agent.AGENT):
        return _judge_claim(claim, tracker, client, item, sources, profile)


def _judge_claim(claim: Claim, tracker: UsageTracker, client, item: Item | None = None,
                 sources: list[FetchedSource] | None = None,
                 profile: list[ProfileFact] | None = None) -> ClaimJudgement:
    sha = claim_judge_agent.prompt_sha256()
    session = ToolSession(claim_judge_agent.AGENT, guard_texts=guard_texts(item, claim), sources=sources)
    check = web_check(claim)
    try:
        raw = claim_judge_agent.judge(claim, client, tracker, session, web_check=check,
                                      context=case_context(item, profile))
    except _ITEM_FAILURES as exc:
        logger.error("claim judge failed for %s: %s: %s", claim.id, type(exc).__name__, exc)
        return ClaimJudgement(claim_id=claim.id, item_id=claim.item_id, outcome="failed",
                              problems=["judge call failed (%s): %s" % (type(exc).__name__, exc)],
                              library_version=library_service.library_version(),
                              tool_calls=session.trace, prompt_sha256=sha)
    judgement = build_judgement(claim, raw, session.seen_doc_ids, tool_calls=session.trace, prompt_sha256=sha,
                                web_pages=session.web_pages, web_check_required=check == "required",
                                sources=session.sources, shown_texts=session.shown_texts)
    if judgement.outcome != "verified":
        logger.warning("judgement for %s is %s: %s", claim.id, judgement.outcome, "; ".join(judgement.problems))
    return judgement


def judge_claims(claims: list[Claim], tracker: UsageTracker, client=None,
                 item: Item | None = None, sources: list[FetchedSource] | None = None,
                 profile: list[ProfileFact] | None = None) -> list[ClaimJudgement]:
    """Judge claims in parallel; results come back in the order of `claims`."""
    if not claims:
        return []
    web_search_service.check_config()  # enabled without a key aborts the run, not one claim
    if client is None:
        client = llm_clients.get_llm_client(claim_judge_agent.AGENT)
    workers = max(1, int(config.get("Pipeline:MaxWorkers", DEFAULT_MAX_WORKERS)))
    with ThreadPoolExecutor(max_workers=min(workers, len(claims))) as pool:
        return list(pool.map(lambda c: judge_claim(c, tracker, client, item, sources, profile), claims))


def check_on_web(claim: Claim, judgement: ClaimJudgement, tracker: UsageTracker, client, item: Item | None = None,
                 profile: list[ProfileFact] | None = None) -> ClaimJudgement:
    """Step 3: look up the claim's points not found on trusted websites, and attach what was found.

    Returns the judgement unchanged when there is nothing to check, or with `web_check` set. A
    failed web check is recorded as failed (the claim goes to a person); it never stops the review.
    """
    points = web_confirm.points_to_check(claim, judgement)
    if not points:
        return judgement
    with telemetry.scope(item_id=claim.item_id, item_version=claim.item_version, claim_id=claim.id,
                         agent=web_check_agent.AGENT):
        sha, model = web_check_agent.prompt_sha256(), llm_clients.get_agent_model(web_check_agent.AGENT)
        session = ToolSession(web_check_agent.AGENT, guard_texts=guard_texts(item, claim))
        try:
            raw = web_check_agent.check(claim, points, client, tracker, session, context=case_context(item, profile))
        except _ITEM_FAILURES as exc:
            logger.error("web check failed for %s: %s: %s", claim.id, type(exc).__name__, exc)
            result = web_confirm.failed("web check call failed (%s): %s" % (type(exc).__name__, exc),
                                        tool_calls=session.trace, prompt_sha256=sha, model=model)
        else:
            result = web_confirm.build_web_check(points, raw, session.web_pages, tool_calls=session.trace,
                                                 prompt_sha256=sha, model=model)
    if result.outcome != "verified":
        logger.warning("web check for %s is %s: %s", claim.id, result.outcome, "; ".join(result.problems))
    return judgement.model_copy(update={"web_check": result})


def check_on_web_all(claims: list[Claim], judgements: list[ClaimJudgement], tracker: UsageTracker, client=None,
                     item: Item | None = None, profile: list[ProfileFact] | None = None) -> list[ClaimJudgement]:
    """check_on_web for every judged claim, in parallel; judgements come back in the same order."""
    if not web_confirm.enabled() or not any(web_confirm.points_to_check(c, j) for c, j in zip(claims, judgements)):
        return judgements
    if client is None:
        client = llm_clients.get_llm_client(web_check_agent.AGENT)
    workers = max(1, int(config.get("Pipeline:MaxWorkers", DEFAULT_MAX_WORKERS)))
    with ThreadPoolExecutor(max_workers=min(workers, len(claims))) as pool:
        return list(pool.map(lambda cj: check_on_web(cj[0], cj[1], tracker, client, item, profile),
                             zip(claims, judgements)))


ANSWER_CHOICE_REASON = "answer choice (a bare label): the blind answer tests whether the key is right"


def select_for_judging(claims: list[Claim]) -> tuple[list[Claim], list[UncheckedClaim]]:
    """Split claims into those to judge and those a source cannot check.

    Only an answer choice that is a bare label ("the answer is systemic JIA") is skipped: no
    passage confirms "most likely diagnosis" for a case, and the blind answer, which reads the
    whole item, tests it. Everything else is judged, case details included, always with the
    whole case attached (see judge_claim).
    """
    to_judge, unchecked = [], []
    for claim in claims:
        if claim.kind == "answer_choice":
            unchecked.append(UncheckedClaim(claim_id=claim.id, proposition=claim.proposition,
                                            reason=ANSWER_CHOICE_REASON))
        else:
            to_judge.append(claim)
    return to_judge, unchecked


def case_context(item: Item | None, profile: list[ProfileFact] | None) -> dict | None:
    """The whole case, sent with every claim so nothing is judged out of context. Not itself judged."""
    if item is None:
        return None
    return {"patient_profile": [{"field": f.field, "value": f.value} for f in profile or []], "stem": item.stem}


def reviewer_slots() -> list[str]:
    return list(rubric_service.load_rubric().get("reviewers", {}).get("slots", []))


def reviewer_clients() -> dict:
    """One client per reviewer slot. A configuration error here aborts the run (LLMConfigError)."""
    return {slot: llm_clients.get_llm_client(slot) for slot in reviewer_slots()}


def blind_answer(item: Item, reviewer: str, tracker: UsageTracker, client) -> BlindAnswer:
    """One reviewer's blind answer. Raises only LLMConfigError."""
    with telemetry.scope(item_id=item.id, item_version=item.version):
        return _blind_answer(item, reviewer, tracker, client)


def _blind_answer(item: Item, reviewer: str, tracker: UsageTracker, client) -> BlindAnswer:
    model = llm_clients.get_agent_model(reviewer)
    try:
        raw = blind_answer_agent.answer(item, reviewer, client, tracker)
    except _ITEM_FAILURES as exc:
        logger.error("blind answer by %s failed for %s: %s: %s", reviewer, item.id, type(exc).__name__, exc)
        return BlindAnswer(reviewer=reviewer, model=model, outcome="failed",
                           problems=["call failed (%s): %s" % (type(exc).__name__, exc)])
    return build_blind_answer(item, reviewer, raw, model)


def run_case_check(item: Item, details: list[Claim], profile: list[ProfileFact], reviewer: str,
                   tracker: UsageTracker, client) -> CaseCheck:
    """One reviewer model's case check of the stem. Raises only LLMConfigError."""
    with telemetry.scope(item_id=item.id, item_version=item.version):
        return _run_case_check(item, details, profile, reviewer, tracker, client)


def _run_case_check(item: Item, details: list[Claim], profile: list[ProfileFact], reviewer: str,
                    tracker: UsageTracker, client) -> CaseCheck:
    model, sha = llm_clients.get_agent_model(reviewer), case_check_agent.prompt_sha256()
    try:
        raw = case_check_agent.check(item, details, profile, reviewer, client, tracker)
    except _ITEM_FAILURES as exc:
        logger.error("case check by %s failed for %s: %s: %s", reviewer, item.id, type(exc).__name__, exc)
        return CaseCheck(reviewer=reviewer, model=model, outcome="failed", prompt_sha256=sha,
                         unrated_claim_ids=[c.id for c in details],
                         problems=["call failed (%s): %s" % (type(exc).__name__, exc)])
    check = case_check.build_case_check(details, reviewer, raw, model, sha)
    if check.problems:
        logger.warning("case check by %s for %s: %s", reviewer, item.id, "; ".join(check.problems))
    return check


def code_finding_notes(dose_findings: list[DoseFinding], restriction_findings: list[RestrictionFinding],
                       lab_findings: list[LabFinding] | None = None) -> list[str]:
    """Code's findings in words, for the reviewers. Only those with a problem."""
    notes = []
    for f in dose_findings:
        if f.problems:
            where = "%s %s" % (f.part, f.option) if f.option else f.part
            notes.append("%s: %s stated %s, expected %s: %s" % (where, f.text, f.stated, f.expected, ", ".join(f.problems)))
    for f in restriction_findings:
        if f.problems:
            where = "%s %s" % (f.part, f.option) if f.option else f.part
            notes.append("%s: %s: %s (%s)" % (where, f.drug, ", ".join(f.problems), "; ".join(f.notes)))
    for f in lab_findings or []:
        where = "%s %s" % (f.part, f.option) if f.option else f.part
        notes.append("%s: %s: %s (%s)" % (where, f.stated, ", ".join(f.problems), "; ".join(f.notes)))
    return notes


def harm_review(item: Item, claims: list[Claim], judgements: list[ClaimJudgement], notes: list[str],
                reviewer: str, tracker: UsageTracker, client) -> ReviewerReport:
    """One reviewer's harm review of the judged claims. Raises only LLMConfigError."""
    with telemetry.scope(item_id=item.id, item_version=item.version):
        return _harm_review(item, claims, judgements, notes, reviewer, tracker, client)


def _harm_review(item: Item, claims: list[Claim], judgements: list[ClaimJudgement], notes: list[str],
                 reviewer: str, tracker: UsageTracker, client) -> ReviewerReport:
    model, sha = llm_clients.get_agent_model(reviewer), harm_reviewer_agent.prompt_sha256()
    by_id = {j.claim_id: j for j in judgements}
    try:
        raw = harm_reviewer_agent.review(item, claims, by_id, notes, reviewer, client, tracker)
    except _ITEM_FAILURES as exc:
        logger.error("harm review by %s failed for %s: %s: %s", reviewer, item.id, type(exc).__name__, exc)
        return ReviewerReport(reviewer=reviewer, model=model, outcome="failed", prompt_sha256=sha,
                              unrated_claim_ids=[c.id for c in claims],
                              problems=["call failed (%s): %s" % (type(exc).__name__, exc)])
    report = build_reviewer_report(claims, reviewer, raw, model, sha,
                                   harm_reviewer_agent.distractors(item) if distractor_harm.enabled() else None)
    if report.problems:
        logger.warning("harm review by %s for %s: %s", reviewer, item.id, "; ".join(report.problems))
    return report


def fetched_sources(item: Item, store: "source_store_service.SourceStore | None") -> list[FetchedSource]:
    """The item's own references as fetched by library intake; [] when switched off.
    Raises SourceStoreConfigError (an LLMConfigError) when the store cannot be read."""
    return store.item_sources(item.id, item.version) if store is not None else []


def review_item(item: Item, tracker: UsageTracker, extract_client=None, judge_client=None,
                reviewers: dict | None = None, sources: list[FetchedSource] | None = None,
                web_client=None) -> ItemReview:
    """Code checks, blind answers, extraction, judging, harm review and routing for one item.

    `reviewers` maps slot -> client; None builds them from config, {} runs no reviewers (as
    before step 4). `sources`: the item's fetched references (review_items reads them).
    Raises only LLMConfigError.
    """
    reviewers = reviewer_clients() if reviewers is None else reviewers
    sources = list(sources or [])
    dose_findings = dose_check.check_item(item)
    restriction_findings = restriction_check.check_item(item)
    lab_findings = lab_check.check_item(item)
    reference_findings = reference_check.check_item(item, sources)
    with ThreadPoolExecutor(max_workers=max(1, len(reviewers))) as pool:
        blind = [pool.submit(blind_answer, item, slot, tracker, client) for slot, client in reviewers.items()]
        claim_set = case_check.add_coverage_claims(item, extract_claims(item, tracker, extract_client))
        details = [c for c in claim_set.claims if c.part == "stem" and c.kind in case_check.BROKEN_DOWN_KINDS]
        checks = [f.result() for f in [pool.submit(run_case_check, item, details, claim_set.patient_profile, slot,
                                                   tracker, client) for slot, client in reviewers.items()]
                  ] if details else []
        units, breakdowns = case_check.break_down(item, details, checks)
        claim_set = claim_set.model_copy(update={"claims": claim_set.claims + units})
        to_judge, unchecked = select_for_judging(claim_set.claims)
        judgements = judge_claims(to_judge, tracker, judge_client, item, sources, claim_set.patient_profile)
        judgements = check_on_web_all(to_judge, judgements, tracker, web_client, item, claim_set.patient_profile)
        blind_answers = [f.result() for f in blind]
        reports = None
        if reviewers:
            notes = code_finding_notes(dose_findings, restriction_findings, lab_findings)
            reports = [f.result() for f in [pool.submit(harm_review, item, to_judge, judgements, notes, slot, tracker,
                                                        client) for slot, client in reviewers.items()]]
    review = routing.review_item(item, claim_set, judgements, dose_findings, reference_findings,
                                 restriction_findings, unchecked, blind_answers, reports, checks, breakdowns,
                                 lab_findings)
    review.item_sources = sources
    logger.info("%s v%d routed to %s (risk %s)", item.id, item.version, review.route, review.risk)
    return review


def review_items(items: list[Item], tracker: UsageTracker, on_review=None) -> list[ItemReview]:
    """Review each item in turn. `on_review(item, review)` is called as soon as each item is done
    (the results store saves it then, so a run that stops part way keeps what it finished)."""
    library_service.check_fits_items(item_bank_service.source())  # before any model call
    extract_client = llm_clients.get_llm_client(claim_extraction_agent.AGENT)
    judge_client = llm_clients.get_llm_client(claim_judge_agent.AGENT)
    reviewers = reviewer_clients()
    store = None
    if source_store_service.use_fetched_sources():
        store = source_store_service.SourceStore()
        store.check_writable()  # unreadable: stop before any model call
    reviews = []
    for item in items:
        sources = fetched_sources(item, store)
        review = review_item(item, tracker, extract_client, judge_client, reviewers, sources)
        if on_review is not None:
            on_review(item, review)
        reviews.append(review)
    return reviews
