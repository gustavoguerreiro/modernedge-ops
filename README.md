# ModernEdge Operations Platform

Data spine and automated call-out flow for a unionized commercial building
services client. It ingests the client's files and systems into Postgres,
resolves one record per employee, building, department and client, computes
operational and financial KPIs, turns call-outs into payroll absences, and
generates coverage backup notes for cost-plus clients. The interface shows
each building by shift, the KPI panel, the payroll review queue, and a chatbot
that answers questions from the data with links to the records it used.

## Quick start

1. Start the client systems (payroll, dispatch, finance) so they are
   reachable at `PAYROLL_URL`, `DISPATCH_URL` and `FINANCE_URL`.
2. Put the client files in `./data`, or point `DATA_DIR` at them.
3. Run:

```bash
export ANTHROPIC_API_KEY=...   # or put it in a .env file
docker compose up --build
```

`docker compose up` first runs the **pipeline** service once
(`backend/app/pipeline.py`): it loads every source, builds the resolved data,
writes the decided absences to payroll and writes the output files into
`./output`, then exits. The API and the
interface start only after it succeeds. A run from a reset payroll takes
about 90 seconds: about 60 reading the client systems' APIs and about 30
writing to payroll and waiting for it to process the writes. That is with the
model's answers already cached; on a new database the first run also has
Claude read every scanned form and call-out message once.

| Where | What |
|---|---|
| `./output` | `kpis_by_building.csv`, `ar_aging.csv`, `payroll_submissions.csv`, `backup_notes/<posting_id>.txt`, `exceptions.csv`, `decisions_log.md` |
| http://localhost:3000 | The interface |
| http://localhost:8000/docs | The API, with interactive documentation |
| `localhost:5432` | Postgres (database, user and password `modernedge`). Its data is kept in the `pgdata` volume, so the model's cached answers and the payroll audit log survive `docker compose down`; `docker compose down -v` deletes them |

To run one step again while working on it:

```bash
docker compose run --rm pipeline python -m app.raw.load        # sources -> raw
docker compose run --rm pipeline python -m app.resolve.build   # raw -> core
docker compose run --rm pipeline python -m app.payroll.store   # core -> payroll API
docker compose run --rm pipeline python -m app.outputs.write   # core -> ./output
```

Requires Docker Compose v2.24 or later.

## Configuration

No URLs or credentials live in the code. Every setting is declared in
`backend/app/config.py` and its value comes from, lowest to highest priority:

| Source | Committed | Purpose |
|---|---|---|
| `.env.example` | yes | Defaults: local URLs, local database, the mock systems' published test credentials |
| `.env` | no | Local overrides and real secrets such as `ANTHROPIC_API_KEY` |
| Shell environment | n/a | e.g. `PAYROLL_URL=... docker compose up` to point at other client systems |

Blank values are ignored, so they never hide a default. If a required setting
is missing everywhere, the backend stops at startup and names it.

| Variable | Meaning |
|---|---|
| `DATA_DIR` | Folder holding the client files (default `./data`), mounted read-only |
| `PAYROLL_URL`, `DISPATCH_URL`, `FINANCE_URL` | Base URLs of the client systems |
| `ANTHROPIC_API_KEY` | Model provider key, for call-out extraction and the chatbot |
| `PAYROLL_DRY_RUN` | `true` computes and logs what would be sent to payroll, and sends nothing |
| `PAYROLL_POLL_SECONDS` | How long to wait after writing for payroll to process the submissions (default 120) |

The full list, with comments, is in `.env.example`.

## Architecture

Data moves through layers in Postgres. Each layer only reads from the one
before it.

| Layer | Schema | What it holds | Status |
|---|---|---|---|
| Raw | `raw` | Every source as it arrived, with `source_file` and `source_row` on each row | Built |
| Resolved | `core` | One record per employee, building, department and client; attendance, coverage, labor tie-out; exceptions | Built (call-outs added in Part B) |
| Payroll | `payroll` | Audit log of every payroll request, the latest run's outcomes, reviewers' decisions. Never dropped | Built |
| Outputs | files in `./output` | `exceptions.csv`, `kpis_by_building.csv`, `ar_aging.csv`, `payroll_submissions.csv`, `backup_notes/` | Built |

### Raw layer

```bash
docker compose exec backend python -m app.raw.load
```

| Source | Read by | Raw tables |
|---|---|---|
| HR roster, PAF scans | `raw/files.py` | `hr_roster`, `paf_document` |
| Clock exports (both layouts), site codes | `raw/files.py` | `ta_punch`, `ta_site_code` |
| Labor budget, call-out log, managers' chat | `raw/files.py` | `labor_budget_line`, `callout_log`, `chat_message` |
| Agreements, amendment, wage schedule | `raw/files.py` | `contract_page` |
| Dispatch API | `clients/dispatch.py` | `dispatch_site`, `dispatch_worker`, `dispatch_posting`, `dispatch_posting_event` |
| Finance API and its reports | `clients/finance.py`, `raw/reports.py` | `finance_*`, `invoice_line`, `ar_item`, `gl_labor_line` |
| Payroll API | `clients/payroll.py` | `payroll_employee`, `payroll_code` |

Files are found by folder and pattern, and columns by header name, so another
dataset with the same structure loads without code changes. The raw schema is
rebuilt in a single transaction on every run (decision D-007).

### Resolved layer

```bash
docker compose exec backend python -m app.resolve.build
```

Built from `raw` only, and rebuilt in one transaction on every run.

| Step | Code | Core tables |
|---|---|---|
| Period | `resolve/build.py` | `period` |
| Contract terms | `resolve/contracts.py`, `resolve/terms.py` | `client`, `building`, `building_post_change`, `wage_rate`, `labor_burden` |
| Scanned forms | `resolve/paf.py`, `llm/` | `personnel_action` |
| Places | `resolve/names.py`, `resolve/places.py` | `building_alias`, `department`, `customer` |
| Employees | `resolve/employees.py` | `employee`, `employee_alias`, `employee_assignment` |
| Attendance | `resolve/attendance.py` | `attendance` |
| Coverage | `resolve/coverage.py` | `coverage` |
| Labor tie-out | `resolve/labor.py` | `labor_tieout` |
| Exceptions | `resolve/exceptions.py` | `exception` |

`building.contracted_headcount` is day plus night posts under the agreement as
amended at period end (D-011).

The contracts give each building and client its canonical name. Every other
system's code or spelling for it is mapped onto that name:

| Source | Refers to a building as | Example |
|---|---|---|
| Time clock | site code, or site name in the older layout | `S-102`, `MERIDIAN 1` |
| Dispatch | site id | `DS-4681` ("Meridian One Bldg") |
| Finance | site name on invoices; department number in the ledger | `Meridian 1`, `420` |
| HR | department number and home location | `420`, `BLD-02` |
| Labor budget | building name | `Meridian One` |

Names are matched word by word, accepting abbreviations and number words
(D-014), so there is no list of spellings to maintain. To find a record's
building, look up `(source, alias)` in `building_alias`, or the department in
`department`. Revenue and receivables reach a client through `customer`.

Employees work the same way, with the HR roster as the master list. Payroll
IDs, clock badges and dispatch workers link by ID digits, checked against the
name (D-021). Approved personnel forms are applied (D-019, D-020), so
`employee_assignment` says which department and building each person belonged
to on each day; labor is attributed with it.

### Labor tie-out

Clock punches become worked shifts, each paid at 8 hours (D-024). Dispatch
postings are replayed to find who covered each open shift, and on what terms.
From those, the labor cost is rebuilt by department, week and ledger account
and set next to the general ledger in `core.labor_tieout` (D-026):

| Account | Rebuilt as |
|---|---|
| Straight time | 8 × base rate for every shift worked by someone employed that day |
| Overtime premium | 8 × base rate × 0.5 for every overtime coverage shift |
| Paid leave | 8 × base rate for every day paid but not worked: a call-out coded with a paid payroll code (Part B5), or a vacation day from dispatch (D-050) |
| Burden | The employee's burden rate on all three, rounded once per department and week (D-051) |

All four accounts tie to the cent. Every difference is explained: the ledger
still charges a transferred employee to the old department (D-027), and it
already pays as paid leave one absence the rules held for review (D-051).

### Model calls

Claude is used only where a rule cannot do the job: reading the scanned
personnel forms (D-018) and the call-out messages (B5), and answering questions
in the chatbot (A4). Every answer must fit a pydantic schema, and
is stored in the `llm` schema keyed by task, model, prompt, schema and input
hash. The raw and core rebuilds never touch it, so a re-run makes no model call
for anything already read. If the provider refuses the account itself (a bad
key, or no credits left), the run stops at the core build, before anything is
written to payroll, and the answers already read stay cached (D-055).
Without `ANTHROPIC_API_KEY` the run still completes:
the forms are flagged as unread and the roster is used as it stands.

### Building view (A2)

For each building and shift: who is assigned, who punched in and out, who is
out and why, who is covering, against the contracted posts (D-029). Pick a
moment ("Live at") to see who is on site at that time. Each person shows the
record behind them: the punch's file and row, the dispatch posting, the
call-out message, and the personnel form when their assignment comes from one.

"Why" someone is out comes from their call-out as decided in Part B: the
reason, the notice, and the payroll code or why it is held for review (D-052).
On the October data, all 62 absences are explained: 52 by a call-out, 10 by a
vacation posting.

| Piece | Code |
|---|---|
| View logic, pure and tested | `backend/app/views/building.py` |
| API: `/api/period`, `/api/buildings`, `/api/buildings/{name}` | `backend/app/views/routes.py` |
| Page | `frontend/src/pages/BuildingView.tsx` |

The interface is React and TypeScript, built by Vite and served by nginx,
which forwards `/api` to the backend. For development with hot reload:

```bash
cd frontend && npm install && npm run dev   # http://localhost:5173
```

### KPI panel (A3)

The KPIs by building and the AR aging, exactly as the package's KPI
definitions describe them (`backend/app/metrics/`). They are computed in the
core build and stored in `core.kpi_building`, `core.coverage_billing` and
`core.ar_open_item`. On the panel, every figure opens the records behind it
(invoice lines, ledger lines, postings, employees, open items), each with its
source file and row.

| Piece | Code |
|---|---|
| Coverage billing and unbilled coverage | `metrics/billing.py` |
| Coverage backup notes (B7) | `metrics/backup_notes.py` |
| KPIs by building | `metrics/kpis.py` |
| AR aging | `metrics/ar.py` |
| API: `/api/kpis`, `/api/kpis/{building}/sources`, `/api/ar` | `views/kpi_routes.py` |
| Page | `frontend/src/pages/KpiPanel.tsx` |

### Chatbot (A4)

The "Ask the data" page answers questions from the resolved data only, links
the records it relies on, and says so when the data cannot answer (D-053,
D-054).

| Piece | Code |
|---|---|
| Structured, read-only queries over a fixed list of tables | `backend/app/chat/query.py` |
| Claude with two tools: `query_records` and `give_answer` | `backend/app/chat/agent.py` |
| API: `POST /api/chat` | `backend/app/views/chat_routes.py` |
| Page | `frontend/src/pages/Chat.tsx` |

The model never writes SQL. It asks `query_records` for a table, columns,
filters and optional totals; every name is checked against the table
definitions, values are bound parameters, and the query runs in a read-only
transaction with a 5 second limit. Each row comes back with a reference (R1,
...) and its key and source columns, each query with one (Q1, ...). The answer
is given through `give_answer`, whose schema is strict, with the references it
relies on; the server keeps only references its own queries returned, and
marks an answer that cites none as not linked. The page shows each cited
record (table, key, source file and row, the full row on demand) and every
query that was run.

### Call-outs (B5)

Every message in the reception log and the managers' chat becomes a coded
absence, or is recognised as something else (`backend/app/callouts/`):

| Step | Who does it | Code |
|---|---|---|
| Read the message: kind, who, why, which days as said | Claude, schema-bound, cached | `callouts/extract.py` |
| When it was received, which dates and shift, which employee | Rules | `callouts/decide.py` |
| Duplicates: one absence per employee per date | Rules | `callouts/decide.py` |
| Payroll code under Article 14 (eligibility, notice, balance) | Rules | `callouts/decide.py` |
| Write to payroll, or hold for review with the reason | Rules | `callouts/decide.py` (decision), `payroll/` (writing) |

Results land in `core.callout_message` (every message and what it was) and
`core.absence` (every absence, its code, notice, decision and reason). The
call-out shifts of the KPIs are counted from them (D-041).

### Payroll writes and the review queue (B6)

Payroll does not deduplicate, often stores a POST it answered with 503, and
only says "received" at first (D-003, D-004). So the writer
(`backend/app/payroll/writer.py`) reconciles instead of appending: it reads
what payroll holds, and per payroll employee and date makes it hold exactly
the decided absence (D-042):

| Payroll holds | The writer |
|---|---|
| Nothing live | POSTs it |
| The same code | Keeps it; voids any extra copy |
| Another code | Voids it, then POSTs the decided code |
| Anything, for a held absence | Leaves it, and flags it for the reviewer |

A POST answered with 503 or a dropped connection is looked up before it is
sent again. After writing, payroll is read until its batch has run, so each
submission's final status (`POSTED`, `REJECTED`) is the one reported (D-045).
Running it again sends nothing. Every request is logged in `payroll.audit_log`
before it is sent, with payroll's answer after (D-046).

| Piece | Where |
|---|---|
| Writer (reconcile, retries, final status) | `payroll/writer.py` |
| Audit log, outcomes, reviews, the pipeline step | `payroll/store.py` |
| Review queue API: `/api/review` (GET, POST), `/api/payroll/audit` | `views/review_routes.py` |
| Review queue page | `frontend/src/pages/ReviewQueue.tsx` |

The review queue lists every absence held by the rules, with the message as
written and the reason it was held. A reviewer writes it with a code or
dismisses it, and must say why; the decision is kept and applied by every
later run (D-047). Dry run: `PAYROLL_DRY_RUN=true docker compose up`.

### Coverage backup notes (B7)

Every billable coverage shift (a filled posting at a building whose agreement
makes coverage billable, `core.coverage_billing`) gets one note, billed or
not, in the template its client's Exhibit C requires (D-012):

| Template | Client | Says |
|---|---|---|
| A, full detail | Meridian Realty Partners | The replacement's name, the scheduled shift, and the time on site from their first clock-in and last clock-out |
| B, no names | Corlett Asset Management | That a replacement was provided |

The amount is the billable amount of the KPI definitions (`metrics/billing.py`).
The position covered is the absent employee's job class; their name and the
reason they were out are never passed to the template. A value that cannot be
found is written `Not recorded` and the shift is listed in `exceptions.csv`
(D-048). The notes are built with the resolved layer (`core.backup_note`) and
written to `output/backup_notes/<posting_id>.txt`.

### Outputs

```bash
docker compose exec backend python -m app.outputs.write
```

| File | Built from |
|---|---|
| `output/exceptions.csv` | `core.exception`: every record flagged by any step, with the action taken and a confidence (D-013) |
| `output/kpis_by_building.csv` | `core.kpi_building`, one row per building in the agreement's spelling |
| `output/ar_aging.csv` | `core.ar_open_item`, summed by bucket |
| `output/payroll_submissions.csv` | `payroll.submission`: one row per decided absence, written or held, with payroll's final status |
| `output/backup_notes/<posting_id>.txt` | `core.backup_note`: one note per billable coverage shift. The folder is rebuilt whole on every run |

## Tests

Tests run inside the backend image, with the same dependencies as the system:

```bash
docker compose run --rm --no-deps backend pytest
```

They need no network or client systems. A scripted fake server stands in for
each API, so tests can replay the failures seen in the real systems (rate
limits, `503` on writes, expired tokens, failed report jobs) and check exactly
what was sent and how often.

| Area | What is covered |
|---|---|
| `tests/test_http.py` | Retry statuses, `Retry-After`, backoff, attempt cap, transport errors |
| `tests/test_payroll_client.py` | Pagination past the page cap; a write is never repeated after `503` or a lost connection |
| `tests/test_dispatch_client.py` | Token reuse, early renewal, one renewal on `invalid_token`, cursor pagination |
| `tests/test_finance_client.py` | Basic auth, offset pagination, report polling and resubmission |
| `tests/test_raw_files.py` | File discovery, dated headers, clock layout detection, spreadsheet row numbers, chat parsing |
| `tests/test_raw_reports.py` | Amount formats, the three report layouts, control-total mismatches stop the run |
| `tests/test_raw_load.py` | Reporting period inference |
| `tests/test_contracts.py` | Document classification, Schedule B rows, pricing, Exhibit C template, amendments, wage schedule |
| `tests/test_terms.py` | Amendments applied by effective date, entity matching, template fallback, exceptions raised |
| `tests/test_names.py` | Abbreviations, number words, first word must match, ambiguity; people's names in every format |
| `tests/test_places.py` | Site codes and names, duplicate codes, departments from documents or by elimination, billing customer |
| `tests/test_llm_cache.py` | One model call per distinct question; a new document or prompt is asked again |
| `tests/test_model_account.py` | A refused account (no credits, bad key) stops the run before payroll; a problem with one document is still just an exception |
| `tests/test_paf.py` | What is sent for a form, unreadable forms, no API key, department facts from forms |
| `tests/test_employees.py` | Links by ID and name, unsigned and future forms, transfers and terminations, payroll status, budget |
| `tests/test_attendance.py` | Both clock layouts, after-midnight and back-to-back shifts, missing punches, punches after termination |
| `tests/test_coverage.py` | Replaying posting history, absent employee by building, coverage confirmed by the clock |
| `tests/test_labor.py` | Rates in force, overtime premium where worked, terminated employees, paid leave from call-outs and vacations, burden on every wage, explained and unexplained differences |
| `tests/test_building_view.py` | Posts in force, out and why (with the call-out's code or hold), covering, unscheduled badges, live status, weekends |
| `tests/test_billing.py` | Billable amount, line parsing, matching by reference, name and amount, mismatched amounts |
| `tests/test_backup_notes.py` | Both templates line for line, scheduled hours, the absent employee never named, `Not recorded` and its exception, unsafe posting ids |
| `tests/test_kpis.py` | Headcount, scheduled shifts across a transfer, fill rate, overtime, revenue, margin, unbilled, call-outs |
| `tests/test_ar.py` | Buckets, partial payments, credit memos, documents after the as-of date, unplaced payments |
| `tests/test_callouts.py` | Received time, dates after midnight and by weekday, shared names, every Article 14 code, sick balance in date order, duplicates, holds |
| `tests/test_chat.py` | Query building and refusals (unknown table or column, bad values), key and source columns always returned, citations limited to what was queried, unanswerable questions, bad queries returned to the model, step limit, prompt caching |
| `tests/test_payroll_writer.py` | Against a fake payroll: writes once, second run sends nothing, dry run, 503 stored / not stored / stored late, duplicates and wrong codes corrected, refusals, rejections, reviewer decisions |

Test fixtures are synthetic. No client data is committed.

## How margin and unbilled coverage are calculated

**Gross margin** = revenue − labor cost, per building, for the period.

- *Revenue* is every invoice line whose service period is the reporting period
  and whose site is the building: contract, coverage, sundry and credit lines,
  whatever the invoice date and whichever entity issued it. An invoice dated
  in November for October service counts in October.
- *Labor cost* is the building's department in the general ledger, every
  account (straight time, overtime premium, paid leave, taxes and benefits)
  and both entities, as booked. The labor tie-out shows that the ledger
  matches the records except for one transferred employee booked to her old
  department (D-027); the KPI follows its definition and uses the ledger.
- *Gross margin percent* is margin ÷ revenue, as a decimal.

**Unbilled coverage** applies only where the agreement makes coverage
billable (cost-plus buildings). A filled dispatch posting, for a call-out or a
vacation, is unbilled when no coverage line on any invoice matches it (D-030).
Each one's billable amount is

```
8 hours × base rate × (1.5 if filled on overtime, else 1) × (1 + burden) × (1 + markup)
```

with the covering employee's base rate in force that day and their burden (32%
union, 18% non-union), and the building's markup, rounded to the cent before
adding. The panel lists each unbilled posting with its amount.

## Deferred

What is not built, and why it was left out of a one-week assessment:

| Deferred | Why, and what happens today |
|---|---|
| Sign-in and permissions | Everything runs locally for one evaluator. Today anyone who can open the interface can decide items in the review queue, which writes to payroll. Before real use, the review queue and `POST /api/review` need authenticated reviewers, and the decision would record who made it. |
| Voiding a written absence from the review queue | A reviewer who dismisses an absence already in payroll gets it flagged, not voided (D-047). Removing a record from the system of record is left to a person until the queue has sign-in and a second approval. |
| Reviewer decisions shown in the resolved layer | A reviewer's decision reaches payroll and `payroll_submissions.csv`, but `core.absence`, the building view and the labor tie-out still show the absence as held (D-051). They would read `payroll.review` the same way the writer does. |
| Live feeds | The building view can be asked for any moment of the loaded month, but it reads the month as loaded: new clock punches or postings appear on the next run, not as they happen. A scheduled or event-driven load would close that gap. |
| Richer chatbot queries | The chatbot reads one table per query and has at most 8 model turns per question (D-053, D-054). A question that needs many joins can run out of turns; it then says so rather than guessing. Conversations are not stored. |
| Operations | No CI, monitoring or deployment beyond Docker Compose, and secrets live in `.env`. Tests run with one command (see Tests). |

## Use of AI

### In the system

Claude is used where reading free text or scans needs judgement, and nowhere a
figure is computed:

| Task | What the model does | What stays deterministic |
|---|---|---|
| Scanned personnel forms (A1) | Reads each form into a validated schema, once (cached by content) | Whether a form applies: signatures, dates, the employee it names (D-019, D-020) |
| Call-out messages (B5) | Reads who, which days and why, into a validated schema | Dates, notice, sick balance, the Article 14 code, write or hold (D-035 to D-041) |
| Chatbot (A4) | Chooses read-only queries and words the answer | What it can read (D-053); which citations count (D-054) |

Labor tie-out, KPIs, billing, backup notes and payroll writes involve no model
call. Without `ANTHROPIC_API_KEY` the run still completes: forms and messages
the model would read are listed as exceptions, and the chatbot is off.

### In building it

I built this with Claude Code (Anthropic's coding agent) as a pair programmer.
It wrote most of the code, tests and documentation, step by step, from my
direction. I set how we worked:

- one step at a time, each committed only after I had read its full diff;
  every decision in the decisions log reached the repository that way;
- no co-authored or bulk commits; each commit's tests run on that commit alone;
- no secrets or client data in the repository; settings only through the
  `.env` files; nothing in the package's `data/` or `mock_systems/` changed;
- code commented so that I can explain and change any line.

What I verified myself:

- I read every diff before it was committed.
- I checked figures by hand against the original files and compared them with
  the KPIs.
- I tested every screen: building view, KPI panel, review queue and chatbot.
- I kept a study guide covering every part of the system, so I can explain and
  change any of it.

What was checked during the build, against the real sources and systems:

- The four ledger labor accounts tie to the cent with the rebuilt cost; every
  difference left is explained (D-027, D-051).
- Payroll, from a reset: 50 absences written with the decided codes, 2 held,
  no duplicates although five POSTs were answered with 503, and a second run
  sends nothing (D-042).
- The 31 backup notes: none names the absent employee, and no Template B note
  names anyone.
- The chatbot, against the real data: an answerable question with cited rows,
  and one the data cannot answer.

Where the AI got it wrong and was corrected:

- A commit that failed on its own because a table it used was added in the
  next one; the commits were regrouped so each one passes alone.
- The review queue labelled items already written to payroll as "Held".
- The first chatbot version kept repeating queries until its step limit
  instead of answering; the answer became a tool (D-054).

## Decisions

See [docs/decisions_log.md](docs/decisions_log.md).
