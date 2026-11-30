"""Read the commercial and wage terms out of the signed documents.

Documents handled (classified by their content, not their file name):
  * Master services agreement (MSA): client, contracting entity, effective
    date, and Schedule B: each building with its day and night posts,
    pricing basis and whether coverage labor is billable. For cost-plus
    clients, Exhibit C says what a coverage backup note must contain.
  * Amendment: dated changes to an MSA's posts.
  * CBA wage schedule: union rates by classification and effective date,
    the non-union rate card, and the labor burden percentages.

Why deterministic parsing and not an LLM: these PDFs come from one template
(the package promises unseen data "with the same structure"), contract terms
drive headcount, pricing and billing, and a parser is exact, testable and
free. When a document does not match the expected structure, the parser
raises ContractFormatError or reports an exception instead of guessing.

The text comes from pypdf, which prints each table cell on its own line, e.g.
Schedule B arrives as: building name / day posts / night posts / pricing
text (several lines) / coverage text (several lines).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal


class ContractFormatError(Exception):
    """A signed document does not have the structure the parser expects."""


# --- Result types --------------------------------------------------------------

@dataclass
class BuildingTerms:
    """One building's row in Schedule B, as signed."""
    name: str                      # exactly as written in Schedule B
    day_posts: int
    night_posts: int
    pricing_basis: str             # FIXED_FEE or COST_PLUS
    monthly_fee: Decimal | None    # FIXED_FEE only
    markup: Decimal | None         # COST_PLUS only, as a fraction (0.15)
    coverage_billable: bool
    pricing_text: str              # the cell text, kept for traceability


@dataclass
class Agreement:
    file_name: str
    client: str
    contractor: str                # legal entity that signed (and invoices)
    effective_date: dt.date
    buildings: list[BuildingTerms]
    # Exhibit C, for clients whose coverage labor is billable:
    exhibit_c: str | None = None
    backup_template: str | None = None   # "A" (full detail) or "B" (no names)


@dataclass
class PostChange:
    """One change to a building's posts made by an amendment."""
    building: str
    shift: str                     # DAY or NIGHT
    old_posts: int
    new_posts: int
    effective_date: dt.date


@dataclass
class Amendment:
    file_name: str
    client: str
    contractor: str
    made_on: dt.date
    post_changes: list[PostChange] = field(default_factory=list)


@dataclass
class WageSchedule:
    file_name: str
    # classification -> [(effective date, hourly rate)], union members
    union_rates: dict[str, list[tuple[dt.date, Decimal]]]
    # classification -> hourly rate for non-union and temporary staff
    non_union_rates: dict[str, Decimal]
    non_union_year: int
    union_burden: Decimal          # fraction, e.g. 0.32
    non_union_burden: Decimal      # fraction, e.g. 0.18


# --- Small helpers -------------------------------------------------------------

def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _flat(text: str) -> str:
    """All whitespace collapsed, so sentences wrapped across lines match a regex."""
    return re.sub(r"\s+", " ", text).strip()


def _long_date(text: str) -> dt.date:
    """"October 1, 2024" -> date."""
    return dt.datetime.strptime(text.strip(), "%B %d, %Y").date()


def _money(text: str) -> Decimal:
    return Decimal(text.replace("$", "").replace(",", "").strip())


def _percent(text: str) -> Decimal:
    """"15" -> Decimal("0.15")."""
    return Decimal(text) / Decimal(100)


def classify(text: str) -> str:
    """AMENDMENT, AGREEMENT, WAGE_SCHEDULE or UNKNOWN, from the document text."""
    flat = _flat(text).upper()
    if "AMENDMENT NO." in flat and "TO MASTER SERVICES AGREEMENT" in flat:
        return "AMENDMENT"
    if "MASTER SERVICES AGREEMENT" in flat and "SCHEDULE B" in flat:
        return "AGREEMENT"
    if "WAGE SCHEDULE" in flat and "BURDEN" in flat:
        return "WAGE_SCHEDULE"
    return "UNKNOWN"


# --- Master services agreement -------------------------------------------------

_PARTIES = re.compile(
    r'entered into as of (?P<date>\w+ \d{1,2}, \d{4}).*?by and between (?P<client>.+?) \("Client"\) '
    r'and (?P<contractor>.+?) \("Contractor"\)')
_FIXED_FEE = re.compile(r"fixed monthly fee of \$(?P<fee>[\d,]+(?:\.\d{2})?)", re.IGNORECASE)
_COST_PLUS = re.compile(r"cost plus (?P<pct>\d+(?:\.\d+)?)\s*%", re.IGNORECASE)
_INT = re.compile(r"^\d+$")
_EXHIBIT_C_HEADING = re.compile(r"^\s*EXHIBIT C\b", re.MULTILINE)


def parse_agreement(file_name: str, text: str) -> Agreement:
    flat = _flat(text)
    parties = _PARTIES.search(flat)
    if parties is None:
        raise ContractFormatError(f"{file_name}: parties and effective date not found")

    buildings = _parse_schedule_b(file_name, text)

    # The exhibit is its heading line onward. Matching the heading (upper case,
    # at the start of a line) matters: Schedule B's coverage cells also say
    # "subject to Exhibit C", which is a mention, not the exhibit.
    heading = _EXHIBIT_C_HEADING.search(text)
    exhibit = _flat(text[heading.start():]) if heading else None

    return Agreement(
        file_name=file_name,
        client=parties["client"].strip(),
        contractor=parties["contractor"].strip(),
        effective_date=_long_date(parties["date"]),
        buildings=buildings,
        exhibit_c=exhibit,
        backup_template=backup_template(exhibit) if exhibit else None,
    )


def _parse_schedule_b(file_name: str, text: str) -> list[BuildingTerms]:
    """Schedule B rows. A row starts at a line followed by two integer lines
    (its day and night posts); everything up to the next row is its pricing
    and coverage text."""
    lines = _lines(text)
    try:
        start = next(i for i, line in enumerate(lines) if line.upper().startswith("SCHEDULE B"))
    except StopIteration:
        raise ContractFormatError(f"{file_name}: no Schedule B") from None
    # The table ends at the first line after it that is not table content.
    end = next((i for i in range(start, len(lines))
                if lines[i].startswith("Posts are staffed") or lines[i].startswith("EXHIBIT")),
               len(lines))
    table = lines[start + 1:end]

    row_starts = [i for i in range(len(table) - 2)
                  if not _INT.match(table[i]) and _INT.match(table[i + 1]) and _INT.match(table[i + 2])]
    if not row_starts:
        raise ContractFormatError(f"{file_name}: Schedule B has no building rows")

    buildings = []
    for n, i in enumerate(row_starts):
        stop = row_starts[n + 1] if n + 1 < len(row_starts) else len(table)
        cells = " ".join(table[i + 3:stop])
        buildings.append(_building_row(file_name, table[i], int(table[i + 1]), int(table[i + 2]), cells))
    return buildings


def _building_row(file_name: str, name: str, day: int, night: int, cells: str) -> BuildingTerms:
    fee, cost_plus = _FIXED_FEE.search(cells), _COST_PLUS.search(cells)
    if fee and not cost_plus:
        basis, monthly_fee, markup = "FIXED_FEE", _money(fee["fee"]), None
    elif cost_plus and not fee:
        basis, monthly_fee, markup = "COST_PLUS", None, _percent(cost_plus["pct"])
    else:
        raise ContractFormatError(f"{file_name}: pricing basis of {name!r} not recognised: {cells!r}")

    lowered = cells.lower()
    if "not separately billable" in lowered:
        billable = False
    elif "billable" in lowered:
        billable = True
    else:
        raise ContractFormatError(f"{file_name}: coverage billing of {name!r} not stated: {cells!r}")

    return BuildingTerms(name=name, day_posts=day, night_posts=night, pricing_basis=basis,
                         monthly_fee=monthly_fee, markup=markup, coverage_billable=billable,
                         pricing_text=cells)


def backup_template(exhibit_c: str) -> str | None:
    """Which backup note template Exhibit C calls for.

    Template A (docs/backup_note_templates.md) is for clients requiring the
    replacement's name and actual time on site; Template B for clients
    requiring confirmation of coverage without personnel names. Returns None
    when the exhibit says neither clearly; the caller reports that.
    """
    text = exhibit_c.lower()
    wants_names = "full name of the replacement" in text and "time on site" in text
    forbids_names = bool(re.search(r"(does not require|shall not include)[^.]{0,80}names", text))
    if wants_names and not forbids_names:
        return "A"
    if forbids_names and not wants_names:
        return "B"
    return None


# --- Amendment -----------------------------------------------------------------

_AMENDMENT_PARTIES = re.compile(r"Between (?P<client>.+?) and (?P<contractor>.+?) This Amendment")
_POST_CHANGE = re.compile(
    r"Effective (?P<date>\w+ \d{1,2}, \d{4}), the number of (?P<shift>day|night) posts at "
    r"(?P<building>.+?) stated in Schedule B is (?:increased|decreased|changed) from "
    r"(?P<old>\d+) to (?P<new>\d+)", re.IGNORECASE)
_MADE_ON = re.compile(r"is made as of (?P<date>\w+ \d{1,2}, \d{4})")


def parse_amendment(file_name: str, text: str) -> Amendment:
    flat = _flat(text)
    parties = _AMENDMENT_PARTIES.search(flat)
    made_on = _MADE_ON.search(flat)
    if parties is None or made_on is None:
        raise ContractFormatError(f"{file_name}: amendment parties or date not found")

    changes = [
        PostChange(building=m["building"].strip(), shift=m["shift"].upper(),
                   old_posts=int(m["old"]), new_posts=int(m["new"]),
                   effective_date=_long_date(m["date"]))
        for m in _POST_CHANGE.finditer(flat)
    ]
    return Amendment(file_name=file_name, client=parties["client"].strip(),
                     contractor=parties["contractor"].strip(),
                     made_on=_long_date(made_on["date"]), post_changes=changes)


# --- Wage schedule -------------------------------------------------------------

_EFFECTIVE = re.compile(r"^Effective (\d{2}/\d{2}/\d{4})$")
_MONEY_LINE = re.compile(r"^\$[\d,]+\.\d{2}$")
_RATE_YEAR = re.compile(r"^Hourly rate, (\d{4})$")
_BURDEN = re.compile(
    r"(?P<union>\d+(?:\.\d+)?)% for bargaining unit employees and "
    r"(?P<non_union>\d+(?:\.\d+)?)% for non-union and temporary employees", re.IGNORECASE)


def parse_wage_schedule(file_name: str, text: str) -> WageSchedule:
    lines = _lines(text)

    # Appendix A: one "Effective MM/DD/YYYY" header per column, then each
    # classification followed by one rate per column.
    dates = [dt.datetime.strptime(m.group(1), "%m/%d/%Y").date()
             for line in lines if (m := _EFFECTIVE.match(line))]
    if not dates:
        raise ContractFormatError(f"{file_name}: no 'Effective' columns in the wage schedule")
    union_rates = _rate_table(lines, after=lambda l: _EFFECTIVE.match(l), columns=len(dates))
    union = {name: list(zip(dates, rates)) for name, rates in union_rates.items()}

    # Rate card: "Hourly rate, 2026" then classification / rate pairs.
    year_line = next((i for i, l in enumerate(lines) if _RATE_YEAR.match(l)), None)
    if year_line is None:
        raise ContractFormatError(f"{file_name}: no non-union rate card")
    card = _rate_table(lines[year_line:], after=lambda l: _RATE_YEAR.match(l), columns=1)

    burden = _BURDEN.search(_flat(text))
    if burden is None:
        raise ContractFormatError(f"{file_name}: labor burden percentages not found")
    if not union or not card:
        raise ContractFormatError(f"{file_name}: rate tables are empty")

    return WageSchedule(
        file_name=file_name,
        union_rates=union,
        non_union_rates={name: rates[0] for name, rates in card.items()},
        non_union_year=int(_RATE_YEAR.match(lines[year_line]).group(1)),
        union_burden=_percent(burden["union"]),
        non_union_burden=_percent(burden["non_union"]),
    )


def _rate_table(lines: list[str], after, columns: int) -> dict[str, list[Decimal]]:
    """Rows of `name` followed by `columns` money lines, starting after the
    last header line matched by `after`, until the first line that breaks
    the pattern."""
    header_end = max(i for i, l in enumerate(lines) if after(l)) + 1
    rows: dict[str, list[Decimal]] = {}
    i = header_end
    while i + columns < len(lines) + 1:
        block = lines[i + 1:i + 1 + columns]
        if len(block) == columns and all(_MONEY_LINE.match(v) for v in block) \
                and not _MONEY_LINE.match(lines[i]):
            rows[lines[i]] = [_money(v) for v in block]
            i += 1 + columns
        else:
            break
    return rows
