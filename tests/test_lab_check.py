"""Step 4: lab values and stated normal ranges checked by code against the lab reference table.

Invented sentences only. A patient's abnormal value is the case, never a finding.
"""

import pytest

from checks import lab_check, routing
from pipelines.pipeline_item_review import code_finding_notes
from schemas.claim_schema import Claim, ClaimSet
from schemas.item_schema import Item
from services import lab_table_service

CBC = ("A complete blood count shows a hemoglobin concentration of 9.7 g/dL, leukocyte count 19,000/mm^3, "
       "platelet count 800,000/mm^3, and erythrocyte sedimentation rate of 95 mm/hr.")
CRP = "The serum C-reactive protein concentration is 15 mg/dL (normal < 10 mg/dL)."


def item(stem, rationale="r", options=None, key="A"):
    return Item(id="ITEM-L", version=1, category="x", stem=stem, options=options or {"A": "a", "B": "b"}, key=key,
                rationale=rationale)


def found(stem, **kw):
    return [(f.analyte, f.problems) for f in lab_check.check_item(item(stem, **kw))]


def test_a_normal_range_ten_times_too_high_is_caught_and_abnormal_patient_values_are_not():
    [f] = lab_check.check_item(item("A 9-year-old boy has had fever for 3 weeks. %s %s" % (CBC, CRP)))
    assert (f.analyte, f.problems, f.severity) == ("crp", ["range_mismatch"], 2)
    assert f.stated == "15 mg/dL (normal < 10 mg/dL)" and f.expected == "< 1 mg/dL"
    assert f.patient_age_months == 108 and f.patient_sex == "male" and not f.curated
    assert any("not yet confirmed" in n for n in f.notes)


@pytest.mark.parametrize("stem", [
    "A 4-year-old has a CRP of 2.3 mg/dL (normal < 1 mg/dL).",        # within a factor of 2: labs differ
    "A 6-year-old has a CRP of 15 mg/L (normal < 10 mg/L).",           # mg/L converted
    "A 10-year-old has a serum sodium of 128 mEq/L (normal 135-145 mEq/L).",
    "An 8-month-old has a leukocyte count of 12 x 10^9/L (normal 6-17.5 x 10^9/L).",
    "A 15-year-old girl has a hemoglobin of 11 g/dL (reference range 12-16 g/dL).",
    "A 3-year-old was given potassium chloride 1 mEq/kg.",             # a dose, not a lab value
    "A 7-year-old's CRP was elevated.",                                # no value: nothing to check
])
def test_correct_ranges_abnormal_values_and_doses_are_not_findings(stem):
    assert found(stem) == []


@pytest.mark.parametrize("stem,problem", [
    ("A 2-year-old has a CRP of 4 g/dL.", "unexpected_unit"),
    ("A 6-year-old has a hemoglobin of 97 g/dL.", "implausible_value"),
    ("A 15-year-old girl has a hemoglobin of 11 g/dL (reference range 120-160 g/dL).", "range_mismatch"),
    ("A 5-year-old has a platelet count of 300,000/mm^3 (normal 15,000-45,000/mm^3).", "range_mismatch"),
])
def test_wrong_units_impossible_values_and_wrong_ranges_are_findings(stem, problem):
    [(analyte, problems)] = found(stem)
    assert problem in problems


def test_the_age_and_sex_bands_decide_the_range():
    teen_girl = "A 15-year-old girl has a hemoglobin of 11 g/dL (normal 12-16 g/dL)."
    assert found(teen_girl) == []
    # with no age stated, every band is tried: flagged only when none fits
    assert found("A girl has a hemoglobin of 11 g/dL (normal 10.5-13.5 g/dL).") == []
    no_age = lab_check.check_item(item("A girl has a CRP of 15 mg/dL (normal < 10 mg/dL)."))[0]
    assert no_age.problems == ["range_mismatch"] and any("age not stated" in n for n in no_age.notes)


def test_a_finding_in_a_distractor_has_no_severity_and_the_tolerance_is_a_rubric_setting(monkeypatch):
    [f] = lab_check.check_item(item("A 9-year-old.", options={"A": "a", "B": "CRP of 15 mg/dL (normal < 10 mg/dL)"}))
    assert f.part == "distractor" and f.severity is None
    from services import rubric_service
    patched = {**rubric_service.load_rubric(), "lab_check": {"range_tolerance_ratio": 20}}
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: patched)
    assert found("A 9-year-old has a CRP of 15 mg/dL (normal < 10 mg/dL).") == []


def test_no_table_means_no_findings(set_config):
    set_config({"LabTable": {"Path": ""}})
    assert lab_table_service.load_table().analytes == []
    assert found("A 9-year-old has a CRP of 15 mg/dL (normal < 10 mg/dL).") == []


def test_a_lab_finding_routes_its_claim_and_names_itself_in_the_harm_list():
    it = item("A 9-year-old boy has had fever for 3 weeks. " + CRP)
    claim = Claim(id="ITEM-L-v1-C01", item_id="ITEM-L", item_version=1, part="stem", option=None,
                  role="presented_as_correct", kind="case_detail", topic="diagnosis", proposition=CRP, quote=CRP)
    labs = lab_check.check_item(it)
    review = routing.review_item(it, ClaimSet(item_id="ITEM-L", item_version=1, status="ok", claims=[claim]),
                                 [], [], [], lab_findings=labs)
    [rc] = review.routed_claims
    assert rc.severity == 2 and rc.lab_findings and rc.route == "standard_sme"
    assert any(r.startswith("code lab check: range_mismatch") for r in rc.reasons)
    [concern] = [c for c in review.harm_concerns if c.concern_type == "lab_value"]
    assert concern.raised_by == ["code lab check"] and concern.strength == "code_calculation"
    assert review.risk == 2
    assert "range_mismatch" in code_finding_notes([], [], labs)[0]


def test_a_lab_finding_no_claim_quotes_still_routes_the_item():
    it = item("A 9-year-old boy has had fever for 3 weeks. " + CRP)
    review = routing.review_item(it, ClaimSet(item_id="ITEM-L", item_version=1, status="ok", claims=[]),
                                 [], [], [], lab_findings=lab_check.check_item(it))
    assert review.route == "standard_sme" and review.risk == 2
    assert [c.concern_type for c in review.harm_concerns] == ["lab_value"]


@pytest.mark.parametrize("stem", [
    "A 6-year-old has a urine sodium concentration of 60 mEq/L.",
    "Urine electrolytes | Sodium | 80 mEq/L Potassium | 25 mEq/L Chloride | 100 mEq/L",
    "Potassium should be added to the IV fluids at a concentration of 20 to 40 mEq/L.",
    "Platelet count | 225,000/mm^3 Prothrombin time | 15 sec (normal 11 to 13.5 sec)",       # the note is PT's
    "Serum C-reactive protein | 0.9 mg/dL Serum CXCL9 | 240,000 pg/mL (normal: ≤ 647 pg/mL)",
    "Urinalysis | Glucose | 2+ Protein | 1+ Blood urea nitrogen | 2 mg/dL",                  # its result has no unit
    "Hemoglobin A1c | 5.6% Blood urea nitrogen | 19 mg/dL",
    "Neutropenia; platelets < 100,000/L; absolute neutrophil count < 1000/μL",
])
def test_other_fluids_and_other_rows_in_a_table_are_not_read_as_this_lab(stem):
    assert found("A 10-year-old boy. " + stem) == []


def test_a_serum_value_after_a_urine_value_is_still_checked():
    assert found("A 10-year-old boy has a urine sodium of 20 mEq/L and a serum sodium of 15 mEq/L.") == [
        ("sodium", ["implausible_value"])]


def test_the_greek_mu_reads_as_micro():
    assert found("A 10-year-old boy has a platelet count of 300,000/μL (normal 150,000-450,000/μL).") == []
