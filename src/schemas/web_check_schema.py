"""Step 3: the web check of points the library and the item's references could not confirm.

A web page is uncurated: it never changes a claim's evidence status, which rests on the library
and the item's references alone. What the web check finds is kept beside the judgement so a person
sees it. A verified contradiction is a concern; a verified confirmation is shown but clears nothing.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# web_not_applicable: a fact about this patient only (their history, findings or results), which no
# website can confirm or contradict.
WebFinding = Literal["web_supports", "web_contradicts", "web_silent", "web_not_applicable"]
NO_PAGE_FINDINGS = ("web_silent", "web_not_applicable")
WebCheckOutcome = Literal["verified", "needs_review", "failed"]


class WebPointOutput(BaseModel):
    """One point as the web check model answered it."""

    model_config = ConfigDict(extra="forbid")

    point: str
    finding: WebFinding
    url: str = ""
    quote: str = ""
    explanation: str = ""


class WebCheckOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    points: list[WebPointOutput]
    explanation: str = ""


class WebPointResult(BaseModel):
    """One point after code checked its quote against the saved page."""

    point: str
    finding: WebFinding
    url: str = ""
    quote: str = ""
    explanation: str = ""
    ok: bool = True  # the quote is on the page word for word and the page is on a trusted site
    reason: str = ""
    retrieved: str = ""
    sha256: str = ""  # the saved copy of the page the quote was checked against


class WebCheck(BaseModel):
    outcome: WebCheckOutcome
    points: list[WebPointResult] = Field(default_factory=list)
    searched: bool = False  # at least one search was sent: "nothing found" is never "never looked"
    explanation: str = ""
    problems: list[str] = Field(default_factory=list)
    tool_calls: list[dict] = Field(default_factory=list)
    prompt_sha256: str = ""
    model: str = ""

    def contradicted(self) -> list[WebPointResult]:
        return [p for p in self.points if p.finding == "web_contradicts" and p.ok]

    def supported(self) -> list[WebPointResult]:
        return [p for p in self.points if p.finding == "web_supports" and p.ok]

    def against_item(self, role: str) -> list[WebPointResult]:
        """Checked points that cut against how the item presents the claim: a contradicted point of
        something presented as correct, or a supported point of something presented as wrong (a wrong
        answer a trusted site backs). A contradicted wrong answer is what the item intends."""
        return self.supported() if role == "presented_as_wrong" else self.contradicted()
