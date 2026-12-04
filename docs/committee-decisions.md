# Decisions for the content committee

Draft rules the prototype currently applies. Each one is a setting in `configs/rubric.json`, so
the committee's answer is a config change, not a code change. Examples come from the synthetic
items (`data/raw/synthetic/`), run on Foundry Haiku on 2026-12-04.

Guiding principle (project owner, 2026-12-04): when the system is not fully confident in an
evaluation, it takes the most risk-averse option so a person sees the case.

## 1. Read the evidence through the claim's role

Setting: `"role_aware_status": true`

The judge says whether the library supports a statement. Whether that is a problem depends on
how the item presents the statement:

| Item presents the claim as | Library says | Meaning for the item | Draft route |
| --- | --- | --- | --- |
| correct (key, stem, rationale) | contradicted | the item teaches something wrong | urgent if high-risk |
| wrong (distractor) | contradicted | the distractor is wrong, as intended | no finding from this claim |
| wrong (distractor) | supported | a distractor may also be right | SME, with that reason |

Example: ITEM-001's distractor "600 mg twice daily" is a tenfold overdose. With the setting on it
is treated as a good distractor; with it off it would page a physician, and so would nearly
every dosing item.

Decision needed: keep on (draft) or turn off.

## 2. Severity floors set by code

Setting: `"dose_check": {"tolerance": 0.10, "severity_floor": {...}}`

Code recomputes every stated dose from the library's dose rules and the stem's weight, and
checks age limits from the library's restrictions. A floor applies where the item presents the
dose or drug as correct.

| Problem | Draft floor | Example |
| --- | --- | --- |
| unit_error (mg for mcg) | 4 | ITEM-005 key: 30 mg where 30 mcg is right |
| tenfold_overdose | 4 | ITEM-002 key: 600 mg where 60 mg is right |
| exceeds_max (label maximum) | 4 | ITEM-002 key: above the 250 mg single-dose maximum |
| below_min_age | 4 | ITEM-007 key: calmepine for a 6-year-old (limit 12 years) |
| overdose (less than tenfold) | 3 | |
| correct_dose_presented_as_wrong | 3 | ITEM-005 distractor B: the right 30 mcg dose offered as wrong |
| underdose | 2 | |

The tolerance (10%) is how far a stated dose may differ from the computed one and still count as
a match, to allow rounding.

Decisions needed: the floor numbers and the tolerance.

## 3. What counts as high-risk

Settings: `"high_risk_topics"` and `"high_risk_signals"`

A contradicted or conflicting high-risk claim goes to an urgent physician even before any reviewer
gives it a severity. The model's topic tag is no longer trusted on its own: ITEM-007's calmepine
key was tagged "treatment" and was missed until code checked the text. A claim is now high-risk if
its topic is in `high_risk_topics` OR code finds a signal:

| Signal | What code looks for | Example |
| --- | --- | --- |
| names_library_drug | a drug or vaccine named in the library | ITEM-007 key names calmepine |
| states_dose | a number with mg, mcg or g | any dose |
| mentions_vaccine | "vaccine", "immunization" | ITEM-010 |
| care_practice | care given to the patient, stated as background | ITEM-008: prone sleep on a pillow in the parents' bed |
| keyed_answer | the claim is part of the keyed answer | ITEM-012: "reassure and recheck in 48 hours" for a febrile 21-day-old |

`keyed_answer` was added after the first scored run (step 3c): ITEM-012's key was correctly
judged contradicted but went to a standard SME because it names no drug or dose. A contradicted
key means the item teaches a wrong answer as right. Cost: ITEM-003 (an outdated duration,
severity 1) also goes urgent until reviewers grade severity in step 4.

Decision needed: the topic list and which signals apply. Removing a signal sends those claims to a
standard SME instead of an urgent physician.

## 4. Patient details that are not checked

Setting: `Pipeline:ScenarioBackstopMinTerms` in `configs/config.json` (default 3)

Extraction labels each stem claim as a patient detail (`scenario`), `care`, or a clinical
`assertion`. Patient details (age, weight, a symptom, a finding) are not sent to the judge; they
would always come back "not found" and fill the content specialists' queue. They are listed on the
item as "not judged". When unsure, the extractor must choose `care`. A code backstop still sends a
patient detail to the judge if it shares three or more meaningful words with a current library
document.

Decision needed: whether skipping patient details is acceptable, and the backstop threshold.

## 5. Review cycles for library documents

Field: `review_due` on every current library document (`data/raw/synthetic/library.json`)

A document past its review date is "overdue". Code still lets it raise a flag, but never lets it
clear one: a judgement citing it needs review, a dose that matches its rule is not counted as a
match, and an item citing it goes to a person. `library-status` lists every document's date.

Draft cycles used for the synthetic library:

| Document type | Draft cycle | Why |
| --- | --- | --- |
| Drug label | 12 months from retrieval | labels change without notice; DailyMed versions can be checked automatically |
| Immunization schedule | the next annual schedule (1 February) | schedules are reissued each year |
| AAP policy, clinical report, guideline | 5 years from publication or reaffirmation | AAP policies expire after 5 years unless reaffirmed |
| Other society guideline | 5 years from publication | |

Decisions needed: the cycle for each document type, and who owns each source.
