"""Tables of the `core` schema: resolved records.

Like `raw`, the schema is rebuilt from scratch on every run (it is entirely
derived from `raw`), so these definitions are always the truth. Every table
names the document or rows it was resolved from, so a figure built on it can
be traced back.
"""

from sqlalchemy import Boolean, Column, Date, Float, Integer, MetaData, Numeric, Table, Text

SCHEMA = "core"
metadata = MetaData(schema=SCHEMA)

Money = Numeric(14, 2)
Rate = Numeric(8, 4)  # percentages as fractions, e.g. 0.1500


# The month being reported on. One row.
period = Table(
    "period", metadata,
    Column("period", Text, nullable=False),         # YYYY-MM
    Column("start_date", Date, nullable=False),
    Column("end_date", Date, nullable=False),
)

# One row per client agreement.
client = Table(
    "client", metadata,
    Column("client_name", Text, primary_key=True),   # as written in the agreement
    Column("contractor", Text, nullable=False),      # signing legal entity
    Column("entity_code", Text),                     # that entity's code in finance
    Column("effective_date", Date, nullable=False),
    Column("backup_template", Text),                 # A, B, or null if coverage not billable
    Column("source_file", Text, nullable=False),
)

# One row per building, with its terms in force at the end of the period.
building = Table(
    "building", metadata,
    Column("building_name", Text, primary_key=True),  # exactly as in Schedule B
    Column("client_name", Text, nullable=False),
    Column("day_posts", Integer, nullable=False),
    Column("night_posts", Integer, nullable=False),
    Column("contracted_headcount", Integer, nullable=False),  # day + night posts
    Column("pricing_basis", Text, nullable=False),     # FIXED_FEE or COST_PLUS
    Column("monthly_fee", Money),
    Column("markup", Rate),
    Column("coverage_billable", Boolean, nullable=False),
    Column("source_file", Text, nullable=False),
    Column("source_ref", Text, nullable=False),        # where in the file, incl. amendments applied
)

# Every dated change to a building's posts, from amendments.
building_post_change = Table(
    "building_post_change", metadata,
    Column("building_name", Text, nullable=False),
    Column("shift", Text, nullable=False),             # DAY or NIGHT
    Column("old_posts", Integer, nullable=False),
    Column("new_posts", Integer, nullable=False),
    Column("effective_date", Date, nullable=False),
    Column("applied", Boolean, nullable=False),        # in force by the end of the period?
    Column("source_file", Text, nullable=False),
)

# Hourly rates. rate_group: UNION (CBA Appendix A) or NON_UNION (rate card).
wage_rate = Table(
    "wage_rate", metadata,
    Column("classification", Text, nullable=False),
    Column("rate_group", Text, nullable=False),
    Column("effective_date", Date, nullable=False),
    Column("hourly_rate", Money, nullable=False),
    Column("source_file", Text, nullable=False),
)

labor_burden = Table(
    "labor_burden", metadata,
    Column("rate_group", Text, primary_key=True),      # UNION or NON_UNION
    Column("burden", Rate, nullable=False),
    Column("source_file", Text, nullable=False),
)

# Everything that could not be resolved or was flagged (output/exceptions.csv).
exception = Table(
    "exception", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("source", Text, nullable=False),
    Column("record_ref", Text, nullable=False),
    Column("issue", Text, nullable=False),
    Column("action_taken", Text, nullable=False),
    Column("confidence", Float, nullable=False),
)
