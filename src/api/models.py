"""The decision form as posted by the browser, turned into the same HumanDecision the CLI builds.

Form fields arrive as strings (an empty select is ""), so blanks become None here and the rules
stay in one place: schemas/decision_schema.py for shape, checks/decision_check.py for policy.
"""

from pydantic import BaseModel, ValidationError

from schemas.decision_schema import HumanDecision


class DecisionForm(BaseModel):
    csrf_token: str = ""
    review_sha256: str = ""
    verdict: str = ""
    action: str = ""
    role: str = ""
    decided_by: str = ""
    rationale: str = ""
    severity: str = ""
    evidence: str = ""        # one reference per line
    claim_id: str = ""
    finding_id: str = ""
    supersedes: str = ""

    def to_decision(self, review_id: str) -> tuple[HumanDecision | None, list[str]]:
        """The decision, or the problems that stop it being one (all of them, worded for a person)."""
        problems = []
        severity = finding = None
        if self.severity.strip():
            try:
                severity = int(self.severity)
            except ValueError:
                problems.append("severity must be a number from 0 to 4")
        if self.finding_id.strip():
            try:
                finding = int(self.finding_id)
            except ValueError:
                problems.append("finding must be a finding number from this review")
        try:
            decision = HumanDecision(
                item_review_id=review_id, claim_id=self.claim_id.strip() or None, finding_id=finding,
                verdict=self.verdict.strip(), action=self.action.strip(), severity=severity,
                rationale=self.rationale, decided_by=self.decided_by, role=self.role.strip(),
                evidence=[line.strip() for line in self.evidence.splitlines() if line.strip()],
                supersedes=self.supersedes.strip() or None)
        except ValidationError as exc:
            labels = {"rationale": "a rationale", "decided_by": "your name", "severity": "severity"}
            for err in exc.errors():
                field = str(err["loc"][0]) if err["loc"] else "form"
                problems.append("%s: %s" % (labels.get(field, field), err["msg"]))
            return None, problems
        return (None, problems) if problems else (decision, [])
