"""Item review pipeline: the order of stages and what happens when one fails.

Plain Python, not an LLM coordinator. Stages: code checks on the item text (dose and unit math,
age restrictions, reference status; no model), claim extraction, judging each claim against the evidence library,
then rubric routing in code. The blind answer pass and second reviewer arrive in step 4.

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
"""

import logging
from concurrent.futures import ThreadPoolExecutor

from agents import claim_extraction_agent, claim_judge_agent
from checks.citation_check import build_judgement
from checks import dose_check, reference_check, restriction_check, routing
from checks.claim_validation import build_claim_set
from schemas.claim_schema import Claim, ClaimSet
from schemas.judgement_schema import ClaimJudgement
from schemas.review_schema import ItemReview, UncheckedClaim
from schemas.item_schema import Item
from services import library_service, rubric_service
from tools.library_tools import ToolSession
from utils import llm_clients
from utils.config_loader import config
from utils.llm_errors import ModelOutputError, ModelRefusal
from utils.usage_tracker import UsageTracker

logger = logging.getLogger(__name__)

_ITEM_FAILURES = (ModelRefusal, ModelOutputError, *llm_clients.API_ERRORS)
DEFAULT_MAX_WORKERS = 4
DEFAULT_SCENARIO_BACKSTOP_MIN_TERMS = 3
# Words every patient description shares with guidance; they say nothing about whether a detail is checkable.
_DEMOGRAPHIC = frozenset("patient child children infant newborn girl boy year old month week day age "
                         "weigh weight kg".split())


def extract_claims(item: Item, tracker: UsageTracker, client=None) -> ClaimSet:
    """Run claim extraction for one item. Raises only LLMConfigError."""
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


def judge_claim(claim: Claim, tracker: UsageTracker, client) -> ClaimJudgement:
    """Judge one claim. Raises only LLMConfigError."""
    sha = claim_judge_agent.prompt_sha256()
    session = ToolSession(claim_judge_agent.AGENT)
    try:
        raw = claim_judge_agent.judge(claim, client, tracker, session)
    except _ITEM_FAILURES as exc:
        logger.error("claim judge failed for %s: %s: %s", claim.id, type(exc).__name__, exc)
        return ClaimJudgement(claim_id=claim.id, item_id=claim.item_id, outcome="failed",
                              problems=["judge call failed (%s): %s" % (type(exc).__name__, exc)],
                              library_version=library_service.library_version(),
                              tool_calls=session.trace, prompt_sha256=sha)
    judgement = build_judgement(claim, raw, session.seen_doc_ids, tool_calls=session.trace, prompt_sha256=sha)
    if judgement.outcome != "verified":
        logger.warning("judgement for %s is %s: %s", claim.id, judgement.outcome, "; ".join(judgement.problems))
    return judgement


def judge_claims(claims: list[Claim], tracker: UsageTracker, client=None) -> list[ClaimJudgement]:
    """Judge claims in parallel; results come back in the order of `claims`."""
    if not claims:
        return []
    if client is None:
        client = llm_clients.get_llm_client(claim_judge_agent.AGENT)
    workers = max(1, int(config.get("Pipeline:MaxWorkers", DEFAULT_MAX_WORKERS)))
    with ThreadPoolExecutor(max_workers=min(workers, len(claims))) as pool:
        return list(pool.map(lambda c: judge_claim(c, tracker, client), claims))


def select_for_judging(claims: list[Claim]) -> tuple[list[Claim], list[UncheckedClaim]]:
    """Split claims into those to judge and scenario details to skip.

    A scenario claim (a bare patient detail) is skipped only if no current library document
    shares at least Pipeline:ScenarioBackstopMinTerms terms with it. This code backstop costs
    nothing and catches care the extractor mislabelled as scenario: when in doubt, judge it.
    """
    min_terms = int(config.get("Pipeline:ScenarioBackstopMinTerms", DEFAULT_SCENARIO_BACKSTOP_MIN_TERMS))
    current = [d for d in library_service.load_library().documents if d.status != "retired"]
    to_judge, unchecked = [], []
    for claim in claims:
        if claim.kind != "scenario":
            to_judge.append(claim)
            continue
        text = "%s %s" % (claim.proposition, claim.quote)
        best = max(current, key=lambda d: library_service.overlap(text, d, _DEMOGRAPHIC), default=None)
        if best is not None and library_service.overlap(text, best, _DEMOGRAPHIC) >= min_terms:
            logger.info("%s is a scenario claim but matches %s; judging it anyway", claim.id, best.id)
            to_judge.append(claim)
        else:
            unchecked.append(UncheckedClaim(claim_id=claim.id, proposition=claim.proposition,
                                            reason="patient detail; no current library document matches it"))
    return to_judge, unchecked


def review_item(item: Item, tracker: UsageTracker, extract_client=None, judge_client=None) -> ItemReview:
    """Code checks, extraction, judging and routing for one item. Raises only LLMConfigError."""
    dose_findings = dose_check.check_item(item)
    restriction_findings = restriction_check.check_item(item)
    reference_findings = reference_check.check_item(item)
    claim_set = extract_claims(item, tracker, extract_client)
    to_judge, unchecked = select_for_judging(claim_set.claims)
    judgements = judge_claims(to_judge, tracker, judge_client)
    review = routing.review_item(item, claim_set, judgements, dose_findings, reference_findings,
                                 restriction_findings, unchecked)
    logger.info("%s v%d routed to %s (risk %s)", item.id, item.version, review.route, review.risk)
    return review


def review_items(items: list[Item], tracker: UsageTracker) -> list[ItemReview]:
    extract_client = llm_clients.get_llm_client(claim_extraction_agent.AGENT)
    judge_client = llm_clients.get_llm_client(claim_judge_agent.AGENT)
    return [review_item(item, tracker, extract_client, judge_client) for item in items]
