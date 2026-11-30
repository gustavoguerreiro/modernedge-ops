"""Raw layer: every source loaded as it arrived, before any interpretation.

Nothing here decides what the data means (which building "MERIDIAN 1" is, who
"Angela B." is). It only gets each source into Postgres faithfully, with a
pointer back to where every row came from, so later layers and the interface
can trace any figure to its source record.
"""
