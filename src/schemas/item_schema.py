"""Contract for an exam item, whatever source it comes from.

The synthetic JSON file and the planned SQL Server item bank must both produce exactly this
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
    references: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _key_is_an_option(self):
        if self.key not in self.options:
            raise ValueError("key %r is not one of the options %s" % (self.key, sorted(self.options)))
        return self
