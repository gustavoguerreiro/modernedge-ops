"""Resolution layer: from raw source rows to one trusted record per thing.

Reads only the `raw` schema and writes the `core` schema. Every record keeps
a reference to the source rows it came from, and whatever cannot be resolved
with confidence becomes an exception (core.exception) with a reason, the
action taken and a confidence, rather than being guessed silently.
"""
