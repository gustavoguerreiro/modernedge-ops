"""Read the scanned Personnel Action Forms with Claude.

The forms are images with no text layer, so a parser cannot read them; a
model with vision can. The model only transcribes: what boxes are ticked,
what is written in each field, who signed and when. Whether a form takes
effect, and what it changes, is decided afterwards by code (employees.py),
from the transcription.

Each form is sent once. The answer is cached by the file's hash (llm/cache.py),
so re-running the pipeline costs nothing unless a form changes.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from app.llm.client import ExtractionFailed, ExtractionUnavailable
from app.resolve.exceptions import Flags

SOURCE = "personnel_action_forms"
TASK = "paf"


class Location(BaseModel):
    """A location as the form writes it, e.g.
    "BLD-05 (Bramwell House), Night, Dept 450"."""
    location_code: str | None = Field(description="Location code, e.g. BLD-05; null if absent")
    building_name: str | None = Field(description="Building name as written, e.g. Bramwell House")
    shift: str | None = Field(description="Shift as written, e.g. Night")
    department: str | None = Field(description="Department number only, e.g. 450")


class Approval(BaseModel):
    role: str = Field(description="Approval row label, e.g. Human Resources")
    signer: str | None = Field(description="Name in the signature cell; null if the cell is empty")
    date: str | None = Field(description="Date in the date cell as YYYY-MM-DD; null if empty")


class PafForm(BaseModel):
    """Everything printed or written on one form."""
    action: Literal["NEW_HIRE", "TRANSFER", "TERMINATION", "RATE_CHANGE", "LEAVE_OF_ABSENCE", "UNCLEAR"] = Field(
        description="The action whose box is ticked; UNCLEAR if none or several are")
    employee_name: str
    employee_id: str | None
    job_class: str | None
    union_member: bool | None
    effective_date: str | None = Field(description="YYYY-MM-DD")
    location: Location | None = Field(description="The single Location field, if the form has one")
    from_location: Location | None = Field(description="The From field of a transfer")
    to_location: Location | None = Field(description="The To field of a transfer")
    termination_type: str | None
    last_day_worked: str | None = Field(description="YYYY-MM-DD")
    rate: str | None
    remarks: str | None
    approvals: list[Approval] = Field(
        description="Every row of the approval table, in order, including rows with no signature")
    unreadable: list[str] = Field(
        description="Names of fields that are present but could not be read with confidence")


SYSTEM = """You transcribe scanned HR Personnel Action Forms into JSON.

Copy what is on the form. Do not infer, correct or complete anything:
- If a field is blank or missing, use null.
- Write every date as YYYY-MM-DD (forms use MM/DD/YYYY).
- For a location such as "BLD-05 (Bramwell House), Night, Dept 450", split it
  into location_code BLD-05, building_name Bramwell House, shift Night and
  department 450.
- List every row of the approval table, also the rows with an empty signature
  or date. An empty cell is null. Never treat a typed name elsewhere on the
  form as a signature.
- If you are unsure of a value, still give your best reading and add the field
  name to "unreadable"."""


@dataclass(frozen=True)
class PafDocument:
    file_name: str
    sha256: str
    content: bytes


def read_pafs(documents: list[PafDocument], extractor) -> tuple[dict[str, PafForm], Flags]:
    """Transcribe each form. `extractor` is a CachedExtractor, or None when no
    model is configured. Returns (file name -> form, flags)."""
    flags = Flags()
    forms: dict[str, PafForm] = {}
    if documents and extractor is None:
        for doc in documents:
            flags.add(SOURCE, doc.file_name, "Scanned form not read: no model API key is configured",
                      "Form ignored; the roster is used as it stands", 0.0)
        return forms, flags

    for doc in documents:
        content = [
            {"type": "document",
             "source": {"type": "base64", "media_type": "application/pdf",
                        "data": base64.b64encode(doc.content).decode()}},
            {"type": "text", "text": "Transcribe this form."},
        ]
        try:
            form = extractor.extract(task=TASK, input_ref=doc.file_name, input_sha256=doc.sha256,
                                     system=SYSTEM, content=content, output_type=PafForm)
        except (ExtractionFailed, ExtractionUnavailable) as exc:
            flags.add(SOURCE, doc.file_name, f"Scanned form could not be read: {exc}",
                      "Form ignored; the roster is used as it stands", 0.0)
            continue
        forms[doc.file_name] = form
        if form.unreadable:
            flags.add(SOURCE, doc.file_name,
                      f"Fields read with low confidence: {', '.join(form.unreadable)}",
                      "Best reading used; check the scan", 0.6)
    return forms, flags


def department_evidence(forms: dict[str, PafForm]) -> list[tuple[str, str, str]]:
    """(department, building name, file) for every location a form writes out,
    e.g. "BLD-06 (Bramwell Annex), Night, Dept 460" -> ("460", "Bramwell Annex").

    A form states how departments and buildings correspond whether or not the
    action on it was approved, so every form counts here.
    """
    evidence = []
    for file_name, form in sorted(forms.items()):
        for loc in (form.location, form.from_location, form.to_location):
            if loc and loc.department and loc.building_name:
                evidence.append((loc.department, loc.building_name, file_name))
    return evidence
