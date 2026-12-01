"""Make payroll hold every decided absence exactly once, with its code.

Payroll is the system of record, and the requirement is strict: every absence
ends up in payroll exactly once with the correct code, or is held for review
with a reason. Payroll itself does not help (D-003, D-004): it does not
deduplicate, a POST answered with 503 is often stored anyway, and a 202 only
means "received".

So the writer does not just "send what is new". It reconciles two lists:

  desired   the absences decided WRITE in core.absence: at most one per
            payroll employee and date (D-038 made them unique)
  actual    the live submissions payroll holds (RECEIVED or POSTED), read
            from payroll itself before anything is sent

and for each employee and date:

  nothing live                    POST it
  live, same code and hours       keep the first one; void any extra copy
  live, another code              void it, then POST the right one
  held, or no decision for it     never touched; a person decides (flagged)

Running it twice changes nothing the second time. A run that crashed halfway
is completed by the next one, and a wrong earlier write is corrected rather
than duplicated. After writing, payroll is read again until batch processing
has run: copies that an "uncertain" POST stored late are voided, and the final
status of every submission is read back (a 202 is not a final answer).

Every request goes to the audit log before it is sent, and its result after,
so even a crash leaves a trail. In dry-run mode the same plan is computed and
logged, and nothing is sent.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from app.clients.http import RetriesExhausted
from app.clients.payroll import PayrollValidationError, PayrollWriteUncertain
from app.resolve.attendance import PAID_HOURS

logger = logging.getLogger(__name__)

WRITTEN, HELD = "written", "held_for_review"   # the CSV's decision values
LIVE = {"RECEIVED", "POSTED"}                    # statuses that count in payroll
MAX_POST_ATTEMPTS = 3      # POSTs per absence when payroll's answer is uncertain
POLL_INTERVAL = 2.0        # seconds between reads while waiting for processing
NOTE_LENGTH = 40           # payroll keeps only the first 40 characters of a note


class Payroll(Protocol):
    """The part of PayrollClient the writer uses (tests pass a fake one)."""
    def codes(self) -> list[dict]: ...
    def list_absences(self, *, employee_id: int | None = None, date: str | None = None,
                      status: str | None = None) -> list[dict]: ...
    def create_absence(self, *, employee_id: int, date: str, code: str, hours: float,
                       note: str | None = None) -> dict: ...
    def void_absence(self, submission_id: str) -> dict: ...


# audit(action, outcome=None, **fields): one row of the audit log.
Audit = Callable[..., None]


@dataclass
class Issue:
    """Something a person should know about; becomes a row of exceptions.csv."""
    issue: str
    action_taken: str
    confidence: float


@dataclass
class Outcome:
    """What happened to one decided absence: a row of payroll_submissions.csv."""
    source: str
    source_ref: str
    employee_id: int | None          # payroll's employee ID
    date: dt.date | None
    code: str | None
    decision: str = HELD             # written or held_for_review
    submission_id: str | None = None
    final_status: str | None = None  # payroll's status after processing
    payroll_reason: str | None = None  # payroll's reason, when it rejects one
    reason: str = ""
    note: str | None = None          # sent to payroll with the absence
    issues: list[Issue] = field(default_factory=list)
    unsure: bool = False             # the POST's outcome is unknown; checked at the end

    @property
    def key(self) -> tuple[int, str] | None:
        """Payroll's identity of an absence: employee and date."""
        if self.employee_id is None or self.date is None:
            return None
        return self.employee_id, self.date.isoformat()

    def hold(self, reason: str, confidence: float = 0.3) -> None:
        self.decision, self.reason = HELD, reason
        self.issues.append(Issue(reason, "Held for review; not in payroll", confidence))

    def written(self, submission: dict) -> None:
        self.decision = WRITTEN
        self.submission_id = submission["submission_id"]
        self.final_status = submission["status"]
        self.unsure = False


def outcome_of(absence: dict) -> Outcome:
    """The starting Outcome of one core.absence row."""
    payroll_id = absence["payroll_id"]
    received = absence["received_at"]
    where = "log " + absence["source_ref"] if absence["source"] == "reception_log" else "chat"
    return Outcome(
        source=absence["source"], source_ref=absence["source_ref"],
        employee_id=int(payroll_id) if payroll_id and str(payroll_id).isdigit() else None,
        date=absence["shift_date"], code=absence["code"],
        # Short enough to survive payroll's 40-character limit whole.
        note=f"Call-out received {received:%m/%d %H:%M} ({where})"[:NOTE_LENGTH],
        reason=_why(absence) + (f"; {absence['review_note']}" if absence.get("review_note") else ""))


def _why(absence: dict) -> str:
    """Why this code, in a few words: the reason and the notice given."""
    reason = (absence["reason"] or "unknown reason").lower().replace("_", " ")
    if absence["notice_hours"] is None:
        return reason
    basis = absence["received_basis"].lower().replace("_", " ")
    return f"{reason}; {absence['notice_hours']:g}h notice ({basis})"


def _best_first(submissions: list[dict]) -> list[dict]:
    """POSTED before RECEIVED, then the oldest: the copy worth keeping first."""
    return sorted(submissions, key=lambda s: (s["status"] != "POSTED", s.get("received_at") or "",
                                              s["submission_id"]))


def _by_key(submissions: list[dict]) -> dict[tuple[int, str], list[dict]]:
    grouped: dict[tuple[int, str], list[dict]] = {}
    for s in submissions:
        grouped.setdefault((s["employee_id"], s["date"]), []).append(s)
    return grouped


class PayrollWriter:
    def __init__(self, payroll: Payroll, audit: Audit, *, dry_run: bool = False, poll_seconds: float = 120,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.payroll = payroll
        self.audit = audit
        self.dry_run = dry_run
        self.poll_seconds = poll_seconds
        self.sleep = sleep
        self.clock = clock

    def sync(self, absences: list[dict]) -> list[Outcome]:
        """Bring payroll in line with the decided absences. One Outcome each."""
        accepted = {c["code"] for c in self.payroll.codes()}   # from payroll, not hard-coded
        in_payroll = _by_key(self.payroll.list_absences())
        done: set[tuple[int, str]] = set()
        outcomes = []

        for absence in absences:
            outcome = outcome_of(absence)
            outcomes.append(outcome)
            live = [s for s in in_payroll.get(outcome.key, []) if s["status"] in LIVE]

            if absence["decision"] != "WRITE":
                outcome.decision, outcome.reason = HELD, absence["hold_reason"] or "held"
                if live:
                    # Never undone automatically: the reviewer decides.
                    outcome.issues.append(Issue(
                        f"Held for review, but payroll already holds "
                        f"{', '.join(s['submission_id'] + ' ' + s['code'] for s in live)}",
                        "Left in payroll for the reviewer", 0.5))
                continue

            problem = self._invalid(outcome, accepted, done)
            if problem:
                outcome.hold(problem)
                continue
            done.add(outcome.key)
            self._write(outcome, in_payroll.get(outcome.key, []))

        if not self.dry_run:
            self._settle([o for o in outcomes if o.decision == WRITTEN or o.unsure])
        return outcomes

    # --- one absence -----------------------------------------------------------

    @staticmethod
    def _invalid(outcome: Outcome, accepted: set[str], done: set) -> str | None:
        """A reason the absence cannot be written, checked before sending it.
        Payroll would accept most of these and only reject them later (D-004)."""
        if outcome.employee_id is None:
            return "no numeric payroll employee ID"
        if outcome.date is None or outcome.code is None:
            return "no date or no code"
        if outcome.code not in accepted:
            return f"payroll does not accept code {outcome.code}"
        if outcome.key in done:
            return "another absence of the same payroll employee and date was already written"
        return None

    def _write(self, outcome: Outcome, existing: list[dict]) -> None:
        live = _best_first([s for s in existing if s["status"] in LIVE])
        same = [s for s in live if s["code"] == outcome.code and float(s["hours"]) == PAID_HOURS]
        for s in live:
            if s not in same:
                # A wrong code from an earlier run: replace it, never add to it.
                self._void(outcome, s, f"payroll holds {s['code']} {s['hours']:g}h, "
                                       f"the decision is {outcome.code} {PAID_HOURS:g}h")
                outcome.issues.append(Issue(
                    f"Payroll held {s['submission_id']} with code {s['code']}; the decision is {outcome.code}",
                    "Voided and replaced", 1.0))
        if same:
            keep = same[0]
            for extra in same[1:]:
                self._void(outcome, extra, f"duplicate of {keep['submission_id']}")
            outcome.written(keep)
            outcome.reason += f"; already in payroll as {keep['submission_id']}"
            return

        rejected = [s for s in existing if s["status"] == "REJECTED" and s["code"] == outcome.code]
        if rejected:
            # Sending the same absence again would be rejected again.
            outcome.hold(f"payroll rejected {rejected[0]['submission_id']} "
                         f"({rejected[0].get('reason') or 'no reason given'}); not sent again")
            return
        self._post(outcome)

    def _post(self, outcome: Outcome) -> None:
        payload = {"employee_id": outcome.employee_id, "date": outcome.date.isoformat(), "code": outcome.code,
                   "hours": PAID_HOURS, "note": outcome.note}
        if self.dry_run:
            self.audit("DRY_RUN_POST", outcome, request=payload)
            outcome.decision, outcome.reason = WRITTEN, "dry run, not sent: " + outcome.reason
            return

        for attempt in range(1, MAX_POST_ATTEMPTS + 1):
            self.audit("POST", outcome, request=payload, detail=f"attempt {attempt}")
            try:
                answer = self.payroll.create_absence(**payload)
            except PayrollValidationError as exc:
                self.audit("POST_REFUSED", outcome, response=exc.body)
                outcome.hold(f"payroll refused it ({exc.error_code}); nothing was stored")
                return
            except RetriesExhausted as exc:
                # Only 429 is retried on a POST, and a 429 is never stored.
                self.audit("POST_RATE_LIMITED", outcome, response=exc.body)
                outcome.hold("payroll kept answering 429; nothing was stored; the next run sends it")
                return
            except PayrollWriteUncertain as exc:
                # It may be stored. Look before sending it again (D-003).
                self.audit("POST_UNCERTAIN", outcome, detail=exc.cause)
                found = self._find(outcome)
                if found:
                    self.audit("FOUND_AFTER_UNCERTAIN", outcome, submission_id=found["submission_id"])
                    outcome.written(found)
                    return
                self.audit("NOT_FOUND_AFTER_UNCERTAIN", outcome, detail="not in payroll; sending again")
                continue
            self.audit("POST_ACCEPTED", outcome, submission_id=answer["submission_id"], response=answer)
            outcome.written(answer)
            return

        # Still uncertain: maybe stored. The final check settles it either way.
        outcome.unsure = True
        outcome.hold(f"payroll's answer was uncertain {MAX_POST_ATTEMPTS} times and it was not found")

    def _find(self, outcome: Outcome) -> dict | None:
        """The live submission of this absence in payroll, if there is one."""
        found = [s for s in self.payroll.list_absences(employee_id=outcome.employee_id,
                                                       date=outcome.date.isoformat())
                 if s["status"] in LIVE and s["code"] == outcome.code]
        return _best_first(found)[0] if found else None

    def _void(self, outcome: Outcome, submission: dict, why: str) -> None:
        if self.dry_run:
            self.audit("DRY_RUN_VOID", outcome, submission_id=submission["submission_id"], detail=why)
            return
        self.audit("VOID", outcome, submission_id=submission["submission_id"], detail=why)
        answer = self.payroll.void_absence(submission["submission_id"])   # safe to repeat
        self.audit("VOIDED", outcome, submission_id=submission["submission_id"], response=answer)
        submission["status"] = "VOIDED"

    # --- after writing -----------------------------------------------------------

    def _settle(self, outcomes: list[Outcome]) -> None:
        """Read payroll until processing has run: keep one copy per absence,
        and record each submission's final status."""
        deadline = self.clock() + self.poll_seconds
        while True:
            in_payroll = _by_key(self.payroll.list_absences())
            for o in outcomes:
                live = _best_first([s for s in in_payroll.get(o.key, [])
                                    if s["status"] in LIVE and s["code"] == o.code])
                if o.unsure and live:
                    # The uncertain POST was stored after all.
                    o.written(live[0])
                    o.reason = "stored by a POST whose answer was uncertain"
                    o.issues.clear()
                keep = next((s for s in live if s["submission_id"] == o.submission_id), None)
                for extra in live:
                    if keep is not None and extra is not keep:
                        self._void(o, extra, f"late copy of {keep['submission_id']}")
                if o.submission_id:
                    current = next((s for s in in_payroll.get(o.key, [])
                                    if s["submission_id"] == o.submission_id), None)
                    if current:
                        o.final_status = current["status"]
                        o.payroll_reason = current.get("reason")

            waiting = [o for o in outcomes if o.final_status == "RECEIVED"]
            if not waiting or self.clock() >= deadline:
                break
            self.sleep(POLL_INTERVAL)

        for o in outcomes:
            if o.final_status == "REJECTED":
                why = o.payroll_reason or "no reason given"
                o.issues.append(Issue(f"Payroll rejected {o.submission_id}: {why}",
                                      "Left rejected; needs a person", 0.3))
            elif o.final_status == "RECEIVED":
                o.issues.append(Issue(f"{o.submission_id} still RECEIVED after {self.poll_seconds:g}s",
                                      "Final status not known yet; the next run reads it", 0.7))
        self.audit("SETTLED", None, detail=", ".join(
            f"{status}: {sum((o.final_status or 'none') == status for o in outcomes)}"
            for status in sorted({o.final_status or "none" for o in outcomes})))
