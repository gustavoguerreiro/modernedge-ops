"""Payroll writer: every decided absence in payroll exactly once, or held.

A fake payroll plays back what probing found in the real one (D-003, D-004):
a 503 that stored the absence anyway, a 503 that did not, a copy that only
appears later, 422 refusals, 429s, and rejections during batch processing.
"""

import datetime as dt
import itertools

from app.clients.http import RetriesExhausted
from app.clients.payroll import PayrollValidationError, PayrollWriteUncertain
from app.payroll.writer import HELD, WRITTEN, PayrollWriter

CODES = ["SKP", "SKU", "LTN", "CLN", "BRV", "JRY", "FEM", "PER"]


class FakePayroll:
    """Holds submissions like payroll. `failures` scripts the next POSTs:
    503_stored, 503_lost, 503_late, 422, 429 (anything else: normal)."""

    def __init__(self, failures=(), unknown_employees=()):
        self.submissions = []
        self.failures = list(failures)
        self.unknown = set(unknown_employees)
        self.late = []              # stored by a 503, visible only on a later read
        self.posts = 0
        self.ids = (f"SUB-{n:04d}" for n in itertools.count(1))

    def seed(self, employee_id, date, code, status="POSTED", hours=8.0):
        s = {"submission_id": next(self.ids), "employee_id": employee_id, "date": date, "code": code,
             "hours": hours, "status": status, "reason": None, "received_at": f"2026-11-01T00:00:{len(self.submissions):02d}Z"}
        self.submissions.append(s)
        return s

    def live(self):
        return [s for s in self.submissions if s["status"] in ("RECEIVED", "POSTED")]

    # --- the API -------------------------------------------------------------------

    def codes(self):
        return [{"code": c} for c in CODES]

    def list_absences(self, *, employee_id=None, date=None, status=None):
        if employee_id is None and date is None:
            # A full read: late copies have landed and the batch has run.
            self.submissions += self.late
            self.late = []
            for s in self.submissions:
                if s["status"] == "RECEIVED":
                    rejected = s["employee_id"] in self.unknown
                    s["status"] = "REJECTED" if rejected else "POSTED"
                    s["reason"] = "EMPLOYEE_NOT_FOUND" if rejected else None
        return [dict(s) for s in self.submissions
                if employee_id in (None, s["employee_id"]) and date in (None, s["date"])]

    def create_absence(self, *, employee_id, date, code, hours, note=None):
        self.posts += 1
        failure = self.failures.pop(0) if self.failures else None
        payload = {"employee_id": employee_id, "date": date, "code": code}
        if failure == "422":
            raise PayrollValidationError("INVALID_DATE", "payroll", "POST", "/v1/absences", 422, '{"detail": {}}')
        if failure == "429":
            raise RetriesExhausted("payroll", "POST", "/v1/absences", 429, "rate limited")
        s = {"submission_id": next(self.ids), **payload, "hours": hours, "status": "RECEIVED", "reason": None,
             "received_at": f"2026-12-01T00:00:{self.posts:02d}Z"}
        if failure == "503_lost":
            raise PayrollWriteUncertain(payload, "HTTP 503")
        if failure == "503_late":
            self.late.append(s)
            raise PayrollWriteUncertain(payload, "HTTP 503")
        self.submissions.append(s)
        if failure == "503_stored":
            raise PayrollWriteUncertain(payload, "HTTP 503")
        return {"submission_id": s["submission_id"], "status": "RECEIVED"}

    def void_absence(self, submission_id):
        s = next(s for s in self.submissions if s["submission_id"] == submission_id)
        s["status"] = "VOIDED"
        return dict(s)


def absence(ref, payroll_id="10001", day=12, code="SKP", decision="WRITE", hold=None):
    return {"source": "reception_log", "source_ref": str(ref), "payroll_id": payroll_id,
            "shift_date": dt.date(2026, 10, day), "code": code, "reason": "SICK", "notice_hours": 7.0,
            "received_basis": "PHONE", "received_at": dt.datetime(2026, 10, day, 9, 0),
            "decision": decision, "hold_reason": hold}


def sync(payroll, *absences, dry_run=False):
    audit = []
    writer = PayrollWriter(payroll, lambda action, outcome=None, **fields: audit.append(action),
                           dry_run=dry_run, poll_seconds=10, sleep=lambda s: None)
    return writer.sync(list(absences)), audit


# --- the normal path -------------------------------------------------------------

def test_writes_each_absence_once_and_holds_the_rest():
    payroll = FakePayroll()
    outcomes, _ = sync(payroll, absence(1), absence(2, day=13, code="LTN"),
                       absence(3, day=14, decision="HOLD", hold="payroll record is PENDING_SETUP"))
    assert [(s["date"], s["code"]) for s in payroll.live()] == [("2026-10-12", "SKP"), ("2026-10-13", "LTN")]
    assert [(o.decision, o.final_status) for o in outcomes] == [(WRITTEN, "POSTED"), (WRITTEN, "POSTED"),
                                                                 (HELD, None)]
    assert outcomes[2].reason == "payroll record is PENDING_SETUP"
    assert len(outcomes[0].note) <= 40


def test_a_second_run_writes_nothing():
    payroll = FakePayroll()
    sync(payroll, absence(1), absence(2, day=13))
    outcomes, audit = sync(payroll, absence(1), absence(2, day=13))
    assert payroll.posts == 2 and len(payroll.live()) == 2
    assert "POST" not in audit and all("already in payroll" in o.reason for o in outcomes)


def test_dry_run_sends_nothing():
    payroll = FakePayroll()
    outcomes, audit = sync(payroll, absence(1), dry_run=True)
    assert payroll.posts == 0 and audit == ["DRY_RUN_POST"]
    assert outcomes[0].reason.startswith("dry run, not sent")


# --- uncertain answers (D-003) ------------------------------------------------------

def test_an_uncertain_post_that_was_stored_is_not_sent_again():
    payroll = FakePayroll(failures=["503_stored"])
    [o], audit = sync(payroll, absence(1))
    assert payroll.posts == 1 and len(payroll.live()) == 1
    assert "FOUND_AFTER_UNCERTAIN" in audit and o.final_status == "POSTED"


def test_an_uncertain_post_that_was_not_stored_is_sent_again():
    payroll = FakePayroll(failures=["503_lost"])
    [o], _ = sync(payroll, absence(1))
    assert payroll.posts == 2 and len(payroll.live()) == 1 and o.decision == WRITTEN


def test_a_copy_that_appears_late_is_voided():
    payroll = FakePayroll(failures=["503_late"])
    [o], audit = sync(payroll, absence(1))
    assert payroll.posts == 2 and len(payroll.live()) == 1
    assert payroll.live()[0]["submission_id"] == o.submission_id and "VOID" in audit


def test_uncertain_every_time_but_stored_after_all_counts_as_written():
    payroll = FakePayroll(failures=["503_late", "503_lost", "503_lost"])
    [o], _ = sync(payroll, absence(1))
    assert len(payroll.live()) == 1 and o.decision == WRITTEN and o.issues == []


# --- what payroll already holds ---------------------------------------------------------

def test_a_duplicate_and_a_wrong_code_in_payroll_are_corrected():
    payroll = FakePayroll()
    keep = payroll.seed(10001, "2026-10-12", "SKP")
    payroll.seed(10001, "2026-10-12", "SKP")
    wrong = payroll.seed(10001, "2026-10-13", "PER")
    outcomes, _ = sync(payroll, absence(1), absence(2, day=13, code="SKU"))
    assert sorted((s["date"], s["code"]) for s in payroll.live()) == [("2026-10-12", "SKP"), ("2026-10-13", "SKU")]
    assert outcomes[0].submission_id == keep["submission_id"]
    assert wrong["status"] == "VOIDED" and "Voided and replaced" in outcomes[1].issues[0].action_taken


def test_a_held_absence_already_in_payroll_is_left_for_the_reviewer():
    payroll = FakePayroll()
    payroll.seed(10001, "2026-10-12", "SKP")
    [o], _ = sync(payroll, absence(1, decision="HOLD", hold="reported absent, but punched in"))
    assert len(payroll.live()) == 1 and o.decision == HELD
    assert "already holds" in o.issues[0].issue


# --- refusals and rejections --------------------------------------------------------------

def test_refused_rate_limited_or_unknown_codes_are_held_with_the_reason():
    payroll = FakePayroll(failures=["422", "429"])
    refused, limited, unknown = sync(payroll, absence(1), absence(2, day=13), absence(3, day=14, code="XYZ"))[0]
    assert payroll.live() == []
    assert (refused.decision, refused.reason) == (HELD, "payroll refused it (INVALID_DATE); nothing was stored")
    assert limited.decision == HELD and "429" in limited.reason
    assert unknown.reason == "payroll does not accept code XYZ"


def test_a_rejection_during_processing_is_reported_and_not_resent():
    payroll = FakePayroll(unknown_employees={10009})
    [o], _ = sync(payroll, absence(1, payroll_id="10009"))
    assert (o.decision, o.final_status) == (WRITTEN, "REJECTED")
    assert "EMPLOYEE_NOT_FOUND" in o.issues[0].issue
    [again], _ = sync(payroll, absence(1, payroll_id="10009"))
    assert payroll.posts == 1 and again.decision == HELD and "not sent again" in again.reason


# --- the review queue -----------------------------------------------------------------------

def test_a_reviewer_can_write_a_held_absence_but_never_overrides_the_rules():
    from app.payroll.store import apply_reviews

    held = absence(1, decision="HOLD", hold="the received time is not recorded")
    written = absence(2, day=13)
    dismissed = absence(3, day=14, decision="HOLD", hold="punched in")
    reviews = {("reception_log", "1"): {"action": "WRITE", "code": "LTN", "note": "logged at 12:45"},
               ("reception_log", "2"): {"action": "WRITE", "code": "PER", "note": "ignored"},
               ("reception_log", "3"): {"action": "DISMISS", "code": None, "note": "worked the shift"}}
    a, b, c = apply_reviews([held, written, dismissed], reviews)
    assert (a["decision"], a["code"]) == ("WRITE", "LTN")
    assert b == written
    assert c["decision"] == "HOLD" and c["hold_reason"].endswith("dismissed by a reviewer: worked the shift")

    payroll = FakePayroll()
    [o], _ = sync(payroll, a)
    assert (o.decision, o.code) == (WRITTEN, "LTN") and "written by a reviewer" in o.reason
