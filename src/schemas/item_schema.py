"""Contract for an exam item, whatever source it comes from.

The synthetic JSON file and the SQL Server item bank (MOCAPeds) must both produce exactly this
shape, so nothing downstream knows or cares where an item came from. extra="forbid" makes a
source that adds or renames columns fail loudly instead of silently dropping data.
"""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: int = Field(default=1, ge=1)
    category: str
    stem: str
    options: dict[str, str] = Field(min_length=2)
    key: str
    rationale: str
    references: list[str] = Field(default_factory=list)  # library document ids the item relies on
    # The item's own reference list as the item bank cites it (free text, one citation each). Not
    # library ids: step 7c resolves these into library documents. Never sent to a reviewer model.
    citations: list[str] = Field(default_factory=list)
    # Images or videos in the item that no model here can see; the review says so and routes the
    # item to a person (checks/routing.py).
    unseen_media: list[str] = Field(default_factory=list)
    source: str = ""  # where the item came from, e.g. "MOCAPeds.Question 1234 (Active)"

    @model_validator(mode="after")
    def _key_is_an_option(self):
        if self.key not in self.options:
            raise ValueError("key %r is not one of the options %s" % (self.key, sorted(self.options)))
        return self
