"""Read call-out messages with Claude.

Messages arrive in English, Spanish and Albanian, typed by reception or texted
to a manager, and say things like "Mi hijo está enfermo y no puedo ir esta
noche" or "Nesër nuk mund të vij në punë, kam temperaturë". No rule reads
those reliably; a model does.

The model only interprets the words. It does NOT compute dates, decide pay or
pick an employee ID: it reports "tomorrow" as TOMORROW and "on Tuesday" as a
weekday, and code turns those into dates from the time the call was received
(decide.py). That keeps every decision that touches payroll deterministic and
testable, as the brief requires.

Each message is sent once and cached by its content (llm/cache.py).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from app.llm.client import ExtractionFailed, ExtractionUnavailable
from app.resolve.exceptions import Flags

TASK = "callout"


class DayRef(BaseModel):
    """One day the employee will miss, as the message words it."""
    when: Literal["TODAY", "TONIGHT", "TOMORROW", "WEEKDAY", "DATE"] = Field(
        description="TODAY/TONIGHT/TOMORROW as said; WEEKDAY for a named day such as 'on Tuesday' or "
                    "'Friday'; DATE only for an explicit calendar date")
    weekday: Literal["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"] | None = Field(
        description="The named weekday, for WEEKDAY")
    date: str | None = Field(description="YYYY-MM-DD, only for DATE")


class Callout(BaseModel):
    kind: Literal["ABSENCE", "LATE_ARRIVAL", "CONFIRMATION", "OTHER"] = Field(
        description="ABSENCE: someone will miss one or more shifts. LATE_ARRIVAL: will come in late. "
                    "CONFIRMATION: repeats or confirms an earlier call-out, adding no new absence. "
                    "OTHER: anything else (questions, operations chatter)")
    employee_name: str | None = Field(
        description="The absent employee's name exactly as written (in the message or the caller field); "
                    "null if none")
    reason: Literal["SICK", "FAMILY_EMERGENCY", "PERSONAL", "CLINIC", "BEREAVEMENT", "JURY_DUTY", "UNKNOWN"] = Field(
        description="SICK: the employee is ill. FAMILY_EMERGENCY: a family member (e.g. a child) is ill or "
                    "another urgent family matter. PERSONAL: a personal day. CLINIC: a medical appointment / "
                    "clinic day. BEREAVEMENT: a death in the family. JURY_DUTY: jury service. UNKNOWN: not said")
    reason_detail: str = Field(description="Short English summary of the reason, e.g. 'child is sick'")
    bereavement_relation: str | None = Field(
        description="For BEREAVEMENT, who died as stated (e.g. 'father'); otherwise null")
    days: list[DayRef] = Field(description="Every day the employee says they will miss, in order")
    shift_mentioned: Literal["DAY", "NIGHT"] | None = Field(
        description="The shift the message names ('night shift', 'tonight', 'turno de día'), if any")
    building_mentioned: str | None = Field(description="The building or site named, as written")
    stated_contact_time: str | None = Field(
        description="HH:MM (24h) only if the text states when the employee called or texted, e.g. 'texted "
                    "me this morning around 10:32' or 'it's about 11 in the morning'; otherwise null")
    stated_time_is_approximate: bool = Field(description="True if that time is hedged ('about', 'around')")
    uncertain: list[str] = Field(description="Anything you could not interpret with confidence")


SYSTEM = """You read messages about employee absences for a building cleaning company.
Messages come from a reception call log (typed by reception, sometimes a voicemail
transcript) and from an area managers' group chat. They may be in English, Spanish
or Albanian.

Report what the message says, in the JSON schema. Do not compute calendar dates:
report "tomorrow", "tonight", "today", "on Monday" as said. Do not guess: if the
reason, the person or the days are not stated, say UNKNOWN, null, or an empty list,
and note it in "uncertain".

- In the chat, the sender is a manager; the absent employee is the person they
  write about ("Jelena just texted me ...").
- In the call log, the caller field usually names the absent employee.
- A child or family member being sick is FAMILY_EMERGENCY, not SICK.
- "Using my clinic day" or a clinic/medical appointment is CLINIC.
- Someone running late who will still come in is LATE_ARRIVAL, not an absence.
- A call back that only confirms an earlier call-out is CONFIRMATION."""


@dataclass(frozen=True)
class Message:
    """One call-out message, from either source, with where it came from."""
    source: str           # reception_log or area_manager_chat
    source_ref: str       # log row number, or chat message timestamp
    text: str             # what the model reads

    @property
    def sha256(self) -> str:
        return hashlib.sha256(f"{self.source}\n{self.text}".encode()).hexdigest()


def extract_callouts(messages: list[Message], extractor) -> tuple[dict[str, Callout], Flags]:
    """source_ref -> extraction, for every message that could be read."""
    flags = Flags()
    results: dict[str, Callout] = {}
    for message in messages:
        if extractor is None:
            flags.add(message.source, message.source_ref, "Message not read: no model API key is configured",
                      "No absence recorded from it", 0.0)
            continue
        try:
            results[message.source_ref] = extractor.extract(
                task=TASK, input_ref=f"{message.source} {message.source_ref}", input_sha256=message.sha256,
                system=SYSTEM, content=[{"type": "text", "text": message.text}], output_type=Callout)
        except (ExtractionFailed, ExtractionUnavailable) as exc:
            flags.add(message.source, message.source_ref, f"Message could not be read: {exc}",
                      "No absence recorded from it; needs a person", 0.0)
    return results, flags
