"""Resolving places: building aliases, departments by finance site or
elimination, and the billing customer of each client."""

from app.resolve import schema as core
from app.resolve.places import Customer, FinanceSite, PlaceSources, Site, resolve_places

BUILDINGS = [
    {"building_name": "Harbor Tower", "client_name": "Harbor Realty"},
    {"building_name": "Lindell Building", "client_name": "Lindell Partners"},
    {"building_name": "Lindell Annex", "client_name": "Lindell Partners"},
]
CLIENTS = [
    {"client_name": "Harbor Realty", "entity_code": "AAA"},
    {"client_name": "Lindell Partners", "entity_code": "BBB"},
]
FINANCE_SITES = [
    FinanceSite("Harbor Twr", "510", "Harbor Tower", "sites:1"),
    FinanceSite("Lindell Bldg", "520", "Lindell Building", "sites:2"),
    FinanceSite("Float Pool", "590", None, "sites:3"),
]


def customer(entity, number, name, *, in_master=True, active=True, sites=()):
    return Customer(entity, number, name, "ACTIVE" if in_master else None, in_master,
                    active, frozenset(sites), f"{entity} {number}")


def resolve(**sources):
    sources.setdefault("finance_sites", FINANCE_SITES)
    # One customer per client by default, so only the case under test flags.
    sources.setdefault("customers", [customer("AAA", "C-1", "Harbor Realty"),
                                     customer("BBB", "L-1", "Lindell Partners")])
    return resolve_places(BUILDINGS, CLIENTS, PlaceSources(**sources))


def from_source(flags, source):
    """Flags about one source. (Lindell Annex has no finance department in
    these fixtures, which is flagged in every run and beside the point here.)"""
    return [flag for flag in flags if flag.source == source]


def alias_map(rows):
    return {(r["source"], r["alias"]): r["building_name"] for r in rows[core.building_alias]}


def test_site_code_and_site_name_both_resolve():
    rows, flags = resolve(timeclock_sites=[Site("S-1", "HARBOR TWR", True, "codes:2")])
    aliases = alias_map(rows)
    assert aliases[("timeclock", "S-1")] == aliases[("timeclock", "HARBOR TWR")] == "Harbor Tower"
    assert not from_source(flags, "timeclock")


def test_finance_site_is_matched_by_its_description():
    rows, _ = resolve()
    aliases = alias_map(rows)
    assert aliases[("finance", "Lindell Bldg")] == "Lindell Building"
    assert ("finance", "Float Pool") not in aliases  # a department, not a building


def test_two_active_codes_for_one_building_are_both_mapped_and_flagged():
    rows, flags = resolve(timeclock_sites=[Site("S-3", "LINDELL ANNEX", True, "codes:4"),
                                           Site("S-9", "LINDELL ANX", True, "codes:5")])
    aliases = alias_map(rows)
    assert aliases[("timeclock", "S-3")] == aliases[("timeclock", "S-9")] == "Lindell Annex"
    [flag] = from_source(flags, "timeclock")
    assert "2 active site codes for Lindell Annex" in flag.issue


def test_unknown_and_ambiguous_sites_are_flagged_not_guessed():
    rows, flags = resolve(dispatch_sites=[Site("D-1", "Warehouse 9", True, "sites:1"),
                                          Site("D-2", "Lindell", True, "sites:2"),
                                          Site("D-3", "Old Office", False, "sites:3")])
    assert not [r for r in rows[core.building_alias] if r["source"] == "dispatch"]
    issues = {flag.record_ref: (flag.issue, flag.confidence) for flag in flags}
    assert issues["sites:1"] == ("'D-1' (Warehouse 9) matches no contracted building", 0.3)
    assert "fits more than one building" in issues["sites:2"][0]
    assert issues["sites:3"][1] == 1.0  # inactive: ignored, flagged for visibility


def test_unlisted_department_mapped_by_elimination():
    rows, flags = resolve(hr_departments=[("LOC-3", "530"), ("LOC-3", "530"), ("FLOAT", "590")],
                          ledger_departments=[("AAA", "510"), ("BBB", "520"), ("BBB", "530")])
    departments = {d["department_code"]: d for d in rows[core.department]}

    assert departments["530"]["building_name"] == "Lindell Annex"
    assert (departments["530"]["match_method"], departments["530"]["confidence"]) == ("ELIMINATION", 0.7)
    assert departments["530"]["hr_location"] == "LOC-3"
    assert departments["590"]["building_name"] is None
    assert departments["520"]["entity_code"] == "BBB"
    [flag] = flags
    assert "missing from the finance site list" in flag.issue


def test_no_elimination_when_more_than_one_department_is_left_over():
    rows, flags = resolve(ledger_departments=[("BBB", "530"), ("BBB", "540")])
    departments = {d["department_code"]: d for d in rows[core.department]}
    assert departments["530"]["building_name"] is None
    assert len([f for f in flags if "missing from the finance site list" in f.issue]) == 2
    assert any("No department found" in f.issue for f in flags)


def test_ledger_entity_differing_from_agreement_is_flagged():
    _, flags = resolve(ledger_departments=[("BBB", "510")])  # Harbor's agreement is with AAA
    assert any("booked under BBB" in f.issue for f in flags)


def test_billing_customer_is_the_billed_record_under_the_contracting_entity():
    rows, flags = resolve(customers=[
        customer("AAA", "C-1", "Harbor Realty"),
        customer("AAA", "C-2", "Lindell Partners", active=False),
        customer("BBB", "77", "Lindell Partners LLC", in_master=False, sites={"Lindell Bldg"}),
        customer("AAA", "C-3", "Someone Else Inc", active=False),
    ])
    by_no = {r["customer_no"]: r for r in rows[core.customer]}

    assert by_no["77"]["client_name"] == "Lindell Partners" and by_no["77"]["billing"]
    assert by_no["C-2"]["client_name"] == "Lindell Partners" and not by_no["C-2"]["billing"]
    assert by_no["C-3"]["client_name"] is None
    issues = {f.record_ref: f.issue for f in flags}
    assert "missing from the BBB customer master" in issues["BBB 77"]
    assert "second customer record" in issues["AAA C-2"]
    assert "BBB 77" not in [f.record_ref for f in flags if "second" in f.issue]


def test_customer_invoicing_another_clients_building_is_flagged():
    _, flags = resolve(customers=[customer("AAA", "C-1", "Harbor Realty", sites={"Lindell Bldg"})])
    assert any("a building of Lindell Partners" in f.issue for f in flags)


def test_department_named_in_a_document_is_mapped_from_it():
    rows, flags = resolve(ledger_departments=[("BBB", "530"), ("BBB", "540")],
                          document_departments=[("530", "Lindell Annex", "PAF_1.pdf")])
    departments = {d["department_code"]: d for d in rows[core.department]}
    assert (departments["530"]["building_name"], departments["530"]["match_method"]) == \
        ("Lindell Annex", "DOCUMENT")
    assert any("as PAF_1.pdf states" in f.action_taken for f in flags)


def test_document_contradicting_the_finance_site_list_is_flagged():
    _, flags = resolve(document_departments=[("510", "Lindell Building", "PAF_1.pdf")])
    assert any("puts department 510 at Lindell Building" in f.issue for f in flags)
