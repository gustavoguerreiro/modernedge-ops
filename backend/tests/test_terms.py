"""Resolving terms: amendments by effective date, entity matching, exceptions."""

import datetime as dt

from app.resolve import schema as core
from app.resolve.terms import resolve_terms
from tests.contract_fixtures import (
    COST_PLUS_ROW,
    EXHIBIT_NO_NAMES,
    WAGE_SCHEDULE,
    agreement,
    amendment,
)

ENTITIES = [("ACM", "Acme Services LLC")]
OCT_31 = dt.date(2026, 10, 31)


def resolve(documents, period_end=OCT_31, entities=ENTITIES):
    return resolve_terms({"cba.pdf": WAGE_SCHEDULE, **documents}, entities, period_end)


def test_amendment_in_force_by_period_end_changes_headcount():
    rows, flags = resolve({"msa.pdf": agreement(), "amend.pdf": amendment(old=8, new=9)})

    [tower] = rows[core.building]
    assert (tower["night_posts"], tower["contracted_headcount"]) == (9, 12)
    assert "night posts 8->9" in tower["source_ref"]
    assert rows[core.building_post_change][0]["applied"] is True
    assert not flags


def test_amendment_effective_after_period_end_is_recorded_not_applied():
    rows, _ = resolve({"msa.pdf": agreement(), "amend.pdf": amendment(effective="December 1, 2026")})

    assert rows[core.building][0]["night_posts"] == 8
    assert rows[core.building_post_change][0]["applied"] is False


def test_amendment_whose_old_figure_disagrees_is_applied_and_flagged():
    rows, flags = resolve({"msa.pdf": agreement(), "amend.pdf": amendment(old=7, new=9)})

    assert rows[core.building][0]["night_posts"] == 9
    [flag] = flags
    assert "agreement as amended so far has 8" in flag.issue
    assert flag.confidence == 0.7


def test_contractor_is_matched_to_finance_entity_ignoring_punctuation():
    rows, flags = resolve({"msa.pdf": agreement(contractor="ACME SERVICES, LLC.")})
    assert rows[core.client][0]["entity_code"] == "ACM"
    assert not flags


def test_unknown_contractor_is_flagged():
    rows, flags = resolve({"msa.pdf": agreement(contractor="Someone Else Inc.")})
    assert rows[core.client][0]["entity_code"] is None
    assert "matches no finance legal entity" in flags[0].issue


def test_billable_client_without_exhibit_falls_back_to_template_b():
    rows, flags = resolve({"msa.pdf": agreement(rows=[COST_PLUS_ROW])})
    assert rows[core.client][0]["backup_template"] == "B"
    assert "no Exhibit C" in flags[0].issue


def test_billable_client_with_exhibit_gets_its_template():
    rows, flags = resolve({"msa.pdf": agreement(rows=[COST_PLUS_ROW], exhibit_c=EXHIBIT_NO_NAMES)})
    assert rows[core.client][0]["backup_template"] == "B"
    assert not flags


def test_amendment_for_unknown_building_is_flagged_and_ignored():
    rows, flags = resolve({"msa.pdf": agreement(), "amend.pdf": amendment(building="Tower Z")})
    assert rows[core.building][0]["night_posts"] == 8
    assert "not a building of this client" in flags[0].issue


def test_wage_rates_and_burden_rows():
    rows, _ = resolve({"msa.pdf": agreement()})
    groups = {(r["classification"], r["rate_group"]) for r in rows[core.wage_rate]}
    assert ("Porter", "UNION") in groups and ("Porter", "NON_UNION") in groups
    assert {r["rate_group"] for r in rows[core.labor_burden]} == {"UNION", "NON_UNION"}
