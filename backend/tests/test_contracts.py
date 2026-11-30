"""Contract parsing: agreements, amendments and the wage schedule."""

import datetime as dt
from decimal import Decimal

import pytest

from app.resolve import contracts
from tests.contract_fixtures import (
    COST_PLUS_ROW,
    EXHIBIT_FULL_DETAIL,
    EXHIBIT_NO_NAMES,
    WAGE_SCHEDULE,
    agreement,
    amendment,
)


def test_documents_are_classified_by_content():
    assert contracts.classify(agreement()) == "AGREEMENT"
    assert contracts.classify(amendment()) == "AMENDMENT"
    assert contracts.classify(WAGE_SCHEDULE) == "WAGE_SCHEDULE"
    assert contracts.classify("Some memo") == "UNKNOWN"


def test_agreement_parties_and_fixed_fee_building():
    parsed = contracts.parse_agreement("msa.pdf", agreement())

    assert (parsed.client, parsed.contractor) == ("Acme Realty", "Acme Services LLC")
    assert parsed.effective_date == dt.date(2024, 3, 1)
    [tower] = parsed.buildings
    assert (tower.name, tower.day_posts, tower.night_posts) == ("Tower A", 3, 8)
    assert (tower.pricing_basis, tower.monthly_fee, tower.markup) == ("FIXED_FEE", Decimal("72400.00"), None)
    assert tower.coverage_billable is False
    assert parsed.backup_template is None


def test_agreement_with_two_cost_plus_buildings_and_full_detail_exhibit():
    text = agreement(rows=[COST_PLUS_ROW, ("Plaza C", 1, 4) + COST_PLUS_ROW[3:]],
                     exhibit_c=EXHIBIT_FULL_DETAIL)

    parsed = contracts.parse_agreement("msa.pdf", text)

    assert [b.name for b in parsed.buildings] == ["Plaza B", "Plaza C"]
    assert parsed.buildings[1].night_posts == 4
    assert parsed.buildings[0].markup == Decimal("0.15")
    assert all(b.coverage_billable for b in parsed.buildings)
    assert parsed.backup_template == "A"


def test_exhibit_forbidding_names_selects_template_b():
    assert contracts.backup_template(EXHIBIT_NO_NAMES) == "B"
    assert contracts.backup_template("Coverage needs a note.") is None


def test_unrecognised_pricing_stops_with_a_clear_error():
    text = agreement(rows=[("Tower A", 3, 8, "Time and materials", "Billable")])
    with pytest.raises(contracts.ContractFormatError, match="pricing basis"):
        contracts.parse_agreement("msa.pdf", text)


def test_amendment_post_change():
    parsed = contracts.parse_amendment("amend.pdf", amendment())

    assert parsed.client == "Acme Realty"
    [change] = parsed.post_changes
    assert (change.building, change.shift, change.old_posts, change.new_posts) == ("Tower A", "NIGHT", 8, 9)
    assert change.effective_date == dt.date(2026, 9, 1)


def test_wage_schedule_rates_and_burden():
    parsed = contracts.parse_wage_schedule("cba.pdf", WAGE_SCHEDULE)

    assert parsed.union_rates["Porter"] == [(dt.date(2025, 1, 1), Decimal("24.46")),
                                            (dt.date(2026, 1, 1), Decimal("25.35"))]
    assert parsed.non_union_rates == {"Cleaner": Decimal("21.00"), "Porter": Decimal("22.00")}
    assert parsed.non_union_year == 2026
    assert (parsed.union_burden, parsed.non_union_burden) == (Decimal("0.32"), Decimal("0.18"))
