"""Reading personnel forms: what is sent, failures, department facts."""

from app.llm.client import ExtractionFailed
from app.resolve.paf import PafDocument, department_evidence, read_pafs
from tests.employee_fixtures import form, location

DOC = PafDocument("PAF_1.pdf", "sha-1", b"%PDF-1.4 fake")


class FakeExtractor:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.requests = answer, error, []

    def extract(self, **request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return self.answer


def test_form_is_sent_as_a_pdf_keyed_by_its_hash():
    extractor = FakeExtractor(answer=form())
    forms, flags = read_pafs([DOC], extractor)

    [request] = extractor.requests
    assert request["input_sha256"] == "sha-1" and request["task"] == "paf"
    assert request["content"][0]["source"]["media_type"] == "application/pdf"
    assert forms["PAF_1.pdf"].employee_id == "E1"
    assert not flags


def test_failed_reading_is_flagged_and_the_form_skipped():
    forms, flags = read_pafs([DOC], FakeExtractor(error=ExtractionFailed("the model declined to answer")))
    assert forms == {}
    assert "could not be read" in flags[0].issue and flags[0].confidence == 0.0


def test_without_a_model_every_form_is_flagged():
    forms, flags = read_pafs([DOC], None)
    assert forms == {} and "no model API key" in flags[0].issue


def test_low_confidence_fields_are_flagged():
    _, flags = read_pafs([DOC], FakeExtractor(answer=form(unreadable=["effective_date"])))
    assert "effective_date" in flags[0].issue


def test_every_written_location_states_its_department():
    transfer = form(action="TRANSFER", from_location=location("100", "Tower A"),
                    to_location=location("200", "Tower B"))
    assert department_evidence({"PAF_1.pdf": transfer}) == [
        ("100", "Tower A", "PAF_1.pdf"), ("200", "Tower B", "PAF_1.pdf")]
