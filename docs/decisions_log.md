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

### D-034 One run, then serve

**Decision:** `docker compose up` starts a `pipeline` service that runs raw
load, core build and outputs once and exits. The API waits for it to finish
successfully (`service_completed_successfully`), and the interface waits for
the API. A failed step exits non-zero, so the API never starts on a
half-built database and the failure is visible in `docker compose ps`.
**Why:** The evaluation runs the system once from a clean start against an
unseen dataset. Running the pipeline as its own service keeps that run
separate from the long-lived API, and the same image serves both, so they
always run the same code.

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

## Buildings, departments and customers

### D-014 Names are matched by rule, not by a table of spellings

**Ambiguity:** Each system spells buildings and clients its own way ("Meridian
One", "MERIDIAN 1", "Meridian One Bldg", "Meridian 1"; "Corlett Asset
Management", "Corlett Asset Mgmt LLC"). A hand-written mapping would work for
this dataset and fail on the next.
**Decision:** The contract name is canonical. Other names are compared word by
word: a word matches itself, its number ("1" and "One") or an abbreviation of
it (same first letter, letters in order: "TWR", "Bldg", "Mgmt"). The first
words must match. The candidate with the most matching words wins. A tie, or
no match, is not mapped and becomes an exception. Each mapping records its
method and confidence: 1.0 exact, 0.9 every word matched, 0.8 some words
("Corlett" for Corlett Building).
**Why:** These rules describe how people abbreviate, not this client's data,
so they carry over to an unseen dataset. Requiring the first word stops
"Fairlane Management Co" from matching "Corlett Asset Management" on
"Management". Refusing ties stops "Bramwell" from being guessed as one of two
buildings.

### D-015 Two active time clock codes for Bramwell Annex are combined

**Conflict:** The time clock lists both `S-106` ("BRAMWELL ANNEX") and `S-116`
("BRAMWELL ANX") as active, and punches use both.
**Decision:** Both codes, and both names, map to Bramwell Annex. Flagged at
0.9.
**Why:** Both names match only Bramwell Annex, and Bramwell Annex employees
punch under both codes. Dropping either would lose real hours. The inactive
dispatch site "Meridian One Bldg (OLD - DO NOT USE)" is mapped the same way and
kept marked inactive, so any old posting still lands on the right building.

### D-016 Department 460 is Bramwell Annex, as a personnel form states

**Conflict:** HR (home location `BLD-06`) and the general ledger both use
department 460, but the finance site list stops at 450 and has no entry for
Bramwell Annex.
**Decision:** A department missing from the site list takes its building from
another document that writes both out. Brian Walker's transfer form reads "To:
BLD-06 (Bramwell Annex), Night, Dept 460", so 460 is Bramwell Annex (0.95,
flagged). Only when no document says, and exactly one department and one
building are left over, are they paired by elimination (0.7, flagged). With
more than one left on either side, nothing is paired and each is flagged.
**Why:** A form is the client's own statement of the mapping. It counts even
though that form was not approved (D-019): the approval governs the transfer,
not the description of the buildings. Elimination, the earlier rule, gives the
same answer, and so do the clock punches: all 487 punches of department 460
employees are at Bramwell Annex codes.

### D-017 Corlett's billing customer is NFS 2207, not NBS C-1004

**Conflict:** The NBS customer master lists "Corlett Asset Management" as
C-1004. Every Corlett invoice and receivable is under NFS customer 2207
("Corlett Asset Mgmt LLC"), which is missing from the NFS customer master. The
agreement is signed by NFS (Northgate Facility Staffing Inc.).
**Decision:** Both records belong to the client. The billing customer is the
one that carries invoices or receivables under the contracting entity: NFS
2207. C-1004 is kept as an alias. Both are flagged (0.9 for the missing master
record, 0.8 for the duplicate).
**Why:** Revenue and AR must follow where the money is actually billed, and
that agrees with the contract. Keeping C-1004 attached to the client means it
could never split Corlett's figures if it were used later.

## Employees

### D-018 Scanned forms are read by Claude, once per file

**Ambiguity:** The four Personnel Action Forms are scans with no text layer.
**Decision:** Each form is sent to Claude (the model set by `ANTHROPIC_MODEL`)
as a PDF, with a schema it must answer in: action ticked, each field, and every
row of the approval table, empty cells as null. The model only transcribes.
Whether a form takes effect and what it changes is decided by code (D-019). The
answer is stored in the `llm` schema, keyed by the task, model, prompt, schema
and the file's hash, so a re-run makes no model call unless one of those
changes. A form that cannot be read is flagged at 0.0 and the roster is used
as it stands; without an API key the run still completes.
**Why:** No rule can read a scan. Keeping the model to transcription keeps the
decisions testable and repeatable. The cache keeps runs cheap (the four forms
cost about US$0.05 once) and makes every rebuild use the same reading.

### D-019 A form takes effect only when every approval is signed

**Source:** The form itself: "A form takes effect only when all three
approvals are signed."
**Decision:** A form is applied only when every row of its approval table has
both a signature and a date, and its effective date is within the period.
Brian Walker's transfer to Bramwell Annex (effective 2026-10-26) is signed by
Human Resources only, so it is not applied and is flagged at 1.0. He stays in
department 450, which his punches at Bramwell House after that date confirm.
**Why:** It is the client's own rule, printed on the form. The remark "Pending
ops review" agrees.

### D-020 An approved transfer the roster does not show is applied

**Conflict:** Mimoza Leka's transfer from Meridian Plaza (430) to Meridian One
(420), effective 2026-10-19, is fully approved. The roster still shows 430.
**Decision:** Her assignment is 430 until 2026-10-18 and 420 from 2026-10-19.
Hours and cost are attributed by these dated assignments. Flagged at 1.0.
**Why:** The approved form is the later and more authoritative record. Her
punches agree: from 2026-10-19 she clocks in at Meridian One (`S-102`).

### D-021 Records are linked to the roster by ID, then by name

**Decision:** The HR roster is the master list. Payroll IDs, clock badges and
dispatch's `hr_employee_no` link when their digits equal the HR ID's digits
(leading zeros and prefixes ignored: `E10044`, `10044`, `0010044`) and the name
agrees, allowing a last initial ("Brian W."). An ID that matches nobody is
retried by name, and a unique match is linked and flagged at 0.8. Dispatch
worker W-3190, Miguel Martinez, carries `E10075`, which does not exist; the only
Miguel Martinez is `E10057`, so it is linked to him. An ID whose name disagrees
is linked and flagged at 0.5. A name that fits several employees is not linked.
**Why:** IDs are the strongest link, but each system typed its own, and a
transposed digit happens. Checking the name catches a wrong ID; the name alone
is used only when it is unambiguous.

### D-022 The labor budget is a plan, not a record

**Conflict:** The FY26 labor budget still lists Jennifer Moore (terminated
2026-10-09), puts Mimoza Leka at Meridian Plaza (transferred, D-020) and David
Greene at Meridian Plaza as permanent (he is a temporary float employee).
**Decision:** Budget lines are linked to employees for comparison only (two
Maria Gonzalez are told apart by building). Where the budget disagrees with
the records, the records are used and the line is flagged at 0.9.
**Why:** Actual staffing, hours and cost must come from HR, the clock and
payroll. The budget shows what was planned, which is useful next to actuals
but never overrides them.

### D-023 Payroll status is checked against HR

**Finding:** Wilfredo Gonzalez (hired 2026-10-26, approved new-hire form) is
ACTIVE in HR but `PENDING_SETUP` in payroll; the form says activation waits on
union registration.
**Decision:** HR status is used, and the difference is flagged at 0.9. The
payroll writer will not post absences for an employee whose payroll record is
not active, and will send them to the review queue instead.
**Why:** An absence posted against a record payroll cannot process would be
rejected later, after the `202` (D-004).

## Attendance and the labor tie-out

### D-024 A punch belongs to the shift it is nearest to, by kind

**Ambiguity:** Punches carry no shift. Night shifts end after midnight, and an
employee covering a night shift after a day shift punches out at 15:02 and in
again at 15:47.
**Decision:** Using the KPI definitions' schedule (Day 07:00 to 15:00, Night
16:00 to 00:00, a night shift dated the day it starts), a clock-in is placed in
the shift whose start is nearest, a clock-out by the nearest end, a break by
the nearest middle. A punch more than 4 hours from every shift is flagged and
ignored. All the punches of one employee in one shift make one worked shift,
paid at 8 hours whatever the punch times say. The newer clock layout's ISO
times are converted to the buildings' time zone, which dispatch records for
each site. A shift missing its clock-in or clock-out still counts as worked
and is flagged (0.8).
**Why:** It follows the schedule the KPIs are defined on, and it handles the
two hard cases (after midnight, back-to-back shifts) without guessing from
the order of punches.

### D-025 Punches after a termination are not paid labor

**Conflict:** Jennifer Moore's termination (form approved, last day
2026-10-09) is in the roster, but her badge punched full night shifts on
2026-10-12 and 2026-10-13 at Halcyon Tower.
**Decision:** The shifts stay in attendance and are flagged at 0.3 for a
person to check, since someone else may be using the badge. They are not
counted as paid labor.
**Why:** She was not employed on those days. The ledger agrees: Halcyon
Tower's straight time for that week ties exactly once those two shifts
($385.60) are left out.

### D-026 How the ledger's labor cost is rebuilt

**Decision:** For each department, week and account, the labor cost is
rebuilt from the records and set next to the ledger (`core.labor_tieout`):
- straight time: 8 hours × the base rate in force that day, for every shift
  worked by someone employed that day;
- overtime premium: 8 × base rate × 0.5 for every coverage shift dispatch
  filled on overtime and the clock confirms;
- a coverage shift is charged to the department of the building where it was
  worked; any other shift to the employee's department that day, from the
  roster as updated by approved forms.
Accounts are recognised by name (straight time, overtime, leave, taxes and
benefits), not by number.
**Result:** Straight time ($233,266.80) and overtime premium ($1,368.40) tie
to the cent across all six departments and five weeks. The one difference is
D-027.
**Why:** "Labor and finance must tie" can only be shown by rebuilding one
from the other. Doing it by department and week means a difference points at
the people and days that cause it.

### D-027 The ledger books Mimoza Leka to her old department

**Conflict:** From 2026-10-19 Mimoza Leka works at Meridian One under an
approved transfer (D-020), but the ledger charges her shifts to department
430 (Meridian Plaza), as the stale roster does: $1,928.00 of straight time,
plus burden, in the weeks ending 2026-10-25 and 2026-11-01.
**Decision:** The labor cost KPI follows its definition and uses the ledger as
booked. The tie-out explains the difference automatically (the ledger equals
the rebuilt cost when charged to the roster's department) and it is flagged
at 0.9 with the amount.
**Why:** The KPI definitions say to follow the definition where the data
disagrees and to record it. Moving cost between departments is finance's
correction to make, so the system reports it instead of silently changing it.

### D-028 Paid leave and burden are tied once call-outs are decided

**Decision:** Paid leave depends on which call-outs are paid sick days under
the union rules, which is Part B. Until then the tie-out lists the paid leave
and burden accounts with the ledger amount and no rebuilt figure, rather than
a figure that would not be exact.
**Why:** A partial rebuild that "nearly ties" would hide real differences.
Part B feeds its decisions back here (brief, item 8).
**Update:** Done in Part B; see D-050 and D-051.

## Building view

### D-029 What the building view counts

**Ambiguity:** The brief asks, for each building and shift, who is assigned,
punched in, out and why, and covering, against contracted headcount, but does
not define each term.
**Decision:**
- *Assigned*: permanent staff whose dated assignment (D-020) is that building
  and shift, and who are employed that day. Floaters and temps have no
  building of their own and appear only when covering.
- *Contracted posts*: the shift's posts under the agreement as amended on that
  day.
- *Present*: assigned or covering people with punches for the shift.
  *Open posts* are contracted posts minus present, never below zero.
- *Out and why*: assigned with no punches. The reason is the dispatch posting
  that replaced them when there is one; call-outs from reception and the chat
  are added with Part B. With no record at all the view says so.
- *Unscheduled*: punches at the building by someone neither assigned nor
  covering, e.g. Jennifer Moore's badge after her termination (D-025). They are
  shown, never hidden, and do not fill a post.
- *Live*: given a moment, someone clocked in and not out is on site, someone
  not in before the shift starts has not arrived, and after the start they are
  absent. Without a moment, the whole shift is shown as worked or absent.
**Why:** Each term follows the KPI definitions and the resolved records, so
the view and the KPI panel count the same people. It also shows what a
roster-only view hides: Meridian One's night shift has 9 posts but only 8
assigned until Mimoza Leka's transfer (whose form says "to fill open night
post") takes effect on 2026-10-19.

## KPIs and AR aging

### D-030 Coverage invoice lines are matched to postings by rule

**Ambiguity:** Coverage lines are written by hand. Some carry the posting
reference ("(ref P-1012-015)"), some only the date, shift and coverer
("Coverage 10/09 Night - overtime Valbona Leka"), and lines for clients that
forbid names carry only the date and shift ("Coverage 10/26 Night").
**Decision:** A line matches its posting by reference first. Otherwise it is
matched among the building's unbilled filled postings with the same date and
shift, keeping only the named coverer's posting when the line names one, and
then the one whose billable amount equals the billed amount. Lines with a
reference are matched first, then named lines, so a vaguer line never takes a
posting a precise line identifies. A line that fits no posting or several is
flagged. A billed amount that differs from the agreement's formula is flagged.
**Result:** All 27 coverage lines match a posting, and every billed amount
equals the formula. Four filled postings have no line: Corlett Building
P-1020-040 ($558.84) and P-1026-050 ($299.82); Meridian One P-1012-014
($227.98) and P-1015-026 ($292.67). The amount rule is what tells the two
Corlett postings of 10/26 apart: the line's $222.03 is David Greene's rate
(temporary, non-union), so Miguel Martinez's shift is the unbilled one.
**Why:** It uses only what the line says, in order of reliability, and never
guesses between two equally good matches.

### D-031 AR aging details

**Decision:** As of the last day of the period, from both entities' open
receivables reports. An invoice is open at its amount plus the payments
applied to it (a partial payment leaves the rest open: NBS-39784 has
$50,820.00 open). A credit memo is open at its own amount and aged from its
document date, so CM-NBS-40817 (10/27, -$1,250.00) is 4 days old and reduces
the 1-30 bucket. Documents dated after the as-of date are left out. A payment
that applies to no listed invoice is flagged and left out.
**Why:** It follows the KPI definition. Ageing a credit memo from its date
follows the definition's own words; it lands in 1-30, not current, because it
is past its document date.

### D-032 Figures with nothing to divide by are blank

**Decision:** A building with no dispatch postings has no fill rate, and one
with no revenue has no gross margin percent; the CSV leaves them blank rather
than writing 0 or 1.
**Why:** Zero would read as "nothing was filled" and one as "everything was",
and neither is what happened.

### D-033 Call-out shifts wait for Part B

**Decision:** `callout_shifts` and `callout_rate` are left blank until the
call-outs from the reception log and the managers' chat are decided (Part B,
which feeds them back). Dispatch's own call-out postings are not used instead.
**Why:** The KPI definition counts call-outs "whichever way it reached the
company: the reception log or the area managers' chat", one per employee per
date, without planned vacation. Dispatch postings are a different count: a
call-out with no posting would be missed, and one cancelled later would be
counted.

## Call-outs (Part B)

### D-035 Claude reads call-outs; code decides everything else

**Decision:** Each message from the reception log and the managers' chat is
sent to Claude once (cached by content), with a schema it must answer in:
what kind of message it is (absence, late arrival, confirmation, other), who,
why (sick, family emergency, personal, clinic, bereavement, jury duty), which
days as said ("tonight", "tomorrow", "on Tuesday"), the shift and building
named, and any contact time the text states. The model never computes dates,
codes, notice or employee IDs. 70 messages cost about US$0.27 once.
**Why:** The messages are free text in English, Spanish and Albanian, which
rules cannot read reliably. The brief requires notice and entitlement rules to
be deterministic code, and keeping the model to interpretation makes every
payroll decision testable and repeatable.

### D-036 When a call-out was received

**Source:** 14.2, "Notice is measured from the time the call-out is received."
**Decision:** A phone call counts from the time reception logged it. A
voicemail counts from the phone system's `VM Received` time, not from when
reception transcribed it the next morning. A chat message counts from its
time, or from the earlier time the manager says the employee texted ("Gloria
texted me this morning around 10:32"): the manager is the company receiving
it. A voicemail with no system time (Besnik Rexhepi, 10/19: "it's about 11 in
the morning") has only the employee's word; if that time, give or take 30
minutes, or the transcription time would give a different code, the absence
is held for review. Here it would be SKP at 11:00 and LTN at 12:45, so it is
held.
**Why:** Pay depends on it. A time the company recorded is evidence; a time
only the employee states is not, when it decides whether the day is paid.

### D-037 "Tomorrow" after midnight means the coming day

**Ambiguity:** Zoran Markovic's voicemail at 00:25 on 10/29 says "I won't be
in tomorrow".
**Decision:** Before 05:00, "today", "tonight" and "tomorrow" all mean the day
that is starting. So Zoran's absence is the night of 10/29, which is also the
date dispatch posted for him. Named weekdays mean the next one after the call
("Jury duty on Monday", said on Friday 10/09, is 10/12).
**Why:** Someone calling in the middle of the night about "tomorrow" means
after they sleep, not the day after that.

### D-038 One absence per employee and date; the first report counts

**Decision:** Reports of the same employee and date, from either source, are
one absence. The earliest report is the one decided and written, because
notice runs from when the company first heard; the others are listed as
duplicates. Reports that disagree on the reason are held. Messages that only
confirm an earlier call-out, say someone is running late, or are about
something else create no absence.
**Result:** Andre Hayes was reported by voicemail (10/08 19:28) and in the
chat (10/09 09:26): one absence, from the voicemail. Carlos Lopez's call back
"to confirm the call-out from earlier", Terrence Coleman's "running about 20
min late" and a direct deposit question are not absences.

### D-039 How Article 14 is applied

**Decision:** The code follows the coding guide's order: eligibility, then
notice, then balance, per employee in date order so sick days used earlier
reduce later ones.
- Sick: not union, temporary, or within 90 days of hire → SKU; under 4 hours'
  notice → LTN; a sick day left → SKP; none left → SKU. (Fatos Kelmendi has 0
  days: SKU. Valbona Kelmendi's 10/09 absence uses her last day, so 10/20 is
  SKU.)
- Clinic: union and the annual clinic day unused, with notice → CLN; late →
  LTN; not eligible or already used → PER, as the guide says.
- Bereavement: immediate family only (14.5) and at most three days, with
  notice → BRV, else LTN. Anything else is held. Teuta Bytyqi's father: BRV
  for 10/22 and 10/23.
- Jury duty → JRY, no notice requirement (14.6). Family emergency → FEM.
  Personal day → PER. Both unpaid, so notice does not matter.
- The 90-day probation applies to sick leave only, where 14.3 sets it; 14.10
  sets clinic-day eligibility (union members).
**Why:** It is the guide's own order. Where it is silent (late notice with no
sick days left), the order decides: notice is checked before balance, so the
code is LTN.

### D-040 What goes to the review queue

**Decision:** An absence is held, with its reason, when the employee cannot be
identified, its date or shift cannot be told, it is not a scheduled weekday,
the employee punched in for that shift, the reports disagree, the reason is
not stated, a bereavement is not for immediate family or exceeds three days,
the received time is uncertain and decisive (D-036), or the employee's payroll
record is not active. Everything else is written.
**Result:** 52 absences, 2 held: Besnik Rexhepi on 10/19 (received time) and
Wilfredo Gonzalez on 10/29 (payroll record `PENDING_SETUP`, D-023). The
voicemail "Maria Gonzalez, I work nights at the building" fits two employees;
only Maria Gonzalez of Halcyon Tower (E10006) has no punches that night, and
dispatch posted her shift, so she is identified at 0.8 confidence and written.

### D-041 What counts as a call-out shift

**Decision:** Every absence decided from the log or the chat counts once at
the building the employee was assigned to that day, including jury duty and
personal days, and including held absences (the shift was lost even while its
code waits). Planned vacation is not in either source, and is not counted.
**Result:** Call-out rates from 0.0181 (Meridian Plaza) to 0.0758 (Bramwell
Annex).

## Payroll writes (Part B)

### D-042 Payroll is reconciled, not appended to

**Decision:** Before writing, the writer reads every submission payroll holds.
For each payroll employee and date it makes payroll hold exactly the decided
absence: nothing live, it POSTs; the same code, it keeps the first copy and
voids any extra; another code, it voids that and POSTs the decided one. It
never touches a held absence, or a date it has no decision for: it flags them.
A POST answered with 503 or a dropped connection is looked up (by employee
and date) before it is sent again, at most three times; payroll is read again
after writing, and a copy that only appears then is voided.
**Why:** Payroll does not deduplicate and often stores a POST it answered with
503 (D-003). Deciding from what payroll holds, not from what we remember
sending, means a second run sends nothing, a crashed run is completed by the
next, and a reset payroll or a lost database cannot cause a duplicate.
**Result:** On the October data, 50 absences written, 2 held. In one run from
a reset payroll, five POSTs were answered with 503: three had been stored and
were found, two had not and were sent again. 52 POSTs, 50 submissions, no
duplicate. A second run sent nothing.

### D-043 Payroll keeps only 40 characters of a note

**Finding:** A note longer than 40 characters is cut, without an error.
**Decision:** The note is kept under 40 characters ("Call-out received
10/02 08:51 (log 2)"), and no part of the system relies on it: an absence is
identified in payroll by employee and date, which is also our rule (D-038).
**Why:** A tag hidden in the note would be cut off, and a cut tag would make
our own submissions look like someone else's.

### D-044 Every absence is written as one full shift

**Decision:** `hours` is 8, the paid length of a shift (D-024), for every
code, paid or unpaid.
**Why:** Each absence is one missed scheduled shift. Whether the hours are paid
is what the code says, not the hours.

### D-045 The final status is read back

**Decision:** After writing, payroll is read every two seconds until no
submission of the run is still `RECEIVED`, for at most `PAYROLL_POLL_SECONDS`
(120). `final_status` in `payroll_submissions.csv` is what payroll reports
then. A `REJECTED` submission is listed in `exceptions.csv` with payroll's
reason and is not sent again; one still `RECEIVED` is listed too, and the next
run reads it.
**Why:** A `202` only means received (D-004). Processing took about 3 seconds
when probed.

### D-046 Dry run, audit log and a single writer

**Decision:** With `PAYROLL_DRY_RUN=true` the writer reads payroll and logs
each POST and void it would make (`DRY_RUN_POST`, `DRY_RUN_VOID`), and sends
nothing; the CSV is written as a preview, its reasons starting "dry run, not
sent". Every request is logged in `payroll.audit_log` before it is sent, and
payroll's answer after, each row committed at once. The `payroll` schema is
never dropped by the rebuilds. A Postgres advisory lock lets only one writer
run at a time.
**Why:** Payroll is the client's system of record: every change to it must be
traceable to a run and a reason, even when the run crashes halfway.

### D-047 The review queue

**Decision:** Every absence held by the rules (D-040) is in the queue with the
message as written, where it came from, and the reason. A reviewer either
writes it with a payroll code or dismisses it, and must say why. The decision
is kept in `payroll.review` and applied at once by the same writer, for that
absence alone; every later run applies it again. Absences the rules decided to
write cannot be changed from the queue. If a reviewer dismisses an absence
already written, it is left in payroll and flagged: voiding is left to a
person.
**Why:** The queue is for what the rules cannot decide. Reusing the writer
keeps the same checks, retries and audit for a reviewer's write as for any
other.

## Coverage backup notes (Part B7)

### D-048 What a backup note says when a value is missing

**Ambiguity:** The templates say what to do when a clock-in or clock-out is
missing for a Template A note: write `Not recorded` and add the shift to the
exceptions. They say nothing about any other missing value (the absent
employee's job class, the covering employee, the amount).
**Decision:** Every billable coverage shift gets a note. Any value that cannot
be found is written `Not recorded`, and the shift is listed in
`exceptions.csv` with what is missing. A missing punch is flagged at 0.9 (the
case the templates foresee); any other gap at 0.3, because the note cannot
back the invoice line until a person fills it in. A posting id that is not a
plain file name gets no note and is flagged.
**Why:** Skipping the note would hide the shift; a blank would look like a
mistake. On the October data, one note has a missing clock-out (P-1013-020,
Meridian Plaza).

### D-049 How a backup note writes times and the position covered

**Decision:** Times are written on the 24-hour clock, as the KPI definitions
write the shifts: the night shift is "16:00 to 00:00", and a clock-out after
midnight is written as its time ("00:05"), since the date of service already
says which night it was. The position covered is the absent employee's job
class from HR, not the coverer's: the post is what was covered. Template B
writes the shift name only, as the template does.
**Why:** The template asks for the job class of the absent employee. Their
name and the reason they were out are never given to the template code, so no
note can name them.

## Part B fed back into Part A (B8)

### D-050 What paid leave is

**Finding:** The ledger's paid leave account holds two kinds of day. Most are
call-outs coded with a paid payroll code (sick paid, clinic day, bereavement,
jury duty). Ten days in one department are a vacation: dispatch opened a
posting for each day an employee was on vacation, and the ledger pays each at
8 hours of the employee's base rate.
**Decision:** Paid leave is rebuilt as 8 hours × base rate for every day paid
but not worked: an absence decided in Part B5 whose code payroll lists as
paid, or a day dispatch posted as a vacation (unless the posting was
cancelled). A call-out and a vacation on the same day count once. The day is
charged to the employee's department that day. Which codes are paid comes
from payroll itself (`/v1/codes`), not from a list in the code.
**Why:** It is the reading that ties to the ledger to the cent, and it uses
only the records: the coded absences and the dispatch postings.

### D-051 Burden, and a held absence the ledger already pays

**Decision:** Burden (payroll taxes and union benefits) is the employee's
burden rate on straight time, overtime premium and paid leave, summed per
department and week and rounded once. An absence held for review is not
rebuilt as paid leave. If the ledger pays it, the difference is explained as
"Ledger pays an absence held for review" and flagged, so the reviewer knows.
**Why:** Rounding once per cell is what ties to the cent. On the October data
the ledger pays Besnik Rexhepi's sick day of 2026-10-19 (SKP, $252.00 plus
$80.64 burden), which the rules held because the time the call-out was
received is not recorded (D-040). Paying it is consistent with SKP, the code
the rules would give with the time the employee stated.

### D-052 "Why" in the building view comes from the call-outs

**Decision:** For an assigned employee with no punches, the building view
gives their absence as decided in Part B5: the reason, the notice, and the
payroll code or why it is held for review, with the message's reference. The
dispatch posting that replaced them is added after it. An absence whose shift
is unknown still explains that day. Someone with a call-out on record who
punched in anyway is shown as worked, with the call-out noted.
**Why:** The view is for operations, so it states the reason; the backup
notes, which go to clients, never do (D-049).

## Chatbot (A4)

### D-053 The chatbot reads through structured queries, not SQL

**Decision:** The model has one way to read data: a query tool that takes a
table from a fixed list (the core tables, payroll's outcomes, the call-out log
and chat as written), columns, filters, and optional group-by with counts,
sums, averages, minimums or maximums. Names are checked against the table
definitions and values are bound as parameters of the column's type. Queries
run in a read-only transaction, with a 5 second timeout and at most 200 rows.
Record queries always return the record's key and its source columns.
**Why:** The brief asks for answers "from the data only". A model writing SQL
could read anything the database user can, and a mistake would be hard to
spot. This tool covers lookups, counts and totals, which is what the
questions need; the KPI figures are already computed in `core.kpi_building`,
and the model is told to read them there rather than recompute them.

### D-054 Answers cite records the server can check

**Decision:** Every row a query returns is numbered (R1, R2, ...) and so is
every query (Q1, ...). The model answers by calling `give_answer` (a strict
schema: the answer, whether the data answered it, the references used). The
server keeps only references its own queries returned; an answer that cites
none is shown with a warning that it is not linked to any record. When the
data cannot answer, `answered` is false and the page says so. A question is
given at most 8 model turns.
**Why:** The references are ours, so a citation cannot be invented. A first
version asked for the answer as a JSON response format on every turn; with it
the model kept repeating queries instead of answering, so the answer became a
tool. The rules and the table catalog are the same for every question, so
they are cached: the lookup tried while building this took two queries, about
1,400 new input tokens and 500 output tokens on top of the cached prompt.

## Model failures

### D-055 A refused model account stops the run before payroll

**Decision:** When the provider refuses the account itself (HTTP 401 or 403, or
a 400 saying the credit balance is too low), the model client raises
`ModelAccountError`. Unlike a failed reading of one document, which becomes an
exception row and the run goes on, nothing catches this one: the core build
stops, so payroll and the outputs do not run, and the run exits non-zero. The
answers already read stay in the cache, so running again after the key or the
balance is fixed only asks for what is missing.
**Why:** The first clean-clone test ran out of credits halfway through. Every
remaining message then became a "could not be read" exception, the run
finished, and payroll was reconciled against only 15 of the 52 absences (an
empty payroll would have received just those 15). The next run would have
completed it, but a run that looks successful while
silently missing most of its input is the wrong default. Other failures (a
rate limit, a server error, an answer that does not fit its schema) concern
one document or pass on their own, and stay per-document exceptions. An empty
balance has no status code of its own, so it is recognised by its message.
