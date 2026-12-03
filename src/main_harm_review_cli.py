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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Patient harm review prototype (synthetic data only).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list-items", help="List items from the configured item source").set_defaults(func=cmd_list_items)
    smoke = sub.add_parser("smoke-test", help="LIVE: one tiny structured call per provider (costs tokens)")
    smoke.add_argument("--agent", choices=sorted(_SMOKE_AGENTS), help="test only this agent")
    smoke.set_defaults(func=cmd_smoke_test)
    args = parser.parse_args(argv)

    configure_logging()
    try:
        return args.func(args)
    except item_bank_service.ItemSourceError as exc:
        logger.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
