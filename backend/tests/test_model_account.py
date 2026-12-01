"""When the model provider refuses the whole account (no credits, bad key), the
run must stop before payroll is written. Problems with one document, or a
passing fault, are still just an exception for that document."""

import anthropic
import httpx
import pytest
from pydantic import BaseModel

from app import pipeline
from app.callouts.extract import Message, extract_callouts
from app.llm.client import ClaudeExtractor, ExtractionFailed, ModelAccountError
from app.resolve.paf import PafDocument, read_pafs


class Answer(BaseModel):
    value: str


def refusal(status: int, message: str) -> anthropic.APIStatusError:
    """The error the SDK raises for an HTTP error answer."""
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.invalid/v1/messages"))
    return anthropic.APIStatusError(message, response=response, body=None)


class FailingClient:
    """Stands in for `anthropic.Anthropic`: every request raises `error`."""

    def __init__(self, error):
        self.error = error
        self.messages = self

    def parse(self, **request):
        raise self.error


def extract_with(error):
    extractor = ClaudeExtractor("key", "model", client=FailingClient(error))
    return extractor.extract(system="s", content=[], output_type=Answer)


# --- which errors mean "the account", and which mean "this document" -------------------

@pytest.mark.parametrize("status, message", [
    (400, "Your credit balance is too low to access the Anthropic API."),
    (401, "invalid x-api-key"),
    (403, "Your API key does not have permission to use the specified resource."),
])
def test_an_account_problem_raises_the_error_that_stops_the_run(status, message):
    with pytest.raises(ModelAccountError, match="add credits"):
        extract_with(refusal(status, message))


@pytest.mark.parametrize("status, message", [
    (400, "the schema is not supported"),      # a 400 about this request only
    (500, "overloaded"),                       # a fault that may pass
])
def test_a_problem_with_one_request_is_still_a_failed_extraction(status, message):
    with pytest.raises(ExtractionFailed):
        extract_with(refusal(status, message))


def test_the_account_error_is_not_an_extraction_failure():
    """Otherwise the per-document handlers would swallow it."""
    assert not issubclass(ModelAccountError, ExtractionFailed)


# --- the callers must not turn it into one more exception row --------------------------

class RefusingExtractor:
    def extract(self, **request):
        raise ModelAccountError("no credits")


def test_reading_forms_stops_instead_of_flagging_each_form():
    with pytest.raises(ModelAccountError):
        read_pafs([PafDocument("PAF_1.pdf", "sha-1", b"%PDF-1.4 fake")], RefusingExtractor())


def test_reading_messages_stops_instead_of_flagging_each_message():
    with pytest.raises(ModelAccountError):
        extract_callouts([Message("reception_log", "1", "I am sick")], RefusingExtractor())


# --- and the pipeline must not reach payroll -------------------------------------------

def test_the_pipeline_stops_before_payroll_when_the_account_is_refused(monkeypatch):
    ran = []

    def step(name):
        return lambda: ran.append(name)

    def refused():
        raise ModelAccountError("no credits")

    monkeypatch.setattr(pipeline, "STEPS", (("raw load", step("raw")), ("core build", refused),
                                            ("payroll", step("payroll")), ("outputs", step("outputs"))))
    assert pipeline.main() == 1
    assert ran == ["raw"]   # payroll and the outputs never ran
