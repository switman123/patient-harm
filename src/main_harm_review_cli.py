"""Command-line entry point for the harm review prototype.

Logging is configured here and only here. Step 0.5 provides `list-items`, which proves config,
the item source and logging are wired; review commands arrive with build steps 1 onward.
The tool never edits or approves content: it reads items and reports findings.
"""

import argparse
import logging
import sys
from datetime import datetime

from services import item_bank_service
from utils.config_loader import config

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    log_dir = config.resolve_path(config.get("LogDirectory", "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / ("harm_review_%s.log" % datetime.now().strftime("%Y%m%d_%H%M%S"))
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(config.get("LogLevel", "INFO"))
    for handler in (logging.FileHandler(log_file, encoding="utf-8"), logging.StreamHandler()):
        handler.setFormatter(formatter)
        root.addHandler(handler)


def cmd_list_items(_args) -> int:
    for item in item_bank_service.load_items():
        print("%s  v%d  %-20s %s" % (item.id, item.version, item.category, item.stem[:70]))
    return 0


# A trivial, invented prompt: the smoke test proves connectivity and structured output only,
# so no item, comment or library text is ever sent by it.
_SMOKE_SYSTEM = "You are a connectivity check. Answer exactly as the schema requires."
_SMOKE_USER = "What is 2 + 3? Put the number in `answer` and one short sentence in `note`."
_SMOKE_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "integer"}, "note": {"type": "string"}},
    "required": ["answer", "note"],
    "additionalProperties": False,
}
# agent name -> why it is in the smoke test. Provider comes from config (AgentProviders / LLM:Provider).
_SMOKE_AGENTS = {"smoke_claude": "default provider (Claude)", "reviewer_b": "second-vendor reviewer"}


def cmd_smoke_test(args) -> int:
    """Make one LIVE structured-output call per configured provider. Costs a few tokens."""
    from utils import llm_clients
    from utils.llm_errors import LLMConfigError, ModelOutputError, ModelRefusal
    from utils.usage_tracker import UsageTracker

    tracker = UsageTracker()
    failures = 0
    agents = [args.agent] if args.agent else list(_SMOKE_AGENTS)
    for agent in agents:
        provider = llm_clients.get_provider(agent)
        model = llm_clients.get_agent_model(agent)
        print("\n[%s] %s -> provider=%s model=%s" % (agent, _SMOKE_AGENTS.get(agent, ""), provider, model))
        try:
            client = llm_clients.get_llm_client(agent)
            result = llm_clients.call_model(client, tracker, agent=agent, system=_SMOKE_SYSTEM,
                                            user=_SMOKE_USER, schema=_SMOKE_SCHEMA)
        except (LLMConfigError, ModelRefusal, ModelOutputError, *llm_clients.API_ERRORS) as exc:
            failures += 1
            logger.error("smoke test failed for %s: %s: %s", agent, type(exc).__name__, exc)
            print("  FAIL  %s: %s" % (type(exc).__name__, exc))
            continue
        ok = result.get("answer") == 5
        failures += 0 if ok else 1
        print("  %s  parsed=%s" % ("PASS" if ok else "WRONG", result))
    for rec in tracker.as_dicts():
        print("  usage %-13s served=%s in=%s out=%s %sms cost=$%.6f stop=%s" % (
            rec["agent"], rec["model"], rec["input_tokens"], rec["output_tokens"],
            rec["latency_ms"], rec["cost"], rec["stop"]))
    print("\n%s (%d of %d failed)" % ("ALL PASSED" if not failures else "FAILURES", failures, len(agents)))
    return 0 if not failures else 1


def cmd_extract_claims(args) -> int:
    """LIVE: extract claims from items. Exit 0 only if every item's ClaimSet is ok."""
    import json

    from pipelines import pipeline_item_review
    from utils.usage_tracker import UsageTracker

    items = item_bank_service.load_items() if args.all else [item_bank_service.get_item(i) for i in args.item_ids]
    tracker = UsageTracker()
    claim_sets = pipeline_item_review.extract_claims_for_items(items, tracker)
    if args.json:
        print(json.dumps([cs.model_dump() for cs in claim_sets], indent=2))
    else:
        for cs in claim_sets:
            print("\n%s v%d  status=%s  claims=%d  rejected=%d" % (
                cs.item_id, cs.item_version, cs.status, len(cs.claims), len(cs.rejected)))
            for c in cs.claims:
                where = "%s %s" % (c.part, c.option) if c.option else c.part
                print("  %-13s %-12s %-20s %s" % (c.id.rsplit("-", 1)[-1], where, c.role, "[%s] %s" % (
                    c.topic, c.proposition)))
            for r in cs.rejected:
                print("  REJECTED #%d: %s | %s" % (r.index, r.reason, r.raw))
            for p in cs.problems:
                print("  problem: %s" % p)
    print("\ncost=$%.4f over %d call(s)" % (tracker.total_cost, len(tracker.calls)), file=sys.stderr)
    return 0 if all(cs.status == "ok" for cs in claim_sets) else 1


def cmd_judge_claims(args) -> int:
    """LIVE: extract claims, then judge each against the library. Exit 0 only if all verified."""
    import json

    from pipelines import pipeline_item_review
    from utils.usage_tracker import UsageTracker

    items = item_bank_service.load_items() if args.all else [item_bank_service.get_item(i) for i in args.item_ids]
    tracker = UsageTracker()
    ok = True
    report = []
    for cs in pipeline_item_review.extract_claims_for_items(items, tracker):
        judgements = pipeline_item_review.judge_claims(cs.claims, tracker)
        ok = ok and cs.status == "ok" and all(j.outcome == "verified" for j in judgements)
        report.append({"claim_set": cs.model_dump(), "judgements": [j.model_dump() for j in judgements]})
        if args.json:
            continue
        print("\n%s v%d  extraction=%s  claims=%d" % (cs.item_id, cs.item_version, cs.status, len(cs.claims)))
        for p in cs.problems:
            print("  extraction problem: %s" % p)
        props = {c.id: c for c in cs.claims}
        for j in judgements:
            c = props[j.claim_id]
            where = "%s %s" % (c.part, c.option) if c.option else c.part
            print("  %-4s %-14s %-13s %-12s %s" % (j.claim_id.rsplit("-", 1)[-1], where, j.status or "-",
                                                   j.outcome, c.proposition))
            for cit in j.citations:
                print("       %s %s %s: \"%s\"%s" % ("ok " if cit.ok else "BAD", cit.doc_id, cit.doc_status,
                                                      cit.quote, "" if cit.ok else "  (%s)" % cit.reason))
            for p in j.problems:
                print("       problem: %s" % p)
    if args.json:
        print(json.dumps(report, indent=2))
    print("\ncost=$%.4f over %d call(s)" % (tracker.total_cost, len(tracker.calls)), file=sys.stderr)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Patient harm review prototype (synthetic data only).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list-items", help="List items from the configured item source").set_defaults(func=cmd_list_items)
    smoke = sub.add_parser("smoke-test", help="LIVE: one tiny structured call per provider (costs tokens)")
    smoke.add_argument("--agent", choices=sorted(_SMOKE_AGENTS), help="test only this agent")
    smoke.set_defaults(func=cmd_smoke_test)
    extract = sub.add_parser("extract-claims", help="LIVE: split items into claims tagged by part, role, topic")
    extract.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    extract.add_argument("--all", action="store_true", help="every item from the configured source")
    extract.add_argument("--json", action="store_true", help="print ClaimSets as JSON")
    extract.set_defaults(func=cmd_extract_claims)
    judge = sub.add_parser("judge-claims", help="LIVE: extract claims and judge each against the library")
    judge.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    judge.add_argument("--all", action="store_true", help="every item from the configured source")
    judge.add_argument("--json", action="store_true", help="print claim sets and judgements as JSON")
    judge.set_defaults(func=cmd_judge_claims)
    args = parser.parse_args(argv)
    if args.command in ("extract-claims", "judge-claims") and bool(args.all) == bool(args.item_ids):
        parser.error("%s needs either ITEM_ID(s) or --all, not both" % args.command)

    configure_logging()
    try:
        return args.func(args)
    except item_bank_service.ItemSourceError as exc:
        logger.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
