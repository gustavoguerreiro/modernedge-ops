"""Call-outs (brief, Part B5): every message about an absence, from the
reception log and the area managers' chat, turned into a coded absence.

  extract.py  Claude reads each message (three languages, free text) into a
              fixed schema: what kind of message, who, why, which days.
  decide.py   Everything else is deterministic code: when the call was
              received, which dates and shift, which employee, duplicates,
              and the payroll code under Article 14 of the union agreement.
"""
