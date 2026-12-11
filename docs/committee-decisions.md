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

## 4. Teaching points and the stem case check

Settings: `"case_check"` in `configs/rubric.json`. Code: `src/checks/case_check.py`,
`src/checks/claim_validation.py`.

Claims are teaching points, not atomic facts (chosen 2026-12-10): splitting one fact per claim lost
the context that makes a statement right or wrong (a lab value without its normal range; a criteria
list without its exception). Extraction now gives:

| Part | Claims |
| --- | --- |
| Stem | Every detail about the patient as a `case_detail`, grouped so a value keeps its units and range; any care given as `care`; and a patient profile (age, sex, weight, ...) with quotes code checks |
| Options | One per option: `answer_choice` for a bare label (tested by the blind answer, not judged), otherwise `care` or `assertion` |
| Rationale | One claim per condition or topic, usually one per paragraph |

Every claim except a bare answer choice is judged, always with the patient profile and the whole
stem attached. The judge splits each claim into its points and gives each point its own status and
quotes (step 2c); code combines them, so one wrong point cannot hide in a mostly right paragraph:

| Points | Claim status |
| --- | --- |
| Any point contradicted (then conflicting, then expired) | That status |
| Every point supported | supported |
| Some supported, the rest not found | partly_supported: routes exactly like not_found |
| None supported | not_found |

The review page lists each point with its status and checked quote. Before this, patient details were skipped unless a library document matched them;
with no curated library every stem detail was skipped, which hid a wrong CRP normal range.

Both reviewer models then check every stem detail against this patient (units, normal ranges for
age and sex, plausibility, consistency), from their own knowledge, without the options or key.

| Situation | Draft rule |
| --- | --- |
| Either model calls a detail inconsistent | The item goes at least to `inconsistent_route` (standard SME); listed as a possible harm, model judgement only |
| A case check fails | Default route |
| A stem value no claim quotes | Code adds a claim for its sentence (`coverage`) |
| A model did not list a value in the detail | Broken down (`coverage`) |
| Inconsistent, unsure, low confidence, unrated, failed, models disagree, or no case check ran | Broken down (`not_cleared`) |
| The detail states a dose or mentions a vaccine | Always broken down (`high_risk`) |
| The item is in the audit sample (`audit_sample_percent`, 10, fixed by item id) | Every detail broken down (`audit`), to measure what the case check misses |
| A case detail both reviewers rated 0, both case checks called consistent (not low confidence), but a reviewer rated with low confidence | Low confidence is not a concern on its own (`waive_low_confidence_when_cleared`), so with no other concern it is logged for sampled audit (chosen 2026-12-10). On one test item this moved 4 of 9 stem details off the content specialist queue |

Broken down means split into clauses that each hold one value (a value keeps its units and any range
in brackets), each judged against sources with the whole case attached. Which rule fired, and why,
is stored with the review and shown on the review page.

Decisions needed: the audit sample rate; whether low confidence alone should trigger a breakdown;
whether waiving a reviewer's low confidence on a cleared case detail is acceptable;
whether an inconsistent verdict from both models should go to an urgent physician.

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

## 6. Two reviewers and the blind answer

Settings: `"reviewers"`, `"blind_answer"` and `"omissions"` in `configs/rubric.json`

Two reviewer models from different vendors (`reviewer_a`: Claude on Foundry; `reviewer_b`:
gpt-5.2-chat on ABP's LiteLLM proxy) each do two passes, independently:

- **Blind answer**: answer the item from the stem and options only, never seeing the key.
- **Harm review**: grade every judged claim (problem type, severity 0 to 4, confidence) with the
  library evidence and code's dose and age findings in front of them, and name any
  safety-critical omission.

How code combines them (never averaged):

| Situation | Draft rule |
| --- | --- |
| Reviewers rate a claim differently | The claim takes the worst rating |
| Ratings differ by 2 or more levels | Standard SME at least, with the reason |
| Logged for sampled audit | Only if both rated it, neither with low confidence, within `agree_max_gap` (1), and the evidence is verified |
| A reviewer fails or skips a claim | Never logged; the item goes to a person with the reason |
| Two or more blind reviewers reject the key (same or different answers), and one is medium or high confidence | `mismatch_route`: urgent physician |
| Two or more blind reviewers pick the same other answer, any confidence | `mismatch_route`: urgent physician |
| One blind reviewer rejects the key, medium or high confidence, and the other chose the key | `single_reviewer_mismatch_route`: standard SME |
| One blind reviewer rejects the key, medium or high confidence, and no other reviewer answered | `mismatch_route`: urgent physician |
| One blind reviewer picks a different answer with low confidence | `low_confidence_mismatch_route`: standard SME |
| A blind reviewer picks the key but finds another option equally defensible | `defensible_option_route`: standard SME |
| A reviewer names a severity 4 omission | Urgent physician |
| Both reviewers name a severity 3+ omission on the item (not necessarily the same one) | Urgent physician |
| Only one reviewer names a severity 3 omission | `single_reviewer_route`: standard SME |
| Any omission | Counts toward item risk at the severity the reviewer gave |

Every row still sends the item to a person; the confidence and corroboration rules only choose
between an urgent physician and a standard SME. Without the `"omissions"` section every omission
routes by its severity, and without `low_confidence_mismatch_route` or `single_reviewer_mismatch_route`
those mismatches are urgent.

Why: on synthetic items the diseases and drugs are invented, so a model answering blind mostly
says "I do not recognise this" with low confidence and guesses. A single unsure guess is a
weak wrong-key signal; two vendors independently agreeing on another answer is the strongest
one we have. On the first 60 MOCAPeds test items, 16 items had a possible wrong key: 14 from one
reviewer alone, while the other vendor chose the key, and those made 15 of the 21 urgent items.
Only 2 had both vendors against the key. A lone confident
disagreement now goes to a standard SME, who still sees it at the top of the item's possible
harms. For omissions, one reviewer asked for interim management in a rationale (ITEM-004),
which an exam rationale need not cover; the prompt now says so, and a single severity 3
omission no longer pages a physician. A single severity 4 omission still does: catching what
the other vendor missed is why there are two.

Decisions needed: the blind rules once measured on real items (synthetic items cannot settle
them); whether omission corroboration should be per item or per gap; `agree_max_gap`; and
whether low confidence alone should block logging.

## 7. Web search (Tavily)

Settings: `"web_search"` in `configs/rubric.json`; `WebSearch` and `Tavily` in config.

The curated library stays the authority. The web is used for two things: noticing that guidance
may have changed (the judge's currency flags), and the web check of points nothing in the library
or the item's references confirmed (step 3, below).

| Situation | Draft rule |
| --- | --- |
| Which sites | Only `WebSearch:TrustedDomains` and their subdomains. Draft, widened 2026-12-10: aap.org (with Red Book and AAP journals), cdc.gov, fda.gov, nih.gov (DailyMed, NCBI Bookshelf/StatPearls, PubMed Central, NIH institutes), medlineplus.gov, who.int, acog.org, heart.org and ahajournals.org (AHA statements, such as the Jones criteria), rheumatology.org, idsociety.org, pids.org. Results from any other site are dropped by code. nih.gov includes PubMed Central, which hosts any journal article, not only guidance. |
| What leaves ABP | A query of at most 12 clinical keywords written by the judge. Code refuses one with exam wording, an option letter, or 6+ consecutive words copied from the item; the judge is told why. Every query sent is recorded. |
| A web page agrees or says nothing new | No effect |
| A trusted page states newer or different guidance than the library | A currency flag: the evidence status and severity are unchanged, the claim cannot be logged, and it goes to a standard SME, or, when the claim is high-risk, to `currency_flag_high_risk_route` (standard SME since the 7d pilot: uncurated web evidence alone does not make a claim urgent) |
| The judge raises a flag code cannot confirm (page not returned, quote not word for word) | Treated the same, with the reason shown |
| A high-risk claim (drug, dose, vaccine, care given, or the keyed answer) | The judge must search the web (`require_check_on_high_risk`). Code checks the tool trace: if no search was sent and answered (never called, every query refused by the guard, or every call failed), the judgement is needs_review with "web currency not checked", so "found nothing newer" is never confused with "never looked". A search that finds nothing counts as checked. Other claims may skip the web. |
| Library currency sweep | For each current document with an `issuer_domain`, search that site for pages published since it. Each page found is a curator task; nothing edits the library. "None found" is not proof a document is current. |

**Web check (step 3, rubric `"web_check"`, `WebSearch:CheckUnconfirmed`, default on when web search is on).**
After the judge, a separate model with only `search_web` takes each claim whose status is not_found or
partly_supported and looks up the points still not found. It sees the claim and the case, never the
options, key or rationale. For each point it answers supports, contradicts or nothing found, with the
page and a quote; code checks every quote word for word against the saved page.

| Web check result | Draft rule |
| --- | --- |
| A trusted page contradicts a point (quote checked) | The evidence status is unchanged. A concern ("web contradicted" in the possible harm list): the claim goes at least to a standard SME (`contradicts_route`), or `contradicts_high_risk_route` when the claim is high-risk (standard SME since the 7d pilot) |
| A trusted page supports a point (quote checked) | Shown to the reviewers and on the page. Clears nothing: the status stays not_found or partly_supported, and the claim routes as before |
| Nothing found | Shown as "nothing found", or "not searched" when no search was sent; no effect |
| A fact about this patient only (their history, findings, own results) | "Not checkable": no website can confirm what happened to this patient, and an abnormal value is the case, not an error. Only general facts (normal ranges, units, criteria, timing, typical findings) are checked |
| The web check failed, a quote is not on the page, or a point was not answered | A concern: the claim goes to a person with the reason |

Decisions needed: whether a checked confirmation from a trusted site should ever let a claim be logged
instead of reviewed; whether a contradiction on a low-risk claim belongs with a standard SME.

Decisions needed: the trusted domain list; whether a flag on a non-high-risk claim should go to
a content specialist instead of a standard SME; how often the sweep runs and who owns its tasks; whether the web check should be
required on every claim rather than only high-risk ones (more Tavily calls).

## 8. Harmful distractors

Settings: `"distractor_harm"` in `configs/rubric.json`. Code: `src/checks/distractor_harm.py`.
Switch: `Pipeline:DistractorHarm` in config, **off by default** (a per-run scope choice, not a
rubric rule). Off, reviewers are not asked, nothing is listed and nothing routes on it; the stored
review records `distractor_harm_evaluated: false` and the review page says so. The blind answer
and the option claims still run: they test the key, not the wrong answers.

A wrong option that would harm a patient if a physician chose it and acted on it is not a defect:
a dangerous wrong answer can be good teaching. Elsewhere a wrong distractor is "the item working"
with severity 0. ABP still needs to know which items contain one, so it is recorded separately.

| Situation | Draft rule |
| --- | --- |
| Where the rating comes from | Code dose check (a distractor dose outside the library rule gets the floor it would carry in the key), code age check (a distractor drug below its age limit), and each reviewer's harm-if-chosen rating for every distractor. Joined per option; the worst wins; every source is kept. |
| Harm if chosen 1 or more | Listed on the item (`harmful_distractors`) with its sources |
| Harm if chosen 3 or more (`review_min_severity`) | Also keeps the item out of logged_with_sampled_audit: routes it at least to standard_sme (`review_route`). Never urgent on that account (option B, chosen 2026-12-05). |
| A reviewer ran but did not rate a distractor | Harm unknown: routes to `review_route` with the reason |
| Item risk | Never changed by a distractor |

Decisions needed: the review threshold (3 now; 1 would send nearly every dosing item to a
person); whether an underdose (no or delayed treatment) should count the same as an overdose.

## 9. Claims the library does not address

Settings: `"routing" > "content_specialist"` in `configs/rubric.json`. Code: `src/checks/routing.py`.

On the first 10 real (MOCAPeds test set) items, 219 of 226 judged claims were `not_found`: the
library does not cover those topics yet and most item references are textbooks. Sending each one to
a content specialist produced about 20 claims per item, mostly noise (chosen 2026-12-09).

| Situation | Draft rule |
| --- | --- |
| `not_found` and any concern: a reviewer severity of 1 or more, reviewers who did not both rate it with confidence (low confidence counts), a high-risk signal, a judgement that is not verified, or a web currency flag | content_specialist, as before |
| `not_found` and none of those | logged_with_sampled_audit (`without_concern_route`), with the reason "library does not address it ... no reviewer or code concern" |
| The item | Lists how many claims were logged this way; takes the most urgent route of everything else |

On those 10 items: 207 claims to a content specialist became 72; no item's route changed.
`only_with_concern: false` restores the old rule. Decision needed: whether the committee accepts
logging unsupported claims that nobody raised a concern about, and the audit sample rate for them.

## 10. Lab values and normal ranges (build step 4)

Settings: `"lab_check"` in `configs/rubric.json`; the table is `data/raw/lab_reference.json` (`LabTable:Path`).

Two reviewer models both caught MOCAPEDS-342's "CRP 15 mg/dL (normal < 10 mg/dL)" in one run and
rated it severity 0 in the next. A wrong normal range or unit is arithmetic, so code checks it,
the same way every time, like dose math.

| Code finds | Draft rule |
| --- | --- |
| A normal range the item states that is more than a factor of 2 (`range_tolerance_ratio`) from every table range for the patient's age and sex | `range_mismatch`, severity 2 |
| A value in a unit the lab is never reported in (e.g. CRP in g/dL) | `unexpected_unit`, severity 2 |
| A value that cannot occur in a living child (outside the row's `possible` band) | `implausible_value`, severity 2 |
| A patient value outside the normal range | Nothing: that is the case being described |
| The patient's age is not stated | Every age band is tried; flagged only when none fits |
| A finding in a distractor | Recorded without a severity |

A finding attaches to the claims that quote its sentence and routes like a dose finding (severity
2: a standard SME); one no claim quotes still routes the item. It appears in the possible harm list
as "lab value" with the table row as evidence.

What code reads, and skips on purpose (a skipped value is still seen by the reviewer models):
a lab named in another fluid or a solution (urine sodium, CSF glucose, potassium added to IV fluids);
a result with no unit the table knows ("Glucose | 2+", "Hemoglobin A1c | 5.6%"); and a "(normal ...)"
note anywhere but right after the value, so a lab table's note for the next row is not misread.

First sweep (2026-12-10, code only, all 1,390 MOCAPeds items): 8 findings in 7 items, each a real
error in the item: hemoglobin written in mg/dL (5 sentences in 4 items), CRP in g/L, glucose in
g/dL, and MOCAPEDS-342's CRP normal range. Before the parsing limits above, the same sweep gave 28
findings, 20 of them false (mostly urine sodium and the next row's normal range).

The table (CRP, ESR, hemoglobin, leukocytes, platelets, sodium, potassium, glucose) was written as a
draft to make the check work. **Every row is uncurated** (`"curated": false`, empty `source`), and
findings say so. Decisions needed: who curates the table and against which source; which labs to
add; whether a factor of 2 is the right tolerance; the severity of each finding.


## 11. Minor concerns (after the 7d pilot)

Settings: `"harm_concerns"` in `configs/rubric.json`.

A possible harm raised by **one model alone**, with **no source** behind it, rated **0 to
`minor_max_severity`** (default 1), is marked minor. It stays in the stored review and on the page,
listed apart under "Minor"; it is left out of the pilot's rates. A concern with no severity (a
possible wrong key) is never minor. Routing does not use the mark.

Why: in the pilot (80 revised questions, 40 never-revised controls matched by creation year), these
were as common on controls as on revised questions, mostly a single reviewer's rating of 1 and mild
omissions. With them counted, 90% of controls had a concern; without them, 62% (revised: 96%).

**Decided 2026-12-11: minor concerns go to sampled audit** (`minor_to_sampled_audit`, routing rule 12).
A claim whose only concern is minor is logged for sampled audit: every reviewer rated it, at most one
above 0 and that one no higher than `minor_max_severity`; no code finding, high-risk signal, web
concern or currency flag; the judgement verified. An omission one reviewer rated that low is logged
the same way. The rating is kept, so item risk is unchanged. Everything else still goes to a person:
failures, unverified judgements (for example support only from uncurated sources), contradictions,
high-risk claims the library does not address, rejected claims, images the review could not see.

Effect on the pilot (offline reroute of the same 120 reviews): 1 of 40 controls and 0 of 80 revised
questions now go to sampled audit. Of the other 17 questions whose concerns are all minor, every one
is held by something that is not a concern: a high-risk claim the library does not address, a
judgement resting only on uncurated sources, a web check that could not be checked, rejected claims or
unseen images. Most of that is the missing curated library (MOCAPeds questions are judged against their
own references only, all uncurated).

Still open: whether 1 is the right ceiling.
