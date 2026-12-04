"""Item review pipeline: the order of stages and what happens when one fails.

Plain Python, not an LLM coordinator. Step 1 has one stage, claim extraction; the blind
answer pass, claim judging and routing are added in later build steps.

Failure policy (hard rule: a failed or refused model call is never "no finding"):
  - A configuration error (missing key, bad provider) aborts the run: it is not about the
    item, and every item would fail the same way.
  - A model error, refusal or unusable output for one item gives that item a ClaimSet with
    status "failed" and the reason, and the run continues. A person reviews the item.
"""

import logging

from agents import claim_extraction_agent
from checks.claim_validation import build_claim_set
from schemas.claim_schema import ClaimSet
from schemas.item_schema import Item
from services import rubric_service
from utils import llm_clients
from utils.llm_errors import ModelOutputError, ModelRefusal
from utils.usage_tracker import UsageTracker

logger = logging.getLogger(__name__)

_ITEM_FAILURES = (ModelRefusal, ModelOutputError, *llm_clients.API_ERRORS)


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
