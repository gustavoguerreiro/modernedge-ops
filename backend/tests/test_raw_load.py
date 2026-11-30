"""Raw load orchestration helpers that need no database or network."""

from app.raw.load import resolve_period


def test_period_is_inferred_from_the_busiest_punch_month():
    # Both clock layouts count; a night shift's last punch spilling into the
    # next month does not change the answer.
    punches = [{"punch_time": "10/31/2026 23:59"}, {"punch_time": "2026-10-19T06:46:00-04:00"},
               {"punch_time": "2026-11-01T00:05:00-04:00"}]
    assert resolve_period(None, punches) == "2026-10"


def test_configured_period_wins():
    assert resolve_period("2027-03", [{"punch_time": "10/01/2026 06:46"}]) == "2027-03"
