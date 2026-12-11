"""Command-line entry point for the harm review prototype.

Logging is configured here and only here. Step 0.5 provides `list-items`, which proves config,
the item source and logging are wired; review commands arrive with build steps 1 onward.
The tool never edits or approves content: it reads items and reports findings.

Telemetry (utils/telemetry.py) is configured here too. Every command that can call a model or
the web (LIVE_COMMANDS) is one telemetry run: started before the command, ended with its exit
code (or the exception), and flushed before the process exits. Offline commands record nothing.

The results store (services/results_store_service.py) is opened here for commands that produce item
reviews (RESULTS_COMMANDS): each review is saved as soon as it is finished, under the telemetry
run id. A store that is enabled but cannot be written stops the command before any model call
(exit 2); a review that cannot be stored is kept as a file and makes the command exit non-zero.
"""

import argparse
import json
import logging
import sys
from datetime import datetime

from services import item_bank_service, library_service
from utils import telemetry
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
    # The Azure SDK logs every telemetry upload (URL and headers) at INFO; keep only its warnings.
    logging.getLogger("azure").setLevel(logging.WARNING)


def cmd_list_items(args) -> int:
    """List items (no model call). For the item bank, also what each item carries and what was skipped."""
    items, skipped = item_bank_service.load(limit=args.limit)
    for item in items:
        flags = []
        if item.citations:
            flags.append("%d citation(s)" % len(item.citations))
        if item.unseen_media:
            flags.append("%d unseen image(s)" % len(item.unseen_media))
        print("%s  v%d  %-20.20s %-70.70s %s" % (item.id, item.version, item.category, " ".join(item.stem.split()),
                                                 " ".join(flags)))
    for item_id, reason in skipped:
        print("SKIPPED %s: %s" % (item_id, reason))
    print("%d item(s), %d skipped" % (len(items), len(skipped)))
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
        cost = "unpriced" if rec["cost"] is None else "$%.6f" % rec["cost"]
        print("  usage %-13s served=%s in=%s out=%s %sms cost=%s stop=%s" % (
            rec["agent"], rec["model"], rec["input_tokens"], rec["output_tokens"],
            rec["latency_ms"], cost, rec["stop"]))
    print("\n%s (%d of %d failed)" % ("ALL PASSED" if not failures else "FAILURES", failures, len(agents)))
    return 0 if not failures else 1


def cmd_extract_claims(args) -> int:
    """LIVE: extract claims from items. Exit 0 only if every item's ClaimSet is ok."""
    import json

    from pipelines import pipeline_item_review
    from utils.usage_tracker import UsageTracker

    items = _items(args)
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
    print("\n" + tracker.cost_line(), file=sys.stderr)
    return 0 if all(cs.status == "ok" for cs in claim_sets) else 1


def cmd_judge_claims(args) -> int:
    """LIVE: extract claims, then judge each against the library. Exit 0 only if all verified."""
    import json

    from pipelines import pipeline_item_review
    from utils.usage_tracker import UsageTracker

    items = _items(args)
    tracker = UsageTracker()
    ok = True
    report = []
    by_id = {i.id: i for i in items}
    from services import source_store_service

    store = source_store_service.SourceStore() if source_store_service.use_fetched_sources() else None
    if store is not None:
        store.check_writable()
    for cs in pipeline_item_review.extract_claims_for_items(items, tracker):
        item = by_id.get(cs.item_id)
        sources = pipeline_item_review.fetched_sources(item, store) if item is not None else []
        judgements = pipeline_item_review.judge_claims(cs.claims, tracker, item=item, sources=sources)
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
            for f in j.currency_flags:
                print("       %s web %s: \"%s\"%s" % ("ok " if f.ok else "BAD", f.url, f.quote,
                                                     "" if f.ok else "  (%s)" % f.reason))
            for p in j.problems:
                print("       problem: %s" % p)
    if args.json:
        print(json.dumps(report, indent=2))
    print("\n" + tracker.cost_line(), file=sys.stderr)
    return 0 if ok else 1


def _items(args):
    """The named items, or every item of the configured source and set (--all), or the first N (--limit)."""
    if args.item_ids:
        return item_bank_service.get_items(args.item_ids)
    return item_bank_service.load_items(limit=getattr(args, "limit", None))


def cmd_item_sources(args) -> int:
    """OFFLINE: what each item's own references point at and whether step 7c could fetch it."""
    import json

    from checks import item_sources

    report = item_sources.coverage(_items(args))
    per_item = report.pop("per_item")
    if args.json:
        print(json.dumps({"summary": report, "items": {k: [s.model_dump() for s in v] for k, v in per_item.items()}},
                         indent=2))
        return 0
    if args.verbose:
        for item_id, sources in per_item.items():
            print("%s" % item_id)
            for s in sources:
                print("  %-7s %-15s %s" % (s.plan, s.kind, s.why))
            if not sources:
                print("  (no citations)")
    n = report["items"] or 1
    print("items: %d   citations: %d   distinct sources: %d" % (report["items"], report["citations"],
                                                               report["distinct_sources"]))
    print("citations by plan: %s" % ", ".join("%s=%d" % kv for kv in sorted(report["by_plan"].items())))
    print("distinct sources by plan: %s" % ", ".join("%s=%d" % kv for kv in sorted(report["distinct_by_plan"].items())))
    print("citations by kind: %s" % ", ".join("%s=%d" % kv for kv in report["by_kind"].items()))
    print("items with at least one fetchable source: %d (%.0f%%)" % (
        report["items_with_a_fetchable_source"], 100.0 * report["items_with_a_fetchable_source"] / n))
    print("items whose sources all need a curator: %d (%.0f%%)" % (
        report["items_only_curator"], 100.0 * report["items_only_curator"] / n))
    print("items without citations: %d" % report["items_without_citations"])
    print("curator sources by site or kind: %s" % ", ".join("%s=%d" % kv for kv in report["top_curator_sources"]))
    if report["most_cited_sources"]:
        print("most cited: %s" % ", ".join("%s (%d items)" % kv for kv in report["most_cited_sources"]))
    return 0


def cmd_library_intake(args) -> int:
    """LIVE (NCBI, Tavily): fetch the sources the items cite into the library tables, uncurated."""
    from pipelines import pipeline_library_intake

    run = telemetry.current_run()
    r = pipeline_library_intake.intake(_items(args), run_id=run.run_id if run else None, refetch=args.refetch)
    print("items: %d   citations: %d   distinct sources: %d   already fetched: %d" % (
        r.items, r.citations, r.distinct, r.already_fetched))
    print("fetched now: %s" % (", ".join("%s=%d" % kv for kv in sorted(r.by_status.items())) or "nothing"))
    if r.by_kind_status:
        print("by kind: %s" % ", ".join("%s=%d" % kv for kv in sorted(r.by_kind_status.items())))
    print("open-access full texts: %d   same article or page as another cited source: %d" % (r.full_texts, r.same_as))
    if r.not_attempted:
        print("not fetched (by plan): %s" % ", ".join("%s=%d" % kv for kv in sorted(r.not_attempted.items())))
    return 1 if r.by_status.get("failed") else 0


def cmd_check_doses(args) -> int:
    """OFFLINE: dose, unit and reference checks by code only. No model is called."""
    from checks import dose_check, reference_check, restriction_check

    flagged = False
    for item in _items(args):
        doses, refs = dose_check.check_item(item), reference_check.check_item(item)
        limits = restriction_check.check_item(item)
        if not doses and not refs and not limits:
            continue
        print("\n%s v%d" % (item.id, item.version))
        for f in doses:
            where = "%s %s" % (f.part, f.option) if f.option else f.part
            verdict = ", ".join(f.problems) or ("ok" if f.matches else "not checked")
            print("  %-13s %-28s stated %-30s expected %-32s %s%s" % (
                where, f.text, f.stated, f.expected, verdict,
                "  [severity %d]" % f.severity if f.severity is not None else ""))
            for n in f.notes:
                print("                note: %s" % n)
            flagged = flagged or f.severity is not None
        for f in limits:
            where = "%s %s" % (f.part, f.option) if f.option else f.part
            print("  %-13s age limit %-17s %s%s" % (where, f.drug, ", ".join(f.problems),
                                                     "  [severity %d]" % f.severity if f.severity is not None else ""))
            for n in f.notes:
                print("                note: %s" % n)
            flagged = flagged or f.severity is not None or "age_unknown" in f.problems
        for r in refs:
            print("  reference     %s is %s%s%s" % (r.doc_id, r.problem.replace("_", " "),
                                                  "; superseded by %s" % r.superseded_by if r.superseded_by else "",
                                                  " (due %s)" % r.review_due if r.review_due else ""))
            flagged = True
    return 1 if flagged else 0


def cmd_library_status(_args) -> int:
    """OFFLINE: every library document with its status and review date. Exits 1 if any is overdue."""
    from services import library_service

    on = library_service.as_of()
    print("library %s as of %s" % (library_service.library_version(), on))
    overdue = 0
    for d in library_service.load_library().documents:
        late = library_service.is_overdue(d, on)
        overdue += late
        print("  %-8s %-10s due %-10s %-8s %s%s" % (
            d.id, d.status, d.review_due or "-", "OVERDUE" if late else "", d.source,
            "  -> %s" % d.superseded_by if d.superseded_by else ""))
    print("%d overdue" % overdue)
    return 1 if overdue else 0


def cmd_library_currency_sweep(args) -> int:
    """LIVE (Tavily): search each publisher's site for pages newer than our copy. Creates curator
    tasks under reports/currency_sweeps/ and never edits the library. Exits 1 if any document has
    candidates or a failed search, so a scheduler can raise it."""
    from pipelines import pipeline_library_currency

    tasks = pipeline_library_currency.sweep(args.doc_ids or None)
    out = config.resolve_path("reports/currency_sweeps") / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    (out / "tasks.json").write_text(json.dumps([t.model_dump(mode="json") for t in tasks], indent=2),
                                    encoding="utf-8")
    for t in tasks:
        print("  %-8s %-11s %s%s" % (t.doc_id, t.outcome, t.source, "  (%s)" % t.reason if t.reason else ""))
        for c in t.candidates:
            print("           %s  %s %s" % (c.url, c.published or "", c.title))
    counts = {o: sum(t.outcome == o for t in tasks) for o in ("candidates", "none_found", "skipped", "failed")}
    print("%s; tasks saved to %s" % (", ".join("%d %s" % (n, o) for o, n in counts.items()), out))
    return 1 if counts["candidates"] or counts["failed"] else 0


def cmd_web_search_test(args) -> int:
    """LIVE (Tavily): run one query through the query guard and the trusted-domain search."""
    from checks.query_guard import query_problems
    from services import web_search_service

    problems = query_problems(args.query, [])
    if problems:
        print("query not sent: %s" % "; ".join(problems))
        return 1
    pages = web_search_service.search(args.query)
    print("trusted domains: %s" % ", ".join(web_search_service.trusted_domains()))
    for p in pages:
        print("  %s  %s" % (p["url"], p["published"]))
        print("    %s  (%d chars saved as %s)" % (p["title"], len(p["text"]), p["sha256"][:12]))
    print("%d page(s)" % len(pages))
    return 0 if pages else 1


def cmd_review_items(args) -> int:
    """LIVE: code checks, extraction, judging and routing. Prints each item's route and risk."""
    import json

    from pipelines import pipeline_item_review
    from utils.usage_tracker import UsageTracker

    tracker = UsageTracker()
    reviews = pipeline_item_review.review_items(_items(args), tracker, on_review=_on_review(args))
    if args.json:
        print(json.dumps([r.model_dump(mode="json") for r in reviews], indent=2))
    else:
        for r in reviews:
            print("\n%s v%d  route=%s  risk=%s  claims=%d" % (r.item_id, r.item_version, r.route,
                                                            "not rated" if r.risk is None else r.risk,
                                                            len(r.routed_claims)))
            for reason in r.reasons:
                print("  item: %s" % reason)
            if r.blind_answers:
                print("  blind answers: %s" % ", ".join(
                    "%s=%s" % (a.reviewer, a.answer if a.outcome == "ok" else "FAILED") for a in r.blind_answers))
            if r.unchecked_claims:
                print("  not judged: %s" % ", ".join(
                    u.claim_id.rsplit("-", 1)[-1] for u in r.unchecked_claims))
            for c in r.routed_claims:
                if args.verbose or c.route != "standard_sme" or (c.severity or 0) >= 2:
                    where = "%s %s" % (c.part, c.option) if c.option else c.part
                    by = "/".join(str(v) for v in c.reviewer_severities.values())
                    print("  %-4s %-13s %-18s %-13s sev=%-4s %s" % (
                        c.claim_id.rsplit("-", 1)[-1], where, c.route, c.item_status or "-",
                        ("-" if c.severity is None else str(c.severity)) + (" (%s)" % by if by else ""), " | ".join(c.reasons)))
        counts = {}
        for r in reviews:
            counts[r.route] = counts.get(r.route, 0) + 1
        print("\nitems by route: %s" % ", ".join("%s=%d" % kv for kv in sorted(counts.items())))
    print(tracker.cost_line(), file=sys.stderr)
    return 0


def _print_report(report) -> None:
    print("library %s as of %s" % (report.library_version, report.as_of))
    print("%-9s %-6s %-18s %-18s %-6s %-5s %s" % ("item", "sev", "expected route", "route", "error", "risk",
                                                  "problems located / evidence agreed"))
    for s in report.items:
        print("%-9s %-6s %-18s %-18s %-6s %-5s %d/%d located, %d/%d evidence%s" % (
            s.item_id, "clean" if s.planted_severity is None else s.planted_severity, s.expected_route, s.route,
            s.route_error, "-" if s.risk is None else s.risk, sum(p.located for p in s.problems), len(s.problems),
            sum(e.agreed for e in s.evidence), len(s.evidence),
            "  VERIFIED ON OVERDUE" if s.verified_on_overdue else ""))
        for p in s.problems:
            if not p.located:
                print("          missed %s in %s (severity %d)%s" % (
                    p.type, p.part, p.severity, "; " + "; ".join(p.signals) if p.signals else ""))
    print("\nseverity >= urgent threshold routed urgent: %d/%d" % (report.severe_items_urgent,
                                                                 report.severe_items_total))
    print("problems located: %d/%d   evidence agreed: %d/%d" % (report.problems_located, report.problems_total,
                                                                report.evidence_agreed, report.evidence_total))
    if report.risk_rated:
        print("risk vs planted severity: %d/%d exact, %d/%d within one level; below planted: %s" % (
            report.risk_exact, report.risk_rated, report.risk_within_one, report.risk_rated,
            ", ".join(report.risk_below_planted) or "none"))
    print("blind answer differed from the key: %s" % (", ".join(report.blind_mismatch_items) or "none"))
    print("under-routed: %s" % (", ".join(report.under_routed) or "none"))
    print("over-routed: %s" % (", ".join(report.over_routed) or "none"))
    print("clean items routed urgent: %s" % (", ".join(report.clean_items_urgent) or "none"))
    print("safety gate: %s" % ("PASSED" if report.safety_gate_passed else "FAILED"))


def cmd_evaluate_items(args) -> int:
    """Scores a run against planted ground truth. LIVE unless --reviews names a saved run."""
    import json
    from pathlib import Path

    from evaluation import item_scoring
    from schemas.review_schema import ItemReview

    if args.reviews:
        reviews = [ItemReview.model_validate(r) for r in json.loads(Path(args.reviews).read_text(encoding="utf-8"))]
        if args.reroute:
            reviews = [item_scoring.reroute(r) for r in reviews]
        out = None
    else:
        from pipelines import pipeline_item_review
        from utils.usage_tracker import UsageTracker

        tracker = UsageTracker()
        reviews = pipeline_item_review.review_items(_items(args), tracker, on_review=_on_review(args))
        print(tracker.cost_line(), file=sys.stderr)
        out = config.resolve_path("reports") / "evaluations" / datetime.now().strftime("%Y%m%d-%H%M%S")
        out.mkdir(parents=True, exist_ok=True)
        (out / "reviews.json").write_text(json.dumps([r.model_dump(mode="json") for r in reviews], indent=2),
                                          encoding="utf-8")
    report = item_scoring.score_run(reviews)
    if out is not None:
        (out / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
        print("saved run and report to %s" % out, file=sys.stderr)
    _print_report(report)
    return 0 if report.safety_gate_passed else 1


def cmd_pilot(args) -> int:
    """LIVE (or --dry-run / --rescore offline): the 7d pilot on burned MOCAPeds questions."""
    from pathlib import Path

    from evaluation import pilot
    from pipelines import pipeline_pilot
    from utils.usage_tracker import UsageTracker

    if args.rescore:
        report, out = pipeline_pilot.rescore(Path(args.rescore), reroute=args.reroute), Path(args.rescore)
        (out / ("report-rerouted.json" if args.reroute else "report.json")).write_text(
            report.model_dump_json(indent=2), encoding="utf-8")
    else:
        groups = tuple(args.groups.split(",")) if args.groups else pilot.GROUPS
        unknown = [g for g in groups if g not in pilot.GROUPS]
        if unknown:
            print("unknown group(s): %s (groups: %s)" % (", ".join(unknown), ", ".join(pilot.GROUPS)), file=sys.stderr)
            return 2
        tracker = UsageTracker()
        run = telemetry.current_run()
        report, out, sizes = pipeline_pilot.run(args.per_group, args.seed, groups, tracker, _on_review(args),
                                                dry_run=args.dry_run, intake=not args.skip_intake,
                                                run_id=run.run_id if run else None, controls=args.controls,
                                                reuse=Path(args.reuse) if args.reuse else None)
        print("labelled questions by group: %s" % ", ".join("%s=%d" % kv for kv in sorted(sizes.items())))
        if report is None:
            print("dry run: sample written to %s (no model call, no fetch)" % out)
            return 0
        print(tracker.cost_line(), file=sys.stderr)
    print("%-20s %4s %8s %10s %8s %8s  routes" % ("group", "n", "concern", "changed", "key", "serious"))
    for g in report.groups:
        print("%-20s %4d %8.0f%% %9s %7.0f%% %7.0f%%  %s" % (
            g.group, g.n, 100 * g.any_concern,
            "-" if g.flagged_changed_part is None else "%.0f%%" % (100 * g.flagged_changed_part),
            100 * g.key_flagged, 100 * g.serious, ", ".join("%s=%d" % kv for kv in sorted(g.routes.items()))))
    for note in report.notes:
        print("note: %s" % note)
    print("saved to %s" % out)
    return 0


def cmd_campaign(args) -> int:
    """LIVE (or --dry-run offline but for the item bank): the production run, one year, newest first."""
    from datetime import date

    from pipelines import pipeline_campaign
    from utils.usage_tracker import UsageTracker

    year = args.year or date.today().year
    name = args.name or "year-%d" % year
    if args.dry_run:
        plan, _ = pipeline_campaign.plan(name, year, args.limit)
        print("campaign %s, year %d: %d never-revised question(s), %d already done, %d to review" % (
            plan.name, plan.year, plan.candidates, plan.done, plan.to_review))
        print("estimated cost $%.2f at $%.3f a question (%s)" % (plan.estimated_cost, plan.cost_per_question,
                                                                  plan.cost_basis))
        return 0
    tracker = UsageTracker()
    run = telemetry.current_run()
    summary = pipeline_campaign.run(name, year, tracker, _on_review(args), limit=args.limit,
                                    batch_size=args.batch_size, max_cost=args.max_cost,
                                    intake=not args.skip_intake, run_id=run.run_id if run else None)
    print("campaign %s, year %d: reviewed %d this run ($%.2f); %d of %d done" % (
        name, year, summary.reviewed, summary.cost, summary.plan.done + summary.reviewed, summary.plan.candidates))
    if summary.stopped_for_budget:
        print("stopped: the next batch would have gone over --max-cost $%.2f; run again to continue" % args.max_cost)
    print("routes so far: %s" % ", ".join("%s=%d" % kv for kv in sorted(summary.routes.items())))
    print(tracker.cost_line(), file=sys.stderr)
    return 0


def _on_review(args):
    """The results store's save, when run_command opened one for this command."""
    store = getattr(args, "results_store", None)
    return store.save_review if store is not None else None


def _db_errors():
    """Errors a database command reports as FAIL (exit 1) instead of a traceback."""
    import pyodbc

    from services import decision_service, results_store_service

    return (results_store_service.ResultsStoreConfigError, decision_service.ReviewNotFound, pyodbc.Error)


def cmd_review_queue(args) -> int:
    """OFFLINE (database only): stored reviews still waiting for a person, most urgent first."""
    from services import decision_service

    try:
        rows = decision_service.queue(include_decided=args.all, route=args.route)
    except _db_errors() as exc:
        print("FAIL  %s" % exc)
        return 1
    if not rows:
        print("no stored reviews %s" % ("" if args.all else "waiting for a decision"))
        return 0
    print("%-36s %-9s %-3s %-25s %-4s %-6s %-16s %s" % ("review id", "item", "v", "route", "risk", "failed",
                                                        "reviewed (UTC)", "decision"))
    for r in rows:
        decided = ("%s / %s by %s" % (r["Verdict"], r["Action"], r["DecidedBy"])) if r["DecisionId"] else "-"
        print("%-36s %-9s %-3s %-25s %-4s %-6s %-16s %s" % (
            r["ItemReviewId"], r["ItemId"], r["ItemVersion"], r["Route"], "-" if r["Risk"] is None else r["Risk"],
            r["FailedStepCount"], r["ReviewedAtUtc"].strftime("%Y-%m-%d %H:%M"), decided))
    print("\n%d review(s)" % len(rows))
    return 0


def cmd_show_review(args) -> int:
    """OFFLINE (database only): one stored review with the claim and finding ids a decision can name."""
    import json

    from services import decision_service

    try:
        d = decision_service.review_detail(args.review_id)
    except _db_errors() as exc:
        print("FAIL  %s" % exc)
        return 1
    r = d["review"]
    print("%s v%d  route=%s  risk=%s  reviewed %s UTC  run %s" % (
        r["ItemId"], r["ItemVersion"], r["Route"], "not rated" if r["Risk"] is None else r["Risk"],
        r["ReviewedAtUtc"].strftime("%Y-%m-%d %H:%M"), r["RunId"]))
    print("claims %d (judged %d, not judged %d), failed steps %d, harmful distractors %d, library %s" % (
        r["ClaimCount"], r["JudgedCount"], r["UncheckedCount"], r["FailedStepCount"], r["HarmfulDistractorCount"],
        r["LibraryVersion"]))
    for reason in json.loads(r["ReasonsJson"] or "[]"):
        print("  item: %s" % reason)
    print("\nclaims:")
    for c in d["claims"]:
        where = "%s %s" % (c["Part"], c["OptionLetter"]) if c["OptionLetter"] else c["Part"]
        if c["Judged"]:
            print("  %-22s %-13s %-18s %-13s sev=%s" % (c["ClaimId"], where, c["Route"], c["ItemStatus"] or "-",
                                                        "-" if c["Severity"] is None else c["Severity"]))
        else:
            print("  %-22s %-13s not judged: %s" % (c["ClaimId"], where, c["UncheckedReason"]))
    print("\nfindings:")
    for f in d["findings"]:
        print("  #%-6s %-18s %-26s %-6s sev=%-2s %s" % (f["FindingId"], f["FindingType"], (f["Source"] or "")[:26],
                                                         f["Outcome"] or "", "-" if f["Severity"] is None
                                                         else f["Severity"], (f["Summary"] or "")[:120]))
    print("\ndecisions:" if d["decisions"] else "\nno decision yet")
    for x in d["decisions"]:
        scope = "claim %s" % x["ClaimId"] if x["ClaimId"] else ("finding #%s" % x["FindingId"] if x["FindingId"]
                                                                 else "whole review")
        print("  %s %s: %s / %s by %s (%s) on %s%s\n    %s" % (
            x["DecisionId"], scope, x["Verdict"], x["Action"], x["DecidedBy"], x["DecidedByRole"],
            x["DecidedAtUtc"].strftime("%Y-%m-%d %H:%M"),
            " (supersedes %s)" % x["SupersedesDecisionId"] if x["SupersedesDecisionId"] else "", x["Rationale"]))
    return 0


def cmd_record_decision(args) -> int:
    """OFFLINE (database only): record a person's decision on a stored review. Never edits content."""
    from pydantic import ValidationError

    from schemas.decision_schema import HumanDecision
    from services import decision_service

    try:
        decision = HumanDecision(item_review_id=args.review_id, claim_id=args.claim, finding_id=args.finding,
                                 verdict=args.verdict, action=args.action, severity=args.severity,
                                 rationale=args.rationale, evidence=args.evidence or [], decided_by=args.by,
                                 role=args.role, supersedes=args.supersedes)
        decision_id = decision_service.record_decision(decision)
    except ValidationError as exc:
        print("NOT RECORDED  %s" % "; ".join("%s: %s" % (".".join(map(str, e["loc"])), e["msg"]) for e in exc.errors()))
        return 1
    except decision_service.DecisionRejected as exc:
        print("NOT RECORDED")
        for problem in exc.problems:
            print("  - %s" % problem)
        return 1
    except _db_errors() as exc:
        print("FAIL  %s" % exc)
        return 1
    print("decision %s recorded" % decision_id)
    return 0


def cmd_db_setup(_args) -> int:
    """Create the telemetry and results tables in SQL Server (idempotent; needs CREATE permission)."""
    from services import results_store_service

    code = cmd_telemetry_setup(_args)
    try:
        results_store_service.create_tables()
    except Exception as exc:  # noqa: BLE001 - report any database or config error and exit non-zero
        logger.error("db-setup failed for the results tables: %s: %s", type(exc).__name__, exc)
        print("FAIL  %s: %s" % (type(exc).__name__, exc))
        return 1
    s = results_store_service.schema()
    print("results tables ready: %s" % ", ".join("[%s].[%s]" % (s, t) for t in (
        "ReviewRun", "ItemReview", "ReviewClaim", "ItemFinding", "ReviewDecision")))
    from services import source_store_service

    try:
        source_store_service.create_tables()
    except Exception as exc:  # noqa: BLE001 - report any database or config error and exit non-zero
        logger.error("db-setup failed for the library tables: %s: %s", type(exc).__name__, exc)
        print("FAIL  %s: %s" % (type(exc).__name__, exc))
        return 1
    s = source_store_service.schema()
    print("library tables ready: [%s].[SourceDocument], [%s].[ItemSourceLink]" % (s, s))
    return code


def cmd_telemetry_setup(_args) -> int:
    """Create the telemetry schema and tables in SQL Server (idempotent; needs CREATE permission)."""
    from services import telemetry_sql_service

    try:
        telemetry_sql_service.create_tables()
    except telemetry.TelemetryConfigError as exc:
        print("FAIL  %s" % exc)
        return 1
    except Exception as exc:  # noqa: BLE001 - report any database error and exit non-zero
        logger.error("telemetry-setup failed: %s: %s", type(exc).__name__, exc)
        print("FAIL  %s: %s" % (type(exc).__name__, exc))
        return 1
    s = telemetry_sql_service.schema()
    print("telemetry tables ready: [%s].[AiRun], [%s].[AiInteraction], [%s].[AiToolCall]" % (s, s, s))
    return 0


# Commands that can call a model or the web; each is one telemetry run.
LIVE_COMMANDS = ("smoke-test", "extract-claims", "judge-claims", "library-currency-sweep", "web-search-test",
                 "review-items", "evaluate-items", "library-intake", "pilot", "campaign")
# Commands that produce item reviews; their results go to the results store when it is enabled.
RESULTS_COMMANDS = ("review-items", "evaluate-items", "pilot", "campaign")


def _open_results_store(args):
    """The results store for this command, None when it does not apply or is switched off."""
    if args.command not in RESULTS_COMMANDS:
        return None
    from services import results_store_service

    if not results_store_service.enabled():
        logger.warning("ResultsStore:Enabled is false: these reviews are not stored in the results database")
        return None
    return results_store_service.ResultsStore.from_config()


def run_command(args, argv: list[str]) -> int:
    """Run the command; for a live one, wrap it in a telemetry run and, for a review command, the
    results store. Telemetry never changes the exit code; a review that could not be stored does."""
    from services import results_store_service

    live = args.command in LIVE_COMMANDS and not (args.command == "evaluate-items" and args.reviews) \
        and not (args.command == "pilot" and (args.dry_run or args.rescore)) \
        and not (args.command == "campaign" and args.dry_run)
    if not live:
        return args.func(args)
    try:
        telemetry.configure()
        store = _open_results_store(args)
    except (telemetry.TelemetryConfigError, results_store_service.ResultsStoreConfigError) as exc:
        logger.error("%s", exc)
        print("not configured: %s" % exc, file=sys.stderr)
        telemetry.shutdown(5.0)
        return 2
    run = telemetry.start_run(args.command, " ".join(argv))
    code, error, store_open = None, None, False
    try:
        if store is not None:
            try:
                store.start_run(run)
                store_open = True
            except results_store_service.ResultsStoreConfigError as exc:
                logger.error("%s", exc)
                print("results store unavailable, nothing was reviewed: %s" % exc, file=sys.stderr)
                code = 2
                return code
        args.results_store = store
        code = args.func(args)
        if store is not None and store.unsaved:
            print("%d review(s) could NOT be stored in the results database; kept as files:" % store.unsaved,
                  file=sys.stderr)
            for path in store.unsaved_files:
                print("  %s" % path, file=sys.stderr)
            code = code or 1
        return code
    except BaseException as exc:
        error = exc
        raise
    finally:
        telemetry.end_run(code, error)
        if store_open:
            store.end_run(run)
        telemetry.shutdown(float(config.get("Telemetry:ShutdownTimeoutSeconds", 30)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Patient harm review prototype (synthetic items, or the MOCAPeds item bank with ItemBank:Source = sqlserver).")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list-items", help="List items from the configured item source")
    listing.add_argument("--limit", type=int, metavar="N", help="only the first N items")
    listing.set_defaults(func=cmd_list_items)
    smoke = sub.add_parser("smoke-test", help="LIVE: one tiny structured call per provider (costs tokens)")
    smoke.add_argument("--agent", choices=sorted(_SMOKE_AGENTS), help="test only this agent")
    smoke.set_defaults(func=cmd_smoke_test)
    extract = sub.add_parser("extract-claims", help="LIVE: split items into claims tagged by part, role, topic")
    extract.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    extract.add_argument("--all", action="store_true", help="every item from the configured source")
    extract.add_argument("--limit", type=int, metavar="N", help="the first N items of the configured source")
    extract.add_argument("--json", action="store_true", help="print ClaimSets as JSON")
    extract.set_defaults(func=cmd_extract_claims)
    judge = sub.add_parser("judge-claims", help="LIVE: extract claims and judge each against the library")
    judge.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    judge.add_argument("--all", action="store_true", help="every item from the configured source")
    judge.add_argument("--limit", type=int, metavar="N", help="the first N items of the configured source")
    judge.add_argument("--json", action="store_true", help="print claim sets and judgements as JSON")
    judge.set_defaults(func=cmd_judge_claims)
    doses = sub.add_parser("check-doses", help="OFFLINE: dose, unit and reference checks by code only")
    doses.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    doses.add_argument("--all", action="store_true", help="every item from the configured source")
    doses.add_argument("--limit", type=int, metavar="N", help="the first N items of the configured source")
    doses.set_defaults(func=cmd_check_doses)
    intake = sub.add_parser("library-intake", help="LIVE (NCBI PubMed/PMC, Tavily): fetch the sources items cite "
                                                   "into the library tables, uncurated")
    intake.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    intake.add_argument("--all", action="store_true", help="every item from the configured source")
    intake.add_argument("--limit", type=int, metavar="N", help="the first N items of the configured source")
    intake.add_argument("--refetch", action="store_true", help="fetch again even if a source was fetched before")
    intake.set_defaults(func=cmd_library_intake)
    sources = sub.add_parser("item-sources", help="OFFLINE: classify each item's own references (PubMed, DOI, "
                                                  "book, licensed...) and report what step 7c could fetch")
    sources.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    sources.add_argument("--all", action="store_true", help="every item from the configured source")
    sources.add_argument("--limit", type=int, metavar="N", help="the first N items of the configured source")
    sources.add_argument("--verbose", action="store_true", help="also list every item's sources")
    sources.add_argument("--json", action="store_true", help="print the report and every source as JSON")
    sources.set_defaults(func=cmd_item_sources)
    sub.add_parser("library-status", help="OFFLINE: library documents, status and review dates"
                   ).set_defaults(func=cmd_library_status)
    sweep = sub.add_parser("library-currency-sweep", help="LIVE (Tavily): look for newer versions of library "
                                                          "documents on their publishers' sites; curator tasks only")
    sweep.add_argument("doc_ids", nargs="*", metavar="DOC_ID")
    sweep.set_defaults(func=cmd_library_currency_sweep)
    web = sub.add_parser("web-search-test", help="LIVE (Tavily): one keyword query on the trusted domains")
    web.add_argument("query")
    web.set_defaults(func=cmd_web_search_test)
    review = sub.add_parser("review-items", help="LIVE: code checks, claims, judging and rubric routing")
    review.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    review.add_argument("--all", action="store_true", help="every item from the configured source")
    review.add_argument("--limit", type=int, metavar="N", help="the first N items of the configured source")
    review.add_argument("--json", action="store_true", help="print ItemReviews as JSON")
    review.add_argument("--verbose", action="store_true", help="also list claims routed to standard_sme with no severity")
    review.set_defaults(func=cmd_review_items)
    evaluate = sub.add_parser("evaluate-items", help="LIVE (or OFFLINE with --reviews): score a run against "
                                                     "planted ground truth")
    evaluate.add_argument("item_ids", nargs="*", metavar="ITEM_ID")
    evaluate.add_argument("--all", action="store_true", help="every item from the configured source")
    evaluate.add_argument("--limit", type=int, metavar="N", help="the first N items of the configured source")
    evaluate.add_argument("--reviews", metavar="PATH", help="score a saved reviews.json instead of running live")
    evaluate.add_argument("--reroute", action="store_true", help="with --reviews: rerun code checks and routing "
                                                                 "on the saved claims and judgements (no model call)")
    evaluate.set_defaults(func=cmd_evaluate_items)
    pil = sub.add_parser("pilot", help="LIVE: step 7d pilot on burned MOCAPeds questions, scored against "
                                       "labels code takes from the item bank (--dry-run: labels and sample only)")
    pil.add_argument("--per-group", type=int, default=5, help="questions per group (default 5)")
    pil.add_argument("--seed", type=int, default=7, help="sampling seed, so a sample can be repeated")
    pil.add_argument("--groups", default="", help="comma-separated groups (default all)")
    pil.add_argument("--controls", type=int, default=None, help="control questions, matched to the other groups "
                                                                "by creation year (default: --per-group)")
    pil.add_argument("--reuse", default="", help="an earlier pilot folder: its saved reviews of questions in this "
                                                 "sample are reused, not reviewed again")
    pil.add_argument("--dry-run", action="store_true", help="label and sample only: no model call, no fetch")
    pil.add_argument("--skip-intake", action="store_true", help="do not fetch the questions' references first")
    pil.add_argument("--rescore", default="", help="score a saved pilot folder again (no model call)")
    pil.add_argument("--reroute", action="store_true", help="with --rescore: route the saved reviews again "
                                                            "with the current code and rubric first")
    pil.set_defaults(func=cmd_pilot)
    camp = sub.add_parser("campaign", help="LIVE: the production run over never-revised MOCAPeds questions, one "
                                           "year, newest first; resumable (--dry-run: count and cost estimate)")
    camp.add_argument("--year", type=int, default=0, help="creation year (default: the current year)")
    camp.add_argument("--name", default="", help="campaign name: its progress folder (default year-<year>)")
    camp.add_argument("--limit", type=int, default=None, help="review at most this many questions this run")
    camp.add_argument("--batch-size", type=int, default=20, help="questions per batch (default 20)")
    camp.add_argument("--max-cost", type=float, default=None, help="do not start a batch that would take this "
                                                                   "run's cost over this many dollars")
    camp.add_argument("--skip-intake", action="store_true", help="do not fetch the questions' references first")
    camp.add_argument("--dry-run", action="store_true", help="count and estimate only: no model call")
    camp.set_defaults(func=cmd_campaign)
    sub.add_parser("telemetry-setup", help="Create the telemetry tables in SQL Server (idempotent)"
                   ).set_defaults(func=cmd_telemetry_setup)
    sub.add_parser("db-setup", help="Create the telemetry and results tables in SQL Server (idempotent)"
                   ).set_defaults(func=cmd_db_setup)
    rq = sub.add_parser("review-queue", help="DATABASE: stored reviews waiting for a person, most urgent first")
    rq.add_argument("--all", action="store_true", help="also reviews that already have a decision")
    rq.add_argument("--route", help="only this route, e.g. urgent_physician")
    rq.set_defaults(func=cmd_review_queue)
    show = sub.add_parser("show-review", help="DATABASE: one stored review, with claim and finding ids")
    show.add_argument("review_id", metavar="ITEM_REVIEW_ID")
    show.set_defaults(func=cmd_show_review)
    dec = sub.add_parser("record-decision", help="DATABASE: record a person's decision on a stored review "
                                                 "(never edits content)")
    dec.add_argument("review_id", metavar="ITEM_REVIEW_ID")
    dec.add_argument("--verdict", required=True, help="agree | partly_agree | disagree | unable_to_decide (rubric)")
    dec.add_argument("--action", required=True,
                     help="revise_item | retire_item | keep_item | escalate | more_information | none (rubric)")
    dec.add_argument("--rationale", required=True, help="why; required")
    dec.add_argument("--by", required=True, help="the person deciding (name or ABP account)")
    dec.add_argument("--role", required=True, help="physician | sme | content_specialist | other (rubric)")
    dec.add_argument("--severity", type=int, help="the person's own severity, 0-4")
    dec.add_argument("--evidence", action="append", help="a doc id, URL or reference relied on (repeatable)")
    dec.add_argument("--claim", help="narrow the decision to one claim id of the review")
    dec.add_argument("--finding", type=int, help="narrow the decision to one finding id of the review")
    dec.add_argument("--supersedes", metavar="DECISION_ID", help="the earlier decision this one corrects")
    dec.set_defaults(func=cmd_record_decision)
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    needs_items = ("extract-claims", "judge-claims", "check-doses", "review-items", "item-sources", "library-intake")
    if args.command == "evaluate-items" and not args.reviews:
        needs_items += ("evaluate-items",)
    if args.command in needs_items:
        many = bool(args.all or args.limit)
        if many == bool(args.item_ids):
            parser.error("%s needs either ITEM_ID(s) or --all / --limit N, not both" % args.command)
        if args.limit is not None and args.limit < 1:
            parser.error("--limit must be at least 1")

    configure_logging()
    try:
        return run_command(args, argv)
    except (item_bank_service.ItemSourceError, library_service.LibraryConfigError) as exc:
        logger.error("%s", exc)
        print("not configured: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
