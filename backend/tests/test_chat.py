"""The chatbot: read-only structured queries, answers that cite only what the
queries returned, and an explicit "the data cannot answer"."""

import json
from types import SimpleNamespace as NS

import pytest
from sqlalchemy.dialects import postgresql

from app.chat.agent import MAX_STEPS, ChatAgent, ChatFailed
from app.chat.query import Query, QueryError, build, catalog, key_columns


def sql(q: dict) -> str:
    return str(build(Query.model_validate(q)).compile(dialect=postgresql.dialect(),
                                                      compile_kwargs={"literal_binds": True}))


# --- query building ------------------------------------------------------------------

def test_catalog_lists_tables_with_their_columns():
    text = catalog()
    assert "core.kpi_building:" in text and "gross_margin decimal" in text and "shift_date date" in text


def test_a_record_query_always_returns_the_key_and_binds_typed_values():
    out = sql({"table": "core.absence", "columns": ["code"],
               "filters": [{"column": "shift_date", "op": "gte", "value": "2026-10-19"},
                           {"column": "code", "op": "in", "value": ["SKP", "SKU"]}]})
    assert "core.absence.source, core.absence.source_ref, core.absence.code" in out
    employee = sql({"table": "core.employee", "columns": ["full_name"]})
    assert "core.employee.full_name, core.employee.source_ref" in employee   # where it came from, always
    assert "shift_date >= '2026-10-19'" in out and "IN ('SKP', 'SKU')" in out
    assert key_columns("core.employee") == ("employee_id",)


def test_a_grouped_query_returns_totals():
    out = sql({"table": "core.absence", "group_by": ["code"], "metrics": [{"fn": "count"}],
               "order_by": [{"column": "count", "descending": True}], "limit": 5})
    assert "count(*) AS count" in out and "GROUP BY core.absence.code" in out
    assert "ORDER BY count DESC" in out and "LIMIT 6" in out   # one extra row shows truncation


def test_contains_is_case_insensitive_and_literal():
    out = sql({"table": "core.employee", "filters": [{"column": "full_name", "op": "contains", "value": "50%_x"}]})
    assert "ILIKE" in out and "ESCAPE '/'" in out and "50/%%/_x" in out   # % doubled by the driver's format


@pytest.mark.parametrize("bad, message", [
    ({"table": "pg_catalog.pg_user"}, "Unknown table"),
    ({"table": "core.employee", "columns": ["salary"]}, "no column 'salary'"),
    ({"table": "core.attendance", "filters": [{"column": "shift_date", "op": "eq", "value": "yesterday"}]},
     "not a valid value"),
    ({"table": "core.absence", "filters": [{"column": "code", "op": "in", "value": "SKP"}]}, "non-empty list"),
    ({"table": "core.coverage_billing", "metrics": [{"fn": "sum"}]}, "needs a column"),
])
def test_bad_queries_are_refused_with_a_reason(bad, message):
    with pytest.raises(QueryError, match=message):
        build(Query.model_validate(bad))


# --- the agent -------------------------------------------------------------------------

def tool_call(call_id, **query):
    return NS(type="tool_use", id=call_id, name="query_records", input=query)


def final(answer, answered=True, sources=()):
    return NS(type="tool_use", id="answer", name="give_answer",
              input={"answer": answer, "answered": answered, "sources": list(sources)})


class FakeClaude:
    """Plays back scripted responses and keeps what it was sent."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.sent = []
        self.messages = self

    def create(self, **request):
        self.sent.append(request)
        content = self.turns.pop(0)
        stop = "tool_use" if any(b.type == "tool_use" for b in content) else "end_turn"
        self.sent[-1] = {**request, "messages": list(request["messages"])}   # as it was when sent
        return NS(content=content, stop_reason=stop, usage=NS(input_tokens=100, output_tokens=10))


EMPLOYEES = [{"employee_id": "E10033", "full_name": "Besnik Rexhepi", "source_ref": "hr.csv:12"}]


def fake_db(q: Query) -> dict:
    build(q)   # names are checked as the real query.run does
    if q.table == "core.employee":
        return {"rows": EMPLOYEES, "truncated": False, "keys": ["employee_id"]}
    if q.aggregate:
        return {"rows": [{"code": "SKP", "count": 18}], "truncated": False, "keys": []}
    return {"rows": [], "truncated": False, "keys": ["source", "source_ref"]}


def agent(claude):
    return ChatAgent(claude, "claude-test", fake_db)


def test_an_answer_cites_the_rows_its_queries_returned():
    claude = FakeClaude([tool_call("t1", table="core.employee",
                                   filters=[{"column": "full_name", "op": "contains", "value": "Besnik"}])],
                        [final("Besnik Rexhepi is E10033.", sources=["R1"])])
    reply = agent(claude).ask("Who is Besnik?")
    assert (reply.answered, reply.cited) == (True, True)
    [source] = reply.sources
    assert source["key"] == {"employee_id": "E10033"} and source["row"]["source_ref"] == "hr.csv:12"
    shown = json.loads(claude.sent[1]["messages"][-1]["content"][0]["content"])
    assert [t["name"] for t in claude.sent[0]["tools"]] == ["query_records", "give_answer"]
    assert shown["query_ref"] == "Q1" and shown["rows"][0]["ref"] == "R1"
    assert reply.usage == {"input_tokens": 200, "output_tokens": 20, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0}


def test_references_no_query_returned_are_dropped():
    claude = FakeClaude([tool_call("t1", table="core.absence", group_by=["code"], metrics=[{"fn": "count"}])],
                        [final("18 paid sick days.", sources=["Q1", "R7", "Q9"])])
    reply = agent(claude).ask("How many SKP?")
    assert [s["ref"] for s in reply.sources] == ["Q1"] and reply.sources[0]["row_count"] == 1


def test_an_answer_citing_nothing_is_marked_as_not_linked():
    reply = agent(FakeClaude([final("Probably about 20.", sources=["R1"])])).ask("How many?")
    assert reply.answered and not reply.cited and reply.sources == []


def test_when_the_data_cannot_answer_it_says_so():
    claude = FakeClaude([tool_call("t1", table="core.absence",
                                   filters=[{"column": "reason", "op": "eq", "value": "WEATHER"}])],
                        [final("No call-out gives weather as the reason.", answered=False, sources=["Q1"])])
    reply = agent(claude).ask("Who stayed home because of snow?")
    assert (reply.answered, reply.cited) == (False, True)
    assert reply.queries[0]["row_count"] == 0


def test_a_bad_query_goes_back_to_the_model_as_an_error():
    claude = FakeClaude([tool_call("t1", table="core.salaries")], [final("No salary table.", answered=False)])
    reply = agent(claude).ask("Salaries?")
    result = claude.sent[1]["messages"][-1]["content"][0]
    assert result["is_error"] and "Unknown table" in result["content"]
    assert not reply.answered and reply.queries == []


def test_the_prompt_is_cached_and_the_answer_tool_is_strict():
    claude = FakeClaude([final("ok", sources=[])])
    agent(claude).ask("hi", history=[{"question": "q1", "answer": "a1"}])
    request = claude.sent[0]
    assert request["system"][0]["cache_control"] == {"type": "ephemeral"}
    answer_tool = request["tools"][1]
    assert answer_tool["strict"] and answer_tool["input_schema"]["required"] == ["answer", "answered", "sources"]
    assert [m["role"] for m in request["messages"]] == ["user", "assistant", "user"]


def test_a_plain_text_answer_is_nudged_once_then_shown_as_not_linked():
    text = NS(type="text", text="About twenty.")
    claude = FakeClaude([text], [text])
    reply = agent(claude).ask("How many?")
    assert claude.sent[1]["messages"][-1] == {"role": "user", "content": "Give your final answer by calling "
                                              "give_answer, citing the references you relied on."}
    assert (reply.answer, reply.answered, reply.cited) == ("About twenty.", True, False)


def test_it_stops_after_a_fixed_number_of_steps():
    claude = FakeClaude(*[[tool_call(f"t{i}", table="core.period")] for i in range(MAX_STEPS)])
    reply = agent(claude).ask("loop")
    assert not reply.answered and len(claude.sent) == MAX_STEPS


def test_an_answer_that_is_not_the_expected_shape_fails_loudly():
    bad = NS(type="tool_use", id="a", name="give_answer", input={"answer": "x"})
    with pytest.raises(ChatFailed):
        agent(FakeClaude([bad])).ask("?")
