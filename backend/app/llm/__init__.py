"""Model calls: structured extraction with Claude, cached by content.

The model is only used where a rule cannot do the job: reading scanned forms
and free-text call-outs. Everything it returns is validated against a schema,
and every decision made with it afterwards is deterministic code.
"""
