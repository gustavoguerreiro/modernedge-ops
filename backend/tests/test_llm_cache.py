"""The answer cache: the model is asked once per distinct question."""

from pydantic import BaseModel

from app.llm.cache import CachedExtractor


class Answer(BaseModel):
    value: str


class FakeModel:
    model = "fake-model"

    def __init__(self):
        self.calls = []

    def extract(self, *, system, content, output_type):
        self.calls.append(system)
        return output_type(value=f"answer {len(self.calls)}"), {"input_tokens": 1, "output_tokens": 1}


class DictStore:
    def __init__(self):
        self.rows = {}

    def get(self, key):
        row = self.rows.get(key)
        return row["output"] if row else None

    def put(self, key, row):
        self.rows[key] = row


def ask(extractor, *, system="Transcribe.", sha="abc"):
    return extractor.extract(task="paf", input_ref="form.pdf", input_sha256=sha,
                             system=system, content=[], output_type=Answer)


def test_same_question_is_answered_from_the_cache():
    model, store = FakeModel(), DictStore()
    first = ask(CachedExtractor(model, store))
    again = ask(CachedExtractor(model, store))  # a later run, same store

    assert first == again == Answer(value="answer 1")
    assert len(model.calls) == 1


def test_a_changed_document_or_prompt_is_asked_again():
    model, store = FakeModel(), DictStore()
    extractor = CachedExtractor(model, store)

    ask(extractor)
    ask(extractor, sha="def")                     # the scan changed
    ask(extractor, system="Transcribe exactly.")  # the prompt changed

    assert len(model.calls) == 3 and extractor.calls == 3
