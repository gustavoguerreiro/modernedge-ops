"""Resolve contract and wage terms: clients, buildings as amended, rates.

Pure function of the documents' text, the finance legal entities and the
period, so it is tested without a database. Rules applied:

  * A building's name is exactly as written in Schedule B. That name is the
    building's identity in every output (KPI definitions, "Buildings").
  * Contracted headcount is day posts + night posts under the agreement in
    force at the END of the period: an amendment overrides the agreement from
    its effective date (KPI definitions, "Contract terms").
  * A client's backup note template follows its Exhibit C.
  * The signing contractor is matched to a finance legal entity by name, so
    revenue and receivables can be tied to the right entity's reports.
"""

from __future__ import annotations

import datetime as dt
import re

from app.resolve import contracts
from app.resolve import schema as core
from app.resolve.exceptions import Flags

SOURCE = "contracts"


def normalize(name: str) -> str:
    """Compare names ignoring case, punctuation and spacing:
    "Northgate Facility Staffing Inc." == "NORTHGATE FACILITY STAFFING INC"."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def resolve_terms(
    documents: dict[str, str],
    entities: list[tuple[str, str]],
    period_end: dt.date,
) -> tuple[dict, Flags]:
    """documents: file name -> full text. entities: (entity_code, name).

    Returns (rows per core table, flags).
    """
    flags = Flags()
    agreements, amendments, schedules = [], [], []

    for file_name, text in sorted(documents.items()):
        kind = contracts.classify(text)
        try:
            if kind == "AGREEMENT":
                agreements.append(contracts.parse_agreement(file_name, text))
            elif kind == "AMENDMENT":
                amendments.append(contracts.parse_amendment(file_name, text))
            elif kind == "WAGE_SCHEDULE":
                schedules.append(contracts.parse_wage_schedule(file_name, text))
            else:
                flags.add(SOURCE, file_name, "Document type not recognised",
                          "Ignored; it adds no terms", 0.3)
        except contracts.ContractFormatError as exc:
            flags.add(SOURCE, file_name, f"Could not read document: {exc}",
                      "Document skipped; any building it covers is missing from contracted figures", 0.0)

    rows: dict = {core.client: [], core.building: [], core.building_post_change: [],
                  core.wage_rate: [], core.labor_burden: []}
    _clients_and_buildings(agreements, entities, flags, rows)
    _apply_amendments(amendments, agreements, period_end, flags, rows)
    _wages(schedules, flags, rows)
    return rows, flags


def _clients_and_buildings(agreements, entities, flags: Flags, rows: dict) -> None:
    entity_by_name = {normalize(name): code for code, name in entities}
    seen_buildings: dict[str, str] = {}

    for agreement in agreements:
        entity_code = entity_by_name.get(normalize(agreement.contractor))
        if entity_code is None:
            flags.add(SOURCE, agreement.file_name,
                      f"Contractor {agreement.contractor!r} matches no finance legal entity",
                      "Client kept without an entity; its revenue cannot be tied by entity", 0.4)

        billable = [b for b in agreement.buildings if b.coverage_billable]
        template = agreement.backup_template
        if billable and agreement.exhibit_c is None:
            flags.add(SOURCE, agreement.file_name,
                      "Coverage is billable but the agreement has no Exhibit C",
                      "Template B (no names) used for backup notes", 0.5)
            template = "B"
        elif billable and template is None:
            flags.add(SOURCE, agreement.file_name,
                      "Exhibit C does not clearly call for either backup note template",
                      "Template B (no names) used, the safer choice for personnel privacy", 0.5)
            template = "B"
        if not billable:
            template = None  # no billable coverage, so no backup notes

        rows[core.client].append({
            "client_name": agreement.client, "contractor": agreement.contractor,
            "entity_code": entity_code, "effective_date": agreement.effective_date,
            "backup_template": template, "source_file": agreement.file_name,
        })

        for terms in agreement.buildings:
            if terms.name in seen_buildings:
                flags.add(SOURCE, agreement.file_name,
                          f"Building {terms.name!r} also appears in {seen_buildings[terms.name]}",
                          "Second listing ignored", 0.3)
                continue
            seen_buildings[terms.name] = agreement.file_name
            rows[core.building].append({
                "building_name": terms.name, "client_name": agreement.client,
                "day_posts": terms.day_posts, "night_posts": terms.night_posts,
                "contracted_headcount": terms.day_posts + terms.night_posts,
                "pricing_basis": terms.pricing_basis, "monthly_fee": terms.monthly_fee,
                "markup": terms.markup, "coverage_billable": terms.coverage_billable,
                "source_file": agreement.file_name, "source_ref": "Schedule B",
            })


def _apply_amendments(amendments, agreements, period_end: dt.date, flags: Flags, rows: dict) -> None:
    buildings = {b["building_name"]: b for b in rows[core.building]}
    clients = {normalize(a.client): a for a in agreements}
    changes = sorted(((a, c) for a in amendments for c in a.post_changes),
                     key=lambda pair: pair[1].effective_date)

    for amendment in amendments:
        if normalize(amendment.client) not in clients:
            flags.add(SOURCE, amendment.file_name,
                      f"Amendment names client {amendment.client!r}, which has no agreement",
                      "Amendment ignored", 0.3)
        elif not amendment.post_changes:
            flags.add(SOURCE, amendment.file_name,
                      "No change to posts could be read from the amendment",
                      "Agreement terms used unchanged; amendment needs a human read", 0.4)

    for amendment, change in changes:
        if normalize(amendment.client) not in clients:
            continue
        building = buildings.get(change.building)
        if building is None or building["client_name"] != clients[normalize(amendment.client)].client:
            flags.add(SOURCE, amendment.file_name,
                      f"Amendment changes posts at {change.building!r}, not a building of this client",
                      "Change ignored", 0.3)
            continue

        applied = change.effective_date <= period_end
        rows[core.building_post_change].append({
            "building_name": change.building, "shift": change.shift,
            "old_posts": change.old_posts, "new_posts": change.new_posts,
            "effective_date": change.effective_date, "applied": applied,
            "source_file": amendment.file_name,
        })
        if not applied:
            continue  # takes effect after the period: the agreement still rules

        column = "day_posts" if change.shift == "DAY" else "night_posts"
        if building[column] != change.old_posts:
            flags.add(SOURCE, amendment.file_name,
                      f"Amendment says {change.shift.lower()} posts at {change.building} go from "
                      f"{change.old_posts}, but the agreement as amended so far has {building[column]}",
                      f"New figure {change.new_posts} applied as the amendment states", 0.7)
        building[column] = change.new_posts
        building["contracted_headcount"] = building["day_posts"] + building["night_posts"]
        building["source_ref"] += (f"; {amendment.file_name}: {change.shift.lower()} posts "
                                   f"{change.old_posts}->{change.new_posts} from {change.effective_date}")


def _wages(schedules, flags: Flags, rows: dict) -> None:
    if not schedules:
        raise contracts.ContractFormatError(
            "no wage schedule found among the contracts: pay rates and burden are required")
    schedule = schedules[0]
    for extra in schedules[1:]:
        flags.add(SOURCE, extra.file_name, f"Second wage schedule found (using {schedule.file_name})",
                  "Ignored", 0.4)

    for classification, dated in schedule.union_rates.items():
        for effective, rate in dated:
            rows[core.wage_rate].append({
                "classification": classification, "rate_group": "UNION",
                "effective_date": effective, "hourly_rate": rate, "source_file": schedule.file_name})
    for classification, rate in schedule.non_union_rates.items():
        rows[core.wage_rate].append({
            "classification": classification, "rate_group": "NON_UNION",
            "effective_date": dt.date(schedule.non_union_year, 1, 1), "hourly_rate": rate,
            "source_file": schedule.file_name})
    rows[core.labor_burden] += [
        {"rate_group": "UNION", "burden": schedule.union_burden, "source_file": schedule.file_name},
        {"rate_group": "NON_UNION", "burden": schedule.non_union_burden, "source_file": schedule.file_name},
    ]
