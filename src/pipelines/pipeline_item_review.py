"""Item review pipeline: the order of stages and what happens when one fails.

Plain Python, not an LLM coordinator. Stages so far: claim extraction (step 1), then judging
each claim against the evidence library (step 2). The blind answer pass, second reviewer and
routing are added in later build steps.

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
from checks.claim_validation import build_claim_set
from schemas.claim_schema import Claim, ClaimSet
from schemas.judgement_schema import ClaimJudgement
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
