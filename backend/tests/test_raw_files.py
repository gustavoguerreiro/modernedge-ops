"""Client file readers. Fixtures are synthetic files written to a temp folder."""

import openpyxl
import pytest

from app.raw.files import (
    SourceFormatError,
    find_files,
    read_callout_log,
    read_chat_export,
    read_hr_roster,
    read_labor_budget,
    read_ta_punches,
)


def write(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_find_files_requires_a_match(tmp_path):
    (tmp_path / "hr").mkdir()
    with pytest.raises(SourceFormatError):
        find_files(tmp_path, "hr", "*roster*.csv")
    assert find_files(tmp_path, "hr", "*.pdf", required=False) == []


def test_hr_roster_reads_dated_column_names(tmp_path):
    path = write(tmp_path, "roster.csv",
                 "employee_id,last_name,first_name,middle_initial,job_class,union_member,"
                 "local_member_no,home_location,department,shift,employment_type,hire_date,"
                 "status,termination_date,sick_days_remaining_2027_03_01,clinic_day_used_2027,"
                 "primary_language\n"
                 "E1,DOE,Jane,Q,Cleaner,Y,L-1,BLD-01,410,NIGHT,PERMANENT,2020-01-01,ACTIVE,,7,N,English\n")

    [row] = read_hr_roster(path)

    assert row["employee_id"] == "E1"
    assert row["sick_days_remaining"] == "7"
    assert row["sick_days_as_of"] == "2027_03_01"
    assert row["termination_date"] is None  # empty field -> None
    assert row["source_row"] == 2


def test_punch_layout_is_detected_from_the_header(tmp_path):
    v1 = write(tmp_path, "a.csv", "badge_no,employee_name,site,punch_type,punch_time,device_id\n"
                                  '0010041,"DOE, JANE",TOWER A,IN,10/01/2026 06:46,TA-1\n')
    v2 = write(tmp_path, "b.csv", "EmpBadge,Name,SiteCode,Event,Timestamp,Terminal\n"
                                  "10041,Jane Doe,S-101,CLOCK_IN,2026-10-19T06:46:00-04:00,T1\n")

    [old] = read_ta_punches(v1)
    [new] = read_ta_punches(v2)

    assert (old["layout"], old["badge"], old["employee_name"]) == ("v1", "0010041", "DOE, JANE")
    assert (new["layout"], new["badge"], new["event"]) == ("v2", "10041", "CLOCK_IN")


def test_unknown_punch_layout_stops_the_run(tmp_path):
    path = write(tmp_path, "c.csv", "Badge,Who,Where,What,When\n1,x,y,z,w\n")
    with pytest.raises(SourceFormatError, match="unknown clock export header"):
        read_ta_punches(path)


def test_callout_log_keeps_spreadsheet_row_numbers(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Date", "Time", "Taken By", "Channel", "VM Received", "Caller", "Message", "Sent to Ops"])
    ws.append(["10/02/2026", "08:51 AM", "Reception", "Phone", None, "Jane Doe", "Sick tonight", "9AM"])
    ws.append([None] * 8)  # blank row is skipped, but numbering continues
    ws.append(["10/03/2026", "09:00 AM", "Reception", "Voicemail", "10/03 01:00", "J. Doe", "VM: out", "9AM"])
    path = tmp_path / "log.xlsx"
    wb.save(path)

    rows = read_callout_log(path)

    assert [r["source_row"] for r in rows] == [2, 4]
    assert rows[1]["vm_received"] == "10/03 01:00"
    assert rows[0]["vm_received"] is None


def test_labor_budget_skips_title_and_subtotal_rows(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["LABOR BUDGET - FY26"])
    ws.append([])
    ws.append(["Building", "Position", "Employee", "Shift", "Status", "Wkly Hrs", "Rate", "Wkly Cost"])
    ws.append(["Tower A", "Cleaner", "Jane Doe", "Night", "Perm", 40, 23.26, "=F4*G4"])
    ws.append(["Tower A subtotal", None, None, None, None, None, None, "=SUM(H4:H4)"])
    path = tmp_path / "budget.xlsx"
    wb.save(path)

    [row] = read_labor_budget(path)

    assert (row["employee"], row["rate"], row["source_row"]) == ("Jane Doe", "23.26", 4)


def test_chat_export_senders_system_lines_and_continuations(tmp_path):
    path = write(tmp_path, "chat.txt",
                 "[10/01/26, 7:00:00 AM] Messages and calls are end-to-end encrypted.\n"
                 "[10/07/26, 9:47:00 AM] Carmen Ortiz: Jelena texted: sick, out tonight\n"
                 "second line of the same message\n"
                 "[10/07/26, 9:49:00 AM] Paul Brennan: posting\n")

    system, message, reply = read_chat_export(path)

    assert system["sender"] is None
    assert message["sender"] == "Carmen Ortiz"
    assert message["text"] == "Jelena texted: sick, out tonight\nsecond line of the same message"
    assert message["source_row"] == 2
    assert reply["sent_at"] == "10/07/26, 9:49:00 AM"
