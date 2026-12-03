"""Loads system prompts from src/prompts/.

Anchored to this file rather than the working directory, so it resolves the same
way locally and in the container (where src/'s contents are copied to /app/).
prompt_snapshot() exists so each run record can carry the exact prompt text and
a hash of it: prompts change over time, and a record must show which version
produced a report even if the repo history doesn't.
"""

import hashlib
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def prompt_snapshot() -> dict[str, dict[str, str]]:
    """{name: {"sha256": ..., "text": ...}} for every prompt file."""
    snapshot = {}
    for path in sorted(PROMPTS_DIR.glob("*.md")):
        text = load_prompt(path.stem)
        snapshot[path.stem] = {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text}
    return snapshot
