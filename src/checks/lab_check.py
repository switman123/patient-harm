"""Lab values and stated normal ranges checked by code against the lab reference table (step 4).

Why code and not a model: two models both caught MOCAPEDS-342's "CRP 15 mg/dL (normal < 10 mg/dL)"
in one run and rated it severity 0 in the next. A wrong normal range or unit is arithmetic, so
code decides it, the same way every time.

Code reports only:
  - range_mismatch: a normal range the item states that is more than `lab_check.range_tolerance_ratio`
    (default 2) away from every table range for this patient's age and sex (labs differ a little;
    a factor of 10, as with mg/L read as mg/dL, does not);
  - unexpected_unit: a value in a unit this lab is never reported in (it is reported in another
    lab's unit, so it reads as a value, but not this lab's);
  - implausible_value: a value outside what can occur in a living child.
A patient's value outside the normal range is the case being described, never a finding.

Narrow on purpose, because the table is for blood: a lab named in another fluid or a solution
(urine sodium, CSF glucose, potassium added to IV fluids) is skipped; the value is the first number
after the lab's name, and is skipped when it has no unit this table knows ("Glucose | 2+"); a
"(normal ...)" note counts only right after the value, so a pipe table's note for the next row is
never read as this lab's range. A patient whose age is not stated is compared with every age band
(flagged only if no band fits). Findings from rows a curator has not confirmed say so.
"""

import re

from checks.item_text import age_months, segments, sex
from schemas.item_schema import Item
from schemas.lab_schema import LabAnalyte, LabRange, LabTable
from schemas.review_schema import LabFinding
from services import lab_table_service, rubric_service

DEFAULT_TOLERANCE = 2.0
DEFAULT_SEVERITY = 2
_NUM = r"(?<![\w.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_RANGE_NOTE = re.compile(r"\(\s*(?:normal|reference|ref\.?|nl)\b[^)]*\)", re.I)
_NOTE_AFTER_VALUE = re.compile(r"\s*(" + _RANGE_NOTE.pattern + ")", re.I)  # only right after the value
_FIRST_NUMBER = re.compile(_NUM)
_MAX_GAP = 60  # characters between a lab's name and its value
# a lab in another fluid or a solution: the table's blood ranges do not apply
_OTHER_FLUID = re.compile(r"\b(urine|urinary|stool|fecal|faecal|sweat|CSF|cerebrospinal|spinal fluid|pleural|"
                          r"peritoneal|ascitic|synovial|fluids?|IV|intravenous|solution|saline|added|contains?|"
                          r"formula|rehydration|dialysate|breast milk)\b", re.I)
_BLOOD = re.compile(r"\b(serum|plasma|blood|venous|arterial|capillary)\b", re.I)


def _other_fluid(before: str, gap: str) -> bool:
    """True when the nearest fluid named before the lab (or between it and its value) is not blood:
    "Urine electrolytes | Sodium | 80 mEq/L", "potassium added to IV fluids at 20 mEq/L"."""
    if _OTHER_FLUID.search(gap):
        return True
    fluid = [m.start() for m in _OTHER_FLUID.finditer(before)]
    blood = [m.start() for m in _BLOOD.finditer(before)]
    return bool(fluid) and (not blood or fluid[-1] > blood[-1])
_UPPER = re.compile(r"(?:<|≤|<=|less than|below|up to)\s*" + _NUM, re.I)
_BETWEEN = re.compile(_NUM + r"\s*(?:-|–|to)\s*" + _NUM, re.I)


def _unit_pattern(units: list[str]) -> str:
    parts = []
    for u in sorted(set(units), key=len, reverse=True):
        p = re.escape(u).replace(r"\ ", r"\s*").replace("×", "[×x]").replace("µ", "[µμ]")
        parts.append(p)
    return "(%s)(?![\\w/])" % "|".join(parts)


def _alias_pattern(a: LabAnalyte) -> re.Pattern:
    """Abbreviations (all capitals, or 'Hb'-like) match case-sensitively; names match any case."""
    exact = [x for x in a.aliases if x.isupper() or len(x) <= 3]
    loose = [x for x in a.aliases if x not in exact]
    parts = [r"\b%s\b" % re.escape(x) for x in exact] + [r"(?i:\b%s\b)" % re.escape(x) for x in loose]
    return re.compile("|".join(parts))


def _to_float(text: str) -> float:
    return float(text.replace(",", ""))


def _canonical_unit(analyte: LabAnalyte, unit: str) -> str | None:
    """The table's spelling of `unit` for this analyte (case and spacing ignored), or None."""
    def norm(x: str) -> str:
        return re.sub(r"\s+", "", x).replace("×", "x").replace("μ", "µ").lower()
    key = norm(unit)
    for u in analyte.units:
        if norm(u) == key:
            return u
    return None


def _rows(analyte: LabAnalyte, months: float | None, patient_sex: str | None) -> list[LabRange]:
    return [r for r in analyte.ranges
            if (months is None or r.age_min_months <= months < r.age_max_months)
            and (r.sex == "any" or patient_sex is None or r.sex == patient_sex)]


def _fmt(v: float) -> str:
    return ("%.2f" % v).rstrip("0").rstrip(".")


def _describe(rows: list[LabRange], unit: str, months: float | None) -> str:
    def one(r):
        rng = ("%s-%s" % (_fmt(r.low), _fmt(r.high)) if r.low is not None and r.high is not None
               else "< %s" % _fmt(r.high) if r.high is not None else "> %s" % _fmt(r.low))
        who = "" if months is not None and r.sex == "any" else " (%s-%s months%s)" % (
            _fmt(r.age_min_months), _fmt(r.age_max_months), "" if r.sex == "any" else ", " + r.sex)
        return "%s %s%s" % (rng, unit, who)
    return "; ".join(one(r) for r in rows)


def _within(stated: float, expected: float | None, tol: float) -> bool:
    if expected is None or expected <= 0:
        return True
    if stated <= 0:
        return False
    return 1 / tol <= stated / expected <= tol


def _stated_range(note: str, analyte: LabAnalyte, value_unit: str | None, unit_re: re.Pattern):
    """(low, high) in canonical units from a "(normal ...)" note, or None when it cannot be read."""
    for m in re.finditer(_NUM + r"\s*([^\s\d()<>≤=,;-][^\s()<>,;]*)", note):  # every unit written in the note
        if _canonical_unit(analyte, m.group(2)) is None:
            return None  # a unit that is not this lab's: the note may not be about this lab
    unit_match = unit_re.search(note)
    unit = _canonical_unit(analyte, unit_match.group(1)) if unit_match else value_unit
    if unit is None:
        return None
    factor = analyte.units[unit]
    between = _BETWEEN.search(note)
    if between:
        return _to_float(between.group(1)) * factor, _to_float(between.group(2)) * factor
    upper = _UPPER.search(note)
    if upper:
        return None, _to_float(upper.group(1)) * factor
    return None


def check_item(item: Item, table: LabTable | None = None) -> list[LabFinding]:
    table = table or lab_table_service.load_table()
    if not table.analytes:
        return []
    settings = rubric_service.load_rubric().get("lab_check", {})
    tol = float(settings.get("range_tolerance_ratio", DEFAULT_TOLERANCE))
    floors = settings.get("severity_floor", {})
    months, patient_sex = age_months(item), sex(item)
    all_units = [u for a in table.analytes for u in a.units]
    unit_re = re.compile(_unit_pattern(all_units), re.I)
    value_re = re.compile(_NUM + r"\s*" + _unit_pattern(all_units), re.I)
    aliases = [(a, _alias_pattern(a)) for a in table.analytes]
    findings = []
    for part, option, sentence in segments(item):
        hits = sorted(((m.start(), m.end(), a) for a, pat in aliases for m in pat.finditer(sentence)),
                      key=lambda h: h[0])
        hits = [h for i, h in enumerate(hits) if i == 0 or h[0] >= hits[i - 1][1]]  # overlapping aliases: first wins
        seen = set()
        for i, (start, end, analyte) in enumerate(hits):
            clause = sentence[end:hits[i + 1][0] if i + 1 < len(hits) else len(sentence)]
            first = _FIRST_NUMBER.search(clause)
            if first is None or first.start() > _MAX_GAP or analyte.id in seen:
                continue
            if _other_fluid(sentence[:end], clause[:first.start()]):  # the name itself may say "serum"
                continue
            value_match = value_re.match(clause, first.start())
            if value_match is None:  # its own result has no unit this table knows ("2+", "5.6%")
                continue
            seen.add(analyte.id)
            note_match = _NOTE_AFTER_VALUE.match(clause, value_match.end())
            finding = _check_one(item, part, option, sentence, analyte, value_match, note_match, unit_re,
                                 months, patient_sex, tol, table.version)
            if finding.problems:
                finding.severity = None if part == "distractor" else max(
                    int(floors.get(p, DEFAULT_SEVERITY)) for p in finding.problems)
                if not finding.curated:
                    finding.notes.append("from a lab table row a curator has not yet confirmed (%s)" % table.version)
                findings.append(finding)
    return findings


def _check_one(item, part, option, sentence, analyte, value_match, note_match, unit_re, months, patient_sex,
               tol, version) -> LabFinding:
    value, written_unit = _to_float(value_match.group(1)), value_match.group(2)
    unit = _canonical_unit(analyte, written_unit)
    note = note_match.group(1) if note_match else ""
    rows = _rows(analyte, months, patient_sex)
    finding = LabFinding(item_id=item.id, part=part, option=option, text=sentence, analyte=analyte.id,
                         name=analyte.name, stated=(value_match.group(0) + (" " + note if note else "")).strip(),
                         value=value, unit=written_unit, stated_range=note.strip("() "),
                         expected=_describe(rows, analyte.canonical_unit, months),
                         patient_age_months=months, patient_sex=patient_sex, table_version=version,
                         curated=analyte.curated)
    if months is None:
        finding.notes.append("patient age not stated: compared with every age band")
    if unit is None:
        finding.problems.append("unexpected_unit")
        finding.notes.append("%s is reported in %s, not %s" % (analyte.name, ", ".join(analyte.units), written_unit))
        return finding
    canonical = value * analyte.units[unit]
    if not analyte.possible.low <= canonical <= analyte.possible.high:
        finding.problems.append("implausible_value")
        finding.notes.append("%s %s %s is outside what can occur (%s-%s %s)" % (
            analyte.name, _fmt(value), written_unit, _fmt(analyte.possible.low), _fmt(analyte.possible.high),
            analyte.canonical_unit))
    if note:
        stated = _stated_range(note, analyte, unit, unit_re)
        if stated is None:
            finding.notes.append("stated normal range could not be read: %s" % note)
        elif not rows:
            finding.notes.append("the lab table has no %s range for this patient's age" % analyte.name)
        else:
            low, high = stated
            fits = any((high is None or _within(high, r.high, tol)) and (low is None or _within(low, r.low, tol))
                       for r in rows)
            if not fits:
                finding.problems.append("range_mismatch")
                finding.notes.append("stated %s differs from the table's %s by more than a factor of %s" % (
                    finding.stated_range, finding.expected, _fmt(tol)))
    return finding
