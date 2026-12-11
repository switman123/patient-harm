"""MOCAPeds questions -> schemas.item_schema.Item (build step 7a). Read-only.

Why its own service: the item bank is SQL Server tables with HTML text, choice rows, a reference
row and image resources per question; everything downstream wants one flat Item. This module is
the only place that knows those tables. It only runs SELECTs (through sqlserver_service, the one
module that opens connections) and never writes to MOCAPeds.

Which questions: ItemBank:SqlServer:Set "active" (QuestionStateType 1, the real set) or "test"
(2 Removed + 3 Replaced: the test sample, which often has a recorded RevisionReason). Exam domains
matching ItemBank:SqlServer:ExcludeDomainsLike (default the test-security quizzes) are left out.
A question named by id is read whatever its state, and its state is kept in Item.source.

Nothing is dropped silently: a question that cannot become an Item (not exactly one correct
choice, a choice with no letter, broken contract) is returned in `skipped` with its reason.
Images, videos and table images become Item.unseen_media, so routing sends the item to a person.
"""

import logging

from pydantic import ValidationError

from schemas.item_schema import Item
from services import sqlserver_service
from utils import html_text
from utils.config_loader import config

logger = logging.getLogger(__name__)

ID_PREFIX = "MOCAPEDS-"
SETS = {"active": (1,), "test": (2, 3)}
DEFAULT_SCHEMA = "MOCAPeds"
DEFAULT_EXCLUDE = ["%TestSecurity%"]
APP = "patient-harm item bank"


class ItemBankReadError(Exception):
    """The item bank settings are wrong or the tables could not be read."""


def item_id(question_id: int) -> str:
    return "%s%d" % (ID_PREFIX, question_id)


def question_id(item_id_: str) -> int:
    text = str(item_id_).strip().upper()
    if not text.startswith(ID_PREFIX) or not text[len(ID_PREFIX):].isdigit():
        raise ItemBankReadError("%r is not a MOCAPeds item id (expected %s<QuestionID>)" % (item_id_, ID_PREFIX))
    return int(text[len(ID_PREFIX):])


def schema() -> str:
    return sqlserver_service.identifier(config.get("ItemBank:SqlServer:Schema", DEFAULT_SCHEMA),
                                        "ItemBank:SqlServer:Schema")


def selected_set() -> str:
    name = str(config.get("ItemBank:SqlServer:Set", "active")).strip().lower()
    if name not in SETS:
        raise ItemBankReadError("ItemBank:SqlServer:Set must be one of %s, got %r" % (", ".join(SETS), name))
    return name


def _selection(ids: list[int] | None, limit: int | None) -> tuple[str, list]:
    """A CTE `sel` (QuestionID, State, Domain) and its parameters, reused by every query below so
    choices, references and resources are read for exactly the selected questions."""
    s = schema()
    top = "TOP (%d) " % int(limit) if limit else ""
    sql = ("WITH sel AS (SELECT %sq.QuestionID, st.ShortName AS State, "
           "COALESCE(d.ExamDomainText, d2.ExamDomainText) AS Domain "
           "FROM [{s}].[Question] q "
           "LEFT JOIN [{s}].[ExamDomain] d ON d.ExamDomainID = q.ExamDomainID "
           "LEFT JOIN [{s}].[LearningObjective] lo ON lo.LearningObjectiveID = q.LearningObjectiveID "
           "LEFT JOIN [{s}].[ExamDomain] d2 ON d2.ExamDomainID = lo.ExamDomainID "
           "LEFT JOIN [{s}].[QuestionStateTypeCode] st ON st.QuestionStateType = q.QuestionStateType ") % top
    params: list = []
    if ids is not None:
        sql += "WHERE q.QuestionID IN (%s) " % ", ".join("?" * len(ids))
        params += ids
    else:
        states = SETS[selected_set()]
        sql += "WHERE q.QuestionStateType IN (%s) " % ", ".join("?" * len(states))
        params += list(states)
        for pattern in config.get("ItemBank:SqlServer:ExcludeDomainsLike", DEFAULT_EXCLUDE) or []:
            sql += "AND COALESCE(d.ExamDomainText, d2.ExamDomainText, '') NOT LIKE ? "
            params.append(str(pattern))
    if limit:  # a CTE may only have ORDER BY with TOP; it makes "the first N" deterministic
        sql += "ORDER BY q.QuestionID"
    sql += ") "
    return sql.replace("{s}", s), params


def _query(cur, cte: str, params: list, body: str) -> list[tuple]:
    cur.execute(cte + body.replace("{s}", schema()), *params)
    return [tuple(r) for r in cur.fetchall()]


def read_rows(ids: list[int] | None = None, limit: int | None = None) -> dict:
    """The raw rows for the selected questions: questions, choices, references, resources."""
    cte, params = _selection(ids, limit)
    try:
        with sqlserver_service.connect_with_retry(APP) as conn:
            cur = conn.cursor()
            rows = {
                "questions": _query(cur, cte, params,
                                    "SELECT q.QuestionID, sel.State, sel.Domain, q.QuestionText, q.Rationale, "
                                    "q.ImageLink, q.TableImageLink FROM sel JOIN [{s}].[Question] q "
                                    "ON q.QuestionID = sel.QuestionID ORDER BY q.QuestionID"),
                "choices": _query(cur, cte, params,
                                  "SELECT c.QuestionID, c.ExamDevResponseLabelID, c.ChoiceText, c.IsCorrect "
                                  "FROM sel JOIN [{s}].[Choice] c ON c.QuestionID = sel.QuestionID "
                                  "ORDER BY c.QuestionID, c.ExamDevResponseLabelID"),
                "references": _query(cur, cte, params,
                                     "SELECT r.QuestionID, r.Text, r.Link FROM sel JOIN [{s}].[Reference] r "
                                     "ON r.QuestionID = sel.QuestionID ORDER BY r.QuestionID, r.RefId"),
                "resources": _query(cur, cte, params,
                                    "SELECT x.QuestionID, pt.ShortName, rt.ShortName, x.QuestionResourceName "
                                    "FROM sel JOIN [{s}].[QuestionResource] x ON x.QuestionID = sel.QuestionID "
                                    "LEFT JOIN [{s}].[QuestionPartTypeCode] pt ON pt.QuestionPartType = x.QuestionPartType "
                                    "LEFT JOIN [{s}].[QuestionResourceTypeCode] rt "
                                    "ON rt.QuestionResourceType = x.QuestionResourceType "
                                    "ORDER BY x.QuestionID, x.QuestionResourceSeqNum"),
            }
            conn.rollback()  # read-only: nothing to keep
    except sqlserver_service.DatabaseConfigError as exc:
        raise ItemBankReadError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - any driver error means the bank could not be read
        raise ItemBankReadError("could not read the item bank (%s): %s" % (type(exc).__name__, exc)) from exc
    return rows


def _citations(text: str | None, link: str | None) -> list[str]:
    out = []
    for cited, links in html_text.paragraphs(text):
        extra = [u for u in links if u not in cited]
        out.append(cited + ("" if not extra else " " + " ".join("<%s>" % u for u in extra)))
    link = (link or "").strip()
    if link and not any(link in c for c in out):
        out.append("<%s>" % link)
    return out


def to_items(rows: dict) -> tuple[list[Item], list[tuple[str, str]]]:
    """Map raw rows to Items. Returns (items, skipped) with a reason for every skipped question."""
    choices, refs, media = {}, {}, {}
    for qid, label, text, correct in rows["choices"]:
        choices.setdefault(qid, []).append((label, text, bool(correct)))
    for qid, text, link in rows["references"]:
        refs.setdefault(qid, []).extend(_citations(text, link))
    for qid, part, kind, name in rows["resources"]:
        media.setdefault(qid, []).append("%s %s in %s" % ((kind or "resource").strip(), name.strip(),
                                                           "rationale" if (part or "").strip() == "RATNL" else "question"))
    items, skipped = [], []
    for qid, state, domain, q_html, r_html, image_link, table_link in rows["questions"]:
        iid = item_id(qid)
        unseen = list(media.get(qid, []))
        stem, imgs, _ = html_text.convert(q_html)
        unseen += ["image in the stem: %s" % s for s in imgs]
        rationale, imgs, _ = html_text.convert(r_html)
        unseen += ["image in the rationale: %s" % s for s in imgs]
        if (image_link or "").strip():
            unseen.append("question image: %s" % image_link.strip())
        if (table_link or "").strip():
            unseen.append("table shown as an image: %s" % table_link.strip())
        options, keys, problems = {}, [], []
        for label, text, correct in choices.get(qid, []):
            letter = (label or "").strip().upper()
            if not letter:
                problems.append("a choice has no letter")
                continue
            option, imgs, _ = html_text.convert(text)
            unseen += ["image in option %s: %s" % (letter, s) for s in imgs]
            options[letter] = option
            if correct:
                keys.append(letter)
        if len(keys) != 1:
            problems.append("has %d correct choices (%s); the review needs exactly one"
                            % (len(keys), ", ".join(keys) or "none"))
        if problems:
            skipped.append((iid, "; ".join(problems)))
            continue
        try:
            items.append(Item(id=iid, version=1, category=(domain or "uncategorized").strip(), stem=stem,
                              options=options, key=keys[0], rationale=rationale, citations=refs.get(qid, []),
                              unseen_media=unseen,
                              source="MOCAPeds.Question %d (%s)" % (qid, (state or "unknown state").strip())))
        except ValidationError as exc:
            skipped.append((iid, "breaks the Item contract: %s" % "; ".join(e["msg"] for e in exc.errors())))
    return items, skipped


def load(limit: int | None = None) -> tuple[list[Item], list[tuple[str, str]]]:
    """The configured set (active or test), in QuestionID order, optionally the first `limit`."""
    items, skipped = to_items(read_rows(limit=limit))
    logger.info("item bank: %d item(s) from the %s set, %d skipped", len(items), selected_set(), len(skipped))
    return items, skipped


def fetch(item_ids: list[str]) -> tuple[list[Item], list[tuple[str, str]]]:
    """Named items, whatever their state, in the order asked for. Unknown ids are reported as skipped."""
    ids = [question_id(i) for i in item_ids]
    if not ids:
        return [], []
    found, skipped = [], []
    for start in range(0, len(ids), 1000):  # SQL Server allows about 2,100 parameters per query
        part_items, part_skipped = to_items(read_rows(ids=ids[start:start + 1000]))
        found += part_items
        skipped += part_skipped
    by_id = {i.id: i for i in found}
    seen = {i for i, _ in skipped}
    skipped += [(item_id(q), "not in the item bank") for q in ids if item_id(q) not in by_id and item_id(q) not in seen]
    return [by_id[item_id(q)] for q in ids if item_id(q) in by_id], skipped


# --- pilot labels (build step 7d) ------------------------------------------------------------------

def revision_records() -> list[dict]:
    """Every question of the active and test sets (domain exclusions applied): its state, successor,
    whether another question replaced into it, every RevisionReason recorded for it, and the year it
    was created. Read-only."""
    s = schema()
    excludes = list(config.get("ItemBank:SqlServer:ExcludeDomainsLike", DEFAULT_EXCLUDE) or [])
    sql = ("SELECT q.QuestionID, q.QuestionStateType, q.SuccessorQuestionID, "
           "CASE WHEN EXISTS (SELECT 1 FROM [{s}].[Question] p WHERE p.SuccessorQuestionID = q.QuestionID) "
           "THEN 1 ELSE 0 END, "
           "CASE WHEN EXISTS (SELECT 1 FROM [{s}].[QuestionRevisionTxn] t WHERE t.QuestionID = q.QuestionID) "
           "THEN 1 ELSE 0 END, YEAR(q.CreateTS) "
           "FROM [{s}].[Question] q "
           "LEFT JOIN [{s}].[ExamDomain] d ON d.ExamDomainID = q.ExamDomainID "
           "LEFT JOIN [{s}].[LearningObjective] lo ON lo.LearningObjectiveID = q.LearningObjectiveID "
           "LEFT JOIN [{s}].[ExamDomain] d2 ON d2.ExamDomainID = lo.ExamDomainID "
           "WHERE q.QuestionStateType IN (1, 2, 3) "
           + "".join("AND COALESCE(d.ExamDomainText, d2.ExamDomainText, '') NOT LIKE ? " for _ in excludes))
    try:
        with sqlserver_service.connect_with_retry(APP) as conn:
            cur = conn.cursor()
            cur.execute(sql.replace("{s}", s), *excludes)
            questions = [tuple(r) for r in cur.fetchall()]
            cur.execute(("SELECT QuestionID, RevisionReason FROM [{s}].[QuestionRevisionTxn] "
                         "WHERE LEN(LTRIM(ISNULL(RevisionReason, ''))) > 0 ORDER BY QuestionRevisionTxnID")
                        .replace("{s}", s))
            reasons: dict[int, list[str]] = {}
            for qid, reason in cur.fetchall():
                reasons.setdefault(qid, []).append(str(reason).strip())
    except Exception as exc:
        raise ItemBankReadError("could not read revision records: %s: %s" % (type(exc).__name__, exc)) from exc
    return [{"item_id": item_id(qid), "state": int(state), "successor_id": item_id(succ) if succ and succ > 0 else None,  # -1 means none
             "is_successor": bool(is_succ), "has_revision": bool(has_rev), "reasons": reasons.get(qid, []),
             "created_year": int(year) if year else None}
            for qid, state, succ, is_succ, has_rev, year in questions]


def campaign_questions(year: int) -> list[dict]:
    """Active questions created in `year` that were never revised and are not the successor of a
    changed question (the pilot's control definition), newest first. Read-only."""
    s = schema()
    excludes = list(config.get("ItemBank:SqlServer:ExcludeDomainsLike", DEFAULT_EXCLUDE) or [])
    sql = ("SELECT q.QuestionID, q.CreateTS FROM [{s}].[Question] q "
           "LEFT JOIN [{s}].[ExamDomain] d ON d.ExamDomainID = q.ExamDomainID "
           "LEFT JOIN [{s}].[LearningObjective] lo ON lo.LearningObjectiveID = q.LearningObjectiveID "
           "LEFT JOIN [{s}].[ExamDomain] d2 ON d2.ExamDomainID = lo.ExamDomainID "
           "WHERE q.QuestionStateType = 1 AND YEAR(q.CreateTS) = ? "
           "AND NOT EXISTS (SELECT 1 FROM [{s}].[QuestionRevisionTxn] t WHERE t.QuestionID = q.QuestionID) "
           "AND NOT EXISTS (SELECT 1 FROM [{s}].[Question] p WHERE p.SuccessorQuestionID = q.QuestionID) "
           + "".join("AND COALESCE(d.ExamDomainText, d2.ExamDomainText, '') NOT LIKE ? " for _ in excludes)
           + "ORDER BY q.CreateTS DESC, q.QuestionID DESC")
    try:
        with sqlserver_service.connect_with_retry(APP) as conn:
            cur = conn.cursor()
            cur.execute(sql.replace("{s}", s), int(year), *excludes)
            rows = [tuple(r) for r in cur.fetchall()]
    except Exception as exc:
        raise ItemBankReadError("could not read campaign questions: %s: %s" % (type(exc).__name__, exc)) from exc
    return [{"item_id": item_id(qid), "created": created.date().isoformat() if created else ""} for qid, created in rows]
