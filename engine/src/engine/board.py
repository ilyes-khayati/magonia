"""The researcher's board as memory Magon can cite.

What the researcher pins is what they chose to keep: findings computed in the workspace,
earlier answers, passages of papers and their own notes. Magon is given these as numbered
evidence, cited [B1], [B2]… like papers, each with how far it can be trusted:

- computed: a card or experiment computed in this workspace from the researcher's data
- checked: an earlier answer whose checks ran and passed
- unchecked: an earlier answer no check examined; it can be recalled as what was said, never
  as a finding
- passage: a paper's words, pinned by the researcher
- note: the researcher's own words, to be quoted as theirs and never stated as a finding
- changed: a card whose result is no longer what was pinned (the data or the analysis
  changed); given with what it said then and what it says now

An earlier answer whose checks failed is never given as evidence. When the board holds more
than fits the prompt, the items closest to the question are given.
"""

import re
from dataclasses import dataclass

from engine.literature import keywords
from engine.window import tokens

TRUST = {
    "computed": "computed in this workspace",
    "checked": "an earlier answer whose checks ran and passed",
    "unchecked": "an earlier answer no check examined: recall it as what was said, never as a "
    "finding",
    "passage": "a passage of a paper, in its words",
    "note": "the researcher's own note: quote it as theirs, never as a finding",
    # a live card whose result is no longer what was pinned (#170): both are given
    "changed": (
        "computed in this workspace, but its result changed since it was pinned: give what "
        "it says now, and say that it differs from what was pinned"
    ),
}
MAX_GIVEN = 8  # board items given with one question
# tokens of the model's window the board may take: eight long pinned answers took about half of
# it, and the question with the workspace's facts was dropped from the window (demo, 1 Dec)
ROOM = 1500
CITE = re.compile(r"\s?\[B(\d+)\]")

RULES = (
    "The board items above are what the researcher pinned. Where one answers the question, "
    "use it and cite it as [B1], [B2]…, as you cite papers. Do not cite a board item for "
    "something it does not say."
)
# said only when a note is given: said always, the model called its own sentences "your note"
# (demo, 5 Dec)
NOTE_RULE = (
    "A note is the researcher's own words: say so (for example 'your note says…') and do not "
    "present it as a finding."
)


@dataclass
class Pinned:
    title: str
    text: str
    trust: str  # computed, checked, unchecked, passage, note, changed or failed
    pinned: str = ""  # the date it was pinned
    n: int = 0  # its number among the items given, set by given()

    def to_dict(self) -> dict:
        return {"n": self.n, "title": self.title, "trust": self.trust, "pinned": self.pinned}


def given(
    board: list[Pinned], question: str, limit: int = MAX_GIVEN, room: int = ROOM
) -> list[Pinned]:
    """The items given with a question, numbered from 1, in board order: the most relevant,
    at most limit of them, while they fit in room tokens of the model's window."""
    usable = [b for b in board if b.trust in TRUST and b.text.strip()]

    def words(t: str) -> set[str]:
        return {w.lower() for w in keywords(t, most=500).split()}

    asked = words(question)

    def overlap(b: Pinned) -> int:
        return len(asked & words(f"{b.title} {b.text}"))

    keep, used = [], 0
    for i in sorted(range(len(usable)), key=lambda i: (-overlap(usable[i]), i))[:limit]:
        cost = tokens(f"{usable[i].title} {usable[i].text}") + 15
        if used + cost <= room:  # a long item is left out; a shorter one may still fit
            keep.append(i)
            used += cost
    usable = [usable[i] for i in sorted(keep)]
    return [Pinned(b.title, b.text, b.trust, b.pinned, n) for n, b in enumerate(usable, start=1)]


def block(items: list[Pinned]) -> str:
    """The board items as the model reads them."""
    lines = ["From the researcher's board:"]
    for b in items:
        date = f", pinned {b.pinned[:10]}" if b.pinned else ""
        lines.append(f"[B{b.n}] {b.title} ({TRUST[b.trust]}{date}): {b.text[:1500]}")
    notes = any(b.trust == "note" for b in items)
    return "\n".join(lines) + "\n\n" + RULES + (f" {NOTE_RULE}" if notes else "")


def check(answer: str, items: list[Pinned]) -> tuple[str, list[int], list[int]]:
    """Keep only citations to the board items given; report those cited and those removed."""
    cited, removed = [], []

    def keep(match: re.Match) -> str:
        n = int(match.group(1))
        if 1 <= n <= len(items):
            if n not in cited:
                cited.append(n)
            return match.group(0)
        if n not in removed:
            removed.append(n)
        return ""

    return CITE.sub(keep, answer), cited, removed
