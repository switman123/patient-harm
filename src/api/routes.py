"""Pages of the reviewer UI. Handlers only read the store and render, or record one decision.

Handlers are plain `def` so the blocking pyodbc calls run in FastAPI's thread pool. Database and
configuration failures show a page saying so (503), never a stack trace; a refused decision shows
the form again with every problem and nothing written (422).
"""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from api.models import DecisionForm
from api.web import csrf_ok, csrf_token, templates
from checks import decision_check, harm_concerns
from schemas.item_schema import Item
from schemas.review_schema import HarmConcern, ItemReview
from services import decision_service, results_store_service
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)
router = APIRouter()


def _client(request: Request) -> str | None:
    return request.client.host if request.client else None


def _page(request: Request, name: str, status_code: int = 200, **context) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"routes": decision_service.ROUTE_ORDER, **context},
                                      status_code=status_code)


@router.get("/", response_class=HTMLResponse)
def queue_page(request: Request, route: str | None = None,
               show_all: Annotated[bool, Query(alias="all")] = False) -> HTMLResponse:
    route = route if route in decision_service.ROUTE_ORDER else None
    rows = decision_service.queue(include_decided=show_all, route=route)
    return _page(request, "queue.html", rows=rows, route=route, show_all=show_all)


def _harm_concerns(stored: dict, item: dict) -> tuple[list[dict], bool]:
    """The review's harm concerns; for a review stored before they existed, rebuilt by code from the
    stored record (no model call) and marked as rebuilt so the page never passes them off as stored."""
    if "harm_concerns" in stored:
        concerns = [dict(c) for c in stored["harm_concerns"] or []]
        for c in concerns:
            if "minor" not in c:  # stored before minor concerns were marked: same rule, by code
                try:
                    c["minor"] = harm_concerns.is_minor(HarmConcern.model_validate(c))
                except ValueError:
                    c["minor"] = False
        return concerns, False
    try:
        review = ItemReview.model_validate(stored)
        rebuilt = harm_concerns.build(Item.model_validate(item), review)
    except ValueError:
        logger.warning("could not rebuild harm concerns for a stored review", exc_info=True)
        return [], True
    return [c.model_dump() for c in rebuilt], True


def _case_rows(stored: dict) -> tuple[list[dict], list[str]]:
    """One row per stem detail the case check covered: the text, each model's verdict, and any breakdown."""
    checks = stored.get("case_checks") or []
    claims = (stored.get("claim_set") or {}).get("claims") or []
    breakdowns = {b["claim_id"]: b for b in stored.get("breakdowns") or []}
    reviewers = [c["reviewer"] for c in checks]
    rows = []
    for claim in claims:
        if claim.get("part") != "stem" or claim.get("added_by") == "breakdown":
            continue
        if claim["id"] not in breakdowns and not any(v["claim_id"] == claim["id"]
                                                     for c in checks for v in c.get("verdicts") or []):
            continue
        verdicts = {c["reviewer"]: v for c in checks for v in c.get("verdicts") or [] if v["claim_id"] == claim["id"]}
        missing = {c["reviewer"]: "case check failed" for c in checks if c.get("outcome") != "ok"}
        rows.append({"id": claim["id"], "quote": claim.get("quote", ""), "added_by": claim.get("added_by", ""),
                     "verdicts": verdicts, "missing": missing, "breakdown": breakdowns.get(claim["id"])})
    return rows, reviewers


def _review_page(request: Request, review_id: str, status_code: int = 200, form: DecisionForm | None = None,
                 problems: list[str] | None = None, recorded: str | None = None) -> HTMLResponse:
    d = decision_service.review_detail(review_id, with_interactions=True)
    r = d["review"]
    settings = decision_check.settings()
    allowed = settings["route_roles"].get(r["Route"]) or settings["route_roles"].get("urgent_physician",
                                                                                       ["physician"])
    later = {str(x["SupersedesDecisionId"]).lower() for x in d["decisions"] if x["SupersedesDecisionId"]}
    for x in d["decisions"]:
        x["superseded"] = str(x["DecisionId"]).lower() in later
    item = templates.env.filters["fromjson"](r["ItemJson"]) or {}
    stored = templates.env.filters["fromjson"](r["ReviewJson"]) or {}
    item_sources = stored.get("item_sources") or []
    concerns, rebuilt = _harm_concerns(stored, item)
    case_rows, case_reviewers = _case_rows(stored)
    points_by_claim = {j["claim_id"]: j.get("points") or [] for j in stored.get("judgements") or []}
    web_by_claim = {j["claim_id"]: j["web_check"] for j in stored.get("judgements") or [] if j.get("web_check")}
    by_option: dict[str, list[dict]] = {}
    for c in d["claims"]:
        if c["OptionLetter"]:
            by_option.setdefault(c["OptionLetter"], []).append(c)
    logger.info("review %s (%s v%s) shown to %s", review_id, r["ItemId"], r["ItemVersion"], _client(request))
    return _page(request, "review.html", status_code=status_code, d=d, r=r, item=item, by_option=by_option,
                 item_sources=item_sources, concerns=concerns, concerns_rebuilt=rebuilt,
                 distractor_harm_evaluated=stored.get("distractor_harm_evaluated", True),
                 profile=(stored.get("claim_set") or {}).get("patient_profile") or [],
                 case_rows=case_rows, case_reviewers=case_reviewers, points_by_claim=points_by_claim, web_by_claim=web_by_claim,
                 settings=settings, allowed_roles=allowed, csrf=csrf_token(review_id),
                 form=form or DecisionForm(), problems=problems or [], recorded=recorded)


@router.get("/reviews/{review_id}", response_class=HTMLResponse)
def review_page(request: Request, review_id: uuid.UUID, recorded: str | None = None) -> HTMLResponse:
    return _review_page(request, str(review_id), recorded=recorded)


@router.post("/reviews/{review_id}/decisions", response_class=HTMLResponse)
def record_decision(request: Request, review_id: uuid.UUID,
                    form: Annotated[DecisionForm, Form()]) -> HTMLResponse:
    rid = str(review_id)
    if not csrf_ok(rid, form.csrf_token):
        logger.warning("decision on %s refused: bad form token from %s", rid, _client(request))
        return _page(request, "error.html", status_code=403, title="Form expired",
                     message="This form is out of date (the server restarted, or it was opened for another "
                             "review). Nothing was recorded. Reload the review and decide again.")
    decision, problems = form.to_decision(rid)
    if decision is not None:
        try:
            decision_id = decision_service.record_decision(
                decision, via="web", client_address=_client(request),
                client_agent=request.headers.get("user-agent"), seen_review_sha256=form.review_sha256 or "missing")
        except decision_service.DecisionRejected as exc:
            problems = exc.problems
        else:
            return RedirectResponse("/reviews/%s?recorded=%s" % (rid, decision_id), status_code=303)
    logger.info("decision on %s not recorded (%d problem(s)) from %s", rid, len(problems), _client(request))
    return _review_page(request, rid, status_code=422, form=form, problems=problems)


@router.get("/interactions/{interaction_id}", response_class=HTMLResponse)
def interaction_page(request: Request, interaction_id: uuid.UUID,
                     review: uuid.UUID | None = None) -> HTMLResponse:
    d = decision_service.interaction_detail(str(interaction_id))
    return _page(request, "interaction.html", d=d, x=d["interaction"], review=str(review) if review else None)


def register_error_handlers(app: FastAPI) -> None:
    import pyodbc

    def not_found(request: Request, exc: Exception) -> HTMLResponse:
        return _page(request, "error.html", status_code=404, title="Not found", message=str(exc))

    def unavailable(request: Request, exc: Exception) -> HTMLResponse:
        logger.error("database unavailable for %s: %s: %s", request.url.path, type(exc).__name__, exc)
        return _page(request, "error.html", status_code=503, title="Results database unavailable",
                     message="The results database could not be read (%s). Nothing was recorded. "
                             "Try again; if it persists, check the Database settings." % type(exc).__name__)

    for exc_type in (decision_service.ReviewNotFound, decision_service.InteractionNotFound):
        app.add_exception_handler(exc_type, not_found)
    for exc_type in (pyodbc.Error, results_store_service.ResultsStoreConfigError, LLMConfigError):
        app.add_exception_handler(exc_type, unavailable)
