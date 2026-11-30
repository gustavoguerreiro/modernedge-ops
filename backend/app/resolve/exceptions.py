"""Exceptions: everything the system could not resolve or chose to flag.

Each exception becomes a row of output/exceptions.csv:
    source, record_ref, issue, action_taken, confidence

`confidence` is how sure we are that `action_taken` is right, from 0 to 1:
  * 1.0   the rule is clear and was applied; flagged so a person knows
          (e.g. a form missing an approval was ignored, as the rules say)
  * 0.5-0.9 a reasonable call on ambiguous data; worth a look
  * < 0.5 a guess or nothing could be done; needs a person
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Flag:
    source: str        # where the record came from, e.g. "contracts", "hr_roster"
    record_ref: str    # which record: file and row, posting id, ...
    issue: str         # what is wrong or ambiguous
    action_taken: str  # what the system did about it
    confidence: float  # see module docstring

    def __post_init__(self):
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence must be between 0 and 1, got {self.confidence}")

    def row(self) -> dict:
        return asdict(self)


class Flags(list[Flag]):
    """The exceptions raised by one build, in the order they were found."""

    def add(self, source: str, record_ref: str, issue: str, action_taken: str,
            confidence: float) -> None:
        self.append(Flag(source, record_ref, issue, action_taken, round(confidence, 2)))
