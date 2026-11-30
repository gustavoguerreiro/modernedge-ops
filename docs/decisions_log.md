# Decisions Log

Every place the sources conflicted or the materials were ambiguous, what was
decided and why. Newest entries at the bottom of each section.

## Setup and configuration

### D-001 Client data is not committed

**Ambiguity:** The system must read `./data`, but the package rules say not to
share the package.
**Decision:** `data/` is git-ignored. The client files are supplied at run time
through `DATA_DIR` and mounted read-only into the backend container.
**Why:** The repository may be shared with reviewers. Client data should not
travel with it, and a read-only mount guarantees the system never alters its
inputs.

### D-002 Mock system credentials ship as committed defaults, not in code

**Ambiguity:** The package README lists the environment variables the evaluator
will set (`DATA_DIR`, the three URLs, the model key). The client systems'
credentials are not on that list, but each `API.md` publishes them, and the
systems are to be treated "as the client's production systems".
**Decision:** No credentials or URLs in code or in `docker-compose.yml`. They
live in the committed `.env.example`, which the application reads as its
lowest-priority layer. A local `.env` and shell variables override it.
**Why:** Leaving the credentials out of the repository would break a fresh run
that sets only the variables the README lists. Hard-coding them would treat
production credentials carelessly. These are test credentials already published
for the assessment, so committing them as clearly labelled defaults keeps
`docker compose up` working while the code itself holds no secrets. At a real
client they would live in a secret store and `.env.example` would hold blanks.

## Client system behaviour

Found by probing the client systems before writing their clients. The API
docs did not mention any of these behaviours.

### D-003 Payroll writes are never blindly retried

**Conflict:** The payroll docs say to retry on `503`. Probing showed that
payroll does not deduplicate (two identical POSTs make two submissions), and
that a POST answered with `503` was usually stored anyway: 6 of 8 in one test.
A POST answered with `429` was never stored (0 of 7).
**Decision:** `create_absence` retries only `429`. On a `503` or a lost
connection it raises `PayrollWriteUncertain`, and the writer must look the
absence up in payroll before trying again.
**Why:** Following the docs literally would create duplicate absences, and
"every absence in payroll exactly once" is the requirement that matters.

### D-004 Payroll accepts absences it should not

**Finding:** Payroll returns `202` for weekend dates and for employee IDs it
does not know. The unknown ID is only `REJECTED` (`EMPLOYEE_NOT_FOUND`) later,
during batch processing. Statuses seen: `RECEIVED`, `POSTED`, `REJECTED`,
`VOIDED`. The docs list only the first two.
**Decision:** Our system validates every absence (employee resolved, a weekday
shift, a valid code) before it is written. `final_status` is read back after
batch processing, not taken from the `202` response.
**Why:** A `202` only means "received". It does not mean the absence is right.

### D-005 Page sizes are capped without notice

**Finding:** Payroll returns 25 employees per page even when asked for 50 or
more. Dispatch returns 20 postings when asked for 50.
**Decision:** Every listing follows the API's own signal for the end of the
data (`total` for payroll and finance, an empty `next_cursor` for dispatch). A
short page is never read as the last page.
**Why:** Assuming the requested page size would silently drop records.

### D-006 Rate limits and failed report jobs

**Finding:** Payroll and dispatch both return `429`; payroll's carries
`Retry-After`. Roughly one finance report job in three ends `FAILED`
(`ORA-01555`), and resubmitting succeeds.
**Decision:** Reads retry `429`/`5xx`, waiting for `Retry-After` when given and
backing off exponentially otherwise. Report jobs are resubmitted up to five
times before the run fails loudly.
**Why:** These are transient faults of the source systems. Data should not go
missing because of one, and a run should never quietly continue with a report
missing.

## Raw layer

### D-007 The raw layer is rebuilt from scratch on every run

**Decision:** Every source is read first. Then, in one transaction, the `raw`
schema is dropped, recreated and loaded. Rows keep the source's own text and
carry `source_file` and `source_row`.
**Why:** A rebuild cannot leave stale rows from an earlier run. Postgres DDL is
transactional, so a failed run leaves the previous raw data untouched. The
provenance columns are what let every figure in the interface be traced to a
file line or an API record. State that must survive a run, such as the payroll
write audit log, will live outside `raw`.

### D-008 The reporting period is inferred, not hard-coded

**Ambiguity:** The KPI definitions fix the period at October 2026, but the
system is also run against an unseen dataset.
**Decision:** `REPORT_PERIOD` (YYYY-MM) is used when set. Otherwise the period
is the month with the most clock punches.
**Why:** The client hands over one month of operations, and the clock is its
densest record. A night shift's last punch past midnight on the 31st does not
move the answer.

### D-009 Finance reports must match their own control totals

**Decision:** The parsers check every printed control figure: the invoice
register's `REPORT TOTAL`, the receivables trailer's record count, and the
ledger's `DEPT ... TOTAL` and `ENTITY TOTAL`. A mismatch stops the run.
**Why:** Revenue, labor cost, margin and AR aging are built on these rows. A
report that was truncated or misread would produce figures that do not tie,
and stopping is better than publishing them. The fixed-width ledger's columns
come from its dashed ruler line, not from hard-coded positions, and its page
breaks (where headers repeat) are skipped.

## Contract terms

### D-010 Contracts are parsed deterministically, not by a model

**Ambiguity:** Contract terms could be extracted with an LLM or with a parser.
**Decision:** A parser reads the agreements, the amendment and the wage
schedule. Documents are classified by their content, not their file name. A
document that does not match the expected structure becomes an exception (or
stops the run, for the wage schedule, without which no pay can be priced). It
is never guessed at.
**Why:** The PDFs come from one template, and the package promises unseen data
"with the same structure". Contract terms drive headcount, pricing and billing,
so they must be exact, and a parser is exact, testable and costs nothing per
run. The model is used where it is indispensable: call-outs written in three
languages and scanned forms.

### D-011 Contracted headcount uses the agreement as amended at period end

**Source:** KPI definitions ("agreement in force on October 31, 2026"; "an
amendment overrides the agreement from its effective date").
**Decision:** Amendments are applied in effective-date order when they take
effect on or before the last day of the period. Corlett Building's night posts
go from 7 to 8 (Amendment No. 2, effective 2026-09-01), so its contracted
headcount is 11. A later-dated amendment is recorded but not applied. If an
amendment's "from" figure disagrees with the agreement, the new figure is still
applied and the mismatch is flagged.
**Why:** It applies the definition as written. Each building's `source_ref`
lists the amendments applied, so the figure can be traced.

### D-012 Backup note template comes from Exhibit C

**Decision:** Template A when Exhibit C requires the replacement's full name
and time on site (Meridian Realty Partners). Template B when it forbids
personnel names (Corlett Asset Management). Billable coverage with no clear
Exhibit C falls back to Template B and is flagged.
**Why:** Template B never names anyone, so it is the safe default when the
client's requirement is unclear. Only the heading line starts the exhibit,
because Schedule B also mentions "subject to Exhibit C".

### D-013 Meaning of an exception's confidence

**Ambiguity:** `exceptions.csv` requires a confidence, but its scale is not
defined.
**Decision:** Confidence is how sure the system is that the action it took is
right, from 0 to 1. 1.0 means a clear rule was applied and is flagged for
visibility. 0.5 to 0.9 means a reasonable call on ambiguous data. Below 0.5
means a guess, or nothing could be done, so a person must look.
