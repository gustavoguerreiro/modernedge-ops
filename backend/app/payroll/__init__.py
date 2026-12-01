"""Part B6: writing the decided absences to payroll, the system of record.

  writer.py   what to send: make payroll hold each decided absence exactly
              once, with its code, and report what payroll did with it
  store.py    the persistent `payroll` schema (audit log, last run's
              outcomes) and the pipeline step that runs the writer
"""
