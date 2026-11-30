"""Resolve buildings, departments and customers across every source.

The contracts name each building and client once (step 1). Every other source
has its own codes and spellings for them. This step maps each of those onto a
contracted building or client, so a punch at "S-116", a posting at "DS-8090"
and ledger department 460 all count towards Bramwell Annex.

Pure function of plain records, so it is tested without a database. Rules:

  * Names are matched with `names.match_name`. A name that fits no building, or
    fits two equally well, is left unmapped and flagged. Nothing is guessed.
  * Two active codes for one building in the same system are both mapped (the
    data recorded under either belongs to that building) and flagged.
  * A department's building comes from the finance site list. A department
    found in HR or the ledger but missing from that list is mapped from
    another document that states its building (a personnel form's "BLD-06
    (Bramwell Annex), Dept 460"); failing that, by elimination, only when
    exactly one department and one building are left over. Both are flagged.
  * A customer is matched to a client by name. The billing customer is the one
    that actually carries invoices or receivables, preferably under the
    contractor's legal entity. Other records for the same client are kept as
    aliases and flagged, so revenue and receivables are never split.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass, field

from app.resolve import schema as core
from app.resolve.exceptions import Flags
from app.resolve.names import is_ambiguous, match_name


@dataclass(frozen=True)
class Site:
    """A site record in a system that has its own site codes."""
    code: str
    name: str
    active: bool
    ref: str  # file and row, or API path


@dataclass(frozen=True)
class FinanceSite:
    site_name: str
    department: str
    description: str | None
    ref: str


@dataclass(frozen=True)
class Customer:
    entity_code: str
    customer_no: str
    customer_name: str
    status: str | None          # from the customer master; None if not in it
    in_master: bool             # listed by the finance customers API
    has_activity: bool          # carries invoices or receivables this period
    invoiced_sites: frozenset[str]
    ref: str


@dataclass
class PlaceSources:
    """Everything this step reads, already taken out of `raw`."""
    timeclock_sites: list[Site] = field(default_factory=list)
    dispatch_sites: list[Site] = field(default_factory=list)
    finance_sites: list[FinanceSite] = field(default_factory=list)
    invoice_sites: list[str] = field(default_factory=list)            # site names on invoices
    budget_buildings: list[tuple[str, str]] = field(default_factory=list)  # (name, ref)
    hr_departments: list[tuple[str, str]] = field(default_factory=list)    # (home_location, department) per employee
    ledger_departments: list[tuple[str, str]] = field(default_factory=list)  # (entity_code, department)
    # (department, building name, document) as written in other documents,
    # e.g. a personnel form's "Dept 460 (Bramwell Annex)"
    document_departments: list[tuple[str, str, str]] = field(default_factory=list)
    customers: list[Customer] = field(default_factory=list)


def resolve_places(buildings: list[dict], clients: list[dict], sources: PlaceSources) -> tuple[dict, Flags]:
    """buildings, clients: rows of core.building and core.client from step 1.

    Returns (rows per core table, flags).
    """
    flags = Flags()
    names = [b["building_name"] for b in buildings]
    aliases = _Aliases(names, flags)

    for site in sources.timeclock_sites:
        aliases.add_site("timeclock", site)
    for site in sources.dispatch_sites:
        aliases.add_site("dispatch", site)
    aliases.flag_shared_codes()

    finance_building = {}  # finance site name -> building, for departments and invoices
    for site in sources.finance_sites:
        # The description is the full name ("Corlett Building"); the site name
        # is finance's short form ("Corlett Bldg"). Try the full name first.
        building = (aliases.add("finance", site.site_name, site.description, True, site.ref, quiet=True)
                    if site.description else None)
        if building is None:
            # No description: a non-building department such as a float pool,
            # unless its short name is a building.
            building = aliases.add("finance", site.site_name, site.site_name, True, site.ref,
                                   quiet=not site.description)
        finance_building[site.site_name] = building
    for name in sources.invoice_sites:
        finance_building.setdefault(name, aliases.add("finance", name, name, True, "invoice register"))
    for name, ref in sources.budget_buildings:
        aliases.add("labor_budget", name, name, True, ref)

    departments = _departments(sources, finance_building, buildings, clients, flags)
    customers = _customers(sources.customers, clients, buildings, finance_building, flags)
    return {core.building_alias: aliases.rows, core.department: departments,
            core.customer: customers}, flags


class _Aliases:
    """Collects core.building_alias rows, one per (source, alias)."""

    def __init__(self, building_names: list[str], flags: Flags):
        self.names = building_names
        self.flags = flags
        self.rows: list[dict] = []
        self._seen: dict[tuple[str, str], str | None] = {}
        self._codes: dict[tuple[str, str], list[str]] = collections.defaultdict(list)

    def add(self, source: str, alias: str, name: str, active: bool, ref: str,
            quiet: bool = False) -> str | None:
        """Map `alias` (as written in `source`) to the building `name` stands for.

        Returns the building, or None. `quiet` skips flagging a miss, for a
        lookup that has another way to succeed.
        """
        if (source, alias) in self._seen:
            return self._seen[(source, alias)]

        match = match_name(name, self.names)
        if match is None:
            if quiet:
                return None
            if is_ambiguous(name, self.names):
                self.flags.add(source, ref, f"{alias!r} ({name}) fits more than one building",
                               "Left unmapped; records using it have no building", 0.2)
            elif active:
                self.flags.add(source, ref, f"{alias!r} ({name}) matches no contracted building",
                               "Left unmapped; records using it have no building", 0.3)
            else:
                self.flags.add(source, ref, f"Inactive {alias!r} ({name}) matches no contracted building",
                               "Ignored", 1.0)
            self._seen[(source, alias)] = None
            return None

        self._seen[(source, alias)] = match.name
        self.rows.append({"source": source, "alias": alias, "building_name": match.name,
                          "match_method": match.method, "confidence": match.confidence,
                          "active": active, "source_ref": ref})
        return match.name

    def add_site(self, source: str, site: Site) -> None:
        """A coded site: both its code and its name are used by records."""
        building = self.add(source, site.code, site.name, site.active, site.ref)
        if building is not None:
            self.add(source, site.name, site.name, site.active, site.ref)
            if site.active:
                self._codes[(source, building)].append(site.code)

    def flag_shared_codes(self) -> None:
        for (source, building), codes in self._codes.items():
            if len(codes) > 1:
                self.flags.add(source, ", ".join(codes),
                               f"{len(codes)} active site codes for {building}",
                               "All mapped to that building; their records are combined", 0.9)


def _departments(sources: PlaceSources, finance_building: dict, buildings: list[dict],
                 clients: list[dict], flags: Flags) -> list[dict]:
    rows: dict[str, dict] = {}

    for site in sources.finance_sites:
        building = finance_building.get(site.site_name)
        rows[site.department] = {
            "department_code": site.department,
            "department_name": site.description or site.site_name,
            "building_name": building, "entity_code": None, "hr_location": None,
            "match_method": "FINANCE_SITE" if building else None,
            "confidence": 1.0 if building else None, "source_ref": site.ref,
        }

    def ensure(code: str, ref: str) -> dict:
        return rows.setdefault(code, {
            "department_code": code, "department_name": None, "building_name": None,
            "entity_code": None, "hr_location": None, "match_method": None,
            "confidence": None, "source_ref": ref,
            "unlisted": True,  # not in the finance site list; removed before writing
        })

    # The ledger tells which legal entity books each department's labor.
    entities = collections.defaultdict(set)
    for entity_code, department in sources.ledger_departments:
        entities[department].add(entity_code)
        ensure(department, "general ledger")
    for department, codes in entities.items():
        rows[department]["entity_code"] = sorted(codes)[0]
        if len(codes) > 1:
            flags.add("finance", f"department {department}",
                      f"Labor booked under more than one entity: {sorted(codes)}",
                      f"{sorted(codes)[0]} recorded", 0.5)

    # HR gives each employee a home location (BLD-04) and a department (440).
    pairs = collections.Counter(sources.hr_departments)
    locations = collections.defaultdict(collections.Counter)
    for (location, department), count in pairs.items():
        if department:
            locations[department][location] += count
            ensure(department, "hr_roster")
    for department, counter in locations.items():
        [(location, _)] = counter.most_common(1)
        rows[department]["hr_location"] = location
        if len(counter) > 1:
            flags.add("hr_roster", f"department {department}",
                      f"Employees of one department have different home locations: {dict(counter)}",
                      f"{location} (the most common) recorded", 0.6)

    # What other documents say about departments: confirms a mapping, or maps
    # a department the finance site list lacks.
    names = [b["building_name"] for b in buildings]
    for department, written, ref in sources.document_departments:
        match = match_name(written, names)
        row = rows.get(department)
        if match is None or row is None:
            continue
        if row.get("unlisted") and row["building_name"] is None:
            row.update(building_name=match.name, department_name=match.name,
                       match_method="DOCUMENT", confidence=0.95, source_ref=ref)
            flags.add("finance", f"department {department}",
                      f"Department {department} is used in HR or the ledger but is missing from "
                      f"the finance site list",
                      f"Mapped to {match.name}, as {ref} states", 0.95)
        elif row["building_name"] and row["building_name"] != match.name:
            flags.add("finance", f"department {department}",
                      f"{ref} puts department {department} at {match.name}, "
                      f"but the finance site list says {row['building_name']}",
                      "Finance site list used", 0.5)

    # Departments still without a building: map by elimination.
    unlisted = [r for r in rows.values() if r.get("unlisted") and r["building_name"] is None]
    mapped = {r["building_name"] for r in rows.values() if r["building_name"]}
    left_over = [b["building_name"] for b in buildings if b["building_name"] not in mapped]
    if len(unlisted) == 1 and len(left_over) == 1:
        [row], [building] = unlisted, left_over
        row.update(building_name=building, department_name=building,
                   match_method="ELIMINATION", confidence=0.7)
        flags.add("finance", f"department {row['department_code']}",
                  f"Department {row['department_code']} is used in HR or the ledger but is missing "
                  f"from the finance site list",
                  f"Mapped to {building}, the only building with no department", 0.7)
    else:
        for row in unlisted:
            flags.add("finance", f"department {row['department_code']}",
                      "Department is used in HR or the ledger but is missing from the finance site list",
                      "Left without a building; its labor is not attributed to one", 0.3)
        for building in left_over:
            flags.add("contracts", building, "No department found for this building",
                      "Its labor cost cannot be read from the ledger", 0.3)

    # The entity booking a building's labor should be the one under contract.
    client_entity = {c["client_name"]: c["entity_code"] for c in clients}
    building_client = {b["building_name"]: b["client_name"] for b in buildings}
    for row in rows.values():
        row.pop("unlisted", None)
        building = row["building_name"]
        expected = client_entity.get(building_client.get(building))
        if building and row["entity_code"] and expected and row["entity_code"] != expected:
            flags.add("finance", f"department {row['department_code']}",
                      f"{building}'s labor is booked under {row['entity_code']}, but its agreement "
                      f"is with {expected}", "Ledger figures used as booked", 0.5)
    return sorted(rows.values(), key=lambda r: r["department_code"])


def _customers(customers: list[Customer], clients: list[dict], buildings: list[dict],
               finance_building: dict, flags: Flags) -> list[dict]:
    client_names = [c["client_name"] for c in clients]
    client_entity = {c["client_name"]: c["entity_code"] for c in clients}
    building_client = {b["building_name"]: b["client_name"] for b in buildings}
    rows = []

    for customer in customers:
        ref = f"{customer.entity_code} {customer.customer_no}"
        match = match_name(customer.customer_name, client_names)
        client = match.name if match else None
        if client is None and customer.has_activity:
            flags.add("finance", ref, f"Customer {customer.customer_name!r} is billed but matches no client agreement",
                      "Its revenue and receivables are not attributed to a client", 0.3)
        if not customer.in_master and customer.has_activity:
            flags.add("finance", ref,
                      f"Customer {customer.customer_no} is billed but missing from the "
                      f"{customer.entity_code} customer master",
                      "Taken from invoices and receivables" +(f"; matched to {client} by name" if client else ""),
                      0.9)
        for site in sorted(customer.invoiced_sites):
            site_client = building_client.get(finance_building.get(site))
            if client and site_client and site_client != client:
                flags.add("finance", ref, f"Invoices site {site!r}, a building of {site_client}, not {client}",
                          "Invoice lines kept under the customer as billed", 0.4)
        rows.append({"entity_code": customer.entity_code, "customer_no": customer.customer_no,
                     "customer_name": customer.customer_name, "client_name": client,
                     "status": customer.status, "in_master": customer.in_master, "billing": False,
                     "match_method": match.method if match else None,
                     "confidence": match.confidence if match else None, "source_ref": customer.ref})

    # One billing customer per client.
    by_client = collections.defaultdict(list)
    for row, customer in zip(rows, customers):
        if row["client_name"]:
            by_client[row["client_name"]].append((row, customer))
    for client in client_names:
        candidates = by_client.get(client, [])
        if not candidates:
            flags.add("finance", client, "No finance customer matches this client",
                      "Its revenue and receivables cannot be found", 0.3)
            continue
        entity = client_entity[client]
        # Preference: billed under the contracting entity, then billed at all,
        # then listed under the contracting entity.
        ranked = sorted(candidates, key=lambda pair: (
            not (pair[1].has_activity and pair[1].entity_code == entity),
            not pair[1].has_activity,
            not (pair[1].in_master and pair[1].entity_code == entity)))
        billing_row, billing = ranked[0]
        billing_row["billing"] = True
        if entity and billing.entity_code != entity:
            flags.add("finance", f"{billing.entity_code} {billing.customer_no}",
                      f"{client} is billed by {billing.entity_code}, but its agreement is with {entity}",
                      "Revenue and receivables taken as billed", 0.6)
        for row, other in ranked[1:]:
            flags.add("finance", f"{other.entity_code} {other.customer_no}",
                      f"{client} has a second customer record ({other.entity_code} {other.customer_no}"
                      f"{'' if other.has_activity else ', no invoices or receivables'})",
                      f"Kept as an alias; {billing.entity_code} {billing.customer_no} is the billing customer",
                      0.8)
    return rows
