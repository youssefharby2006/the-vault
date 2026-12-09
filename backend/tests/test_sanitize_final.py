"""The fixes from the final red team and the final load test, 2026-09-14.

No GLiNER weights: detectors are stubs returning the spans the real encoder
was seen to return, so these hold in CI.
"""

from __future__ import annotations

import math
import os

from LLM.model import GenerationRequest, GenerationResponse, Message
from LLM.sanitizing_server import SanitizingServer
from sanitize import ner_detector as nd
from sanitize.client_names import ClientNames
from sanitize.model import Entity
from sanitize.ner_detector import NerDetector, _entity
from sanitize.verify import find_residue


class Finds:
    """A detector that returns exactly the entities it is given."""

    def __init__(self, *entities: Entity):
        self.entities = entities

    def detect(self, text):
        return [e for e in self.entities if e.text.lower() in text.lower()]


class Recorder:
    def __init__(self):
        self.messages = []

    def generate(self, request):
        self.messages = [(m.role, m.content) for m in request.messages]
        body = "\n".join(c for r, c in self.messages if r != "system")
        return GenerationResponse(text=body, model="fake", input_tokens=0,
                                  output_tokens=0, finish_reason="stop")

    def stream(self, request):
        yield self.generate(request).text

    def health(self):
        return True


def gate(detector, text, system="You are The Vault."):
    inner = Recorder()
    answer = SanitizingServer(inner, detector).generate(
        GenerationRequest([Message("system", system), Message("user", text)])
    )
    sent = "\n".join(c for r, c in inner.messages if r != "system")
    note = inner.messages[0][1]
    return sent, answer.text, note


def span(text, label="person"):
    return {"text": text, "label": label, "score": 0.9}


class TestNoFalseRefusals:
    def test_the_gates_own_placeholders_are_not_residue(self):
        """The prompt builder's "URL:" label, taken for a name, matched
        inside [[URL_1]] and refused nearly every ClickUp prompt."""
        assert find_residue("see [[URL_1]] and [[ID_2]]",
                            [Entity("URL", "partner", "ner"), Entity("ID", "brand", "ner")]) == []

    def test_a_real_leftover_is_still_residue(self):
        assert find_residue("URL: [[URL_1]] Northwind", [Entity("Northwind", "client", "ner")])

    def test_a_prompt_with_a_url_label_is_answered(self):
        text = "Title: Kickoff\nURL: https://app.clickup.com/t/abc123\nEvidence: Acme Dental asked."
        sent, answer, _ = gate(Finds(Entity("URL", "partner", "ner"),
                                     Entity("Acme Dental", "client", "ner")), text)
        assert "Acme Dental" not in sent
        assert answer == text


class TestTheLastSweep:
    def test_an_iban_split_by_a_wrong_span_does_not_leave_its_digits(self):
        """"IBAN ae07" taken for a person broke the digit run apart, and the
        other 19 digits of the account went out."""
        text = "IBAN ae07 0331 2345 6789 0123 456 (lowercase in the email)"
        sent, answer, _ = gate(Finds(Entity("IBAN ae07", "person", "ner")), text)
        assert "0331" not in sent and "6789" not in sent
        assert answer == text

    def test_an_at_mention_takes_its_surname_with_it(self):
        text = "Reply from Omar: done. @Grace Liu please QA."
        sent, answer, _ = gate(Finds(), text)
        assert "Grace" not in sent and "Liu" not in sent
        assert answer == text


class TestWhatTheEncoderMayReturn:
    def test_a_two_letter_surname_is_a_name(self):
        for literal in ("Ng", "Wu", "Li"):
            assert _entity(span(literal, "last name")) is not None, literal

    def test_a_two_letter_capital_word_is_still_not(self):
        assert _entity(span("IT", "product name")) is None
        assert _entity(span("IT", "person")) is None

    def test_hubspot_field_names_and_amounts_are_not_names(self):
        for literal in ("lifecycle_stage", "hs_pipeline_stage", "dealId", "portalId",
                        "AED 96,000", "USD 27,000", "$4,200", "contractsent"):
            assert _entity(span(literal, "product name")) is None, literal


class TestOnePartyTwoSpellings:
    def test_claude_is_told_a_short_form_is_the_same_company(self):
        detector = Finds(Entity("Northwind Traders LLC", "client", "ner"),
                         Entity("Northwind", "client", "ner"))
        _, _, note = gate(detector, "Northwind Traders LLC signed. Northwind wants SSO.")
        assert "is another way of writing" in note

    def test_a_surname_shared_by_two_people_is_left_ambiguous(self):
        """A bare "Haddad" is part of two people's names: tying it to either
        would be a guess, so the note says nothing about it."""
        detector = Finds(Entity("Rania Haddad", "person", "ner"),
                         Entity("Omar Haddad", "person", "ner"),
                         Entity("Haddad", "person", "ner"))
        text = "Rania Haddad approved. Omar Haddad objected. Haddad wants a call."
        _, answer, note = gate(detector, text)
        assert "is another way of writing" not in note
        assert answer == text


class TestTheClientListCannotStickEmpty:
    def test_an_empty_read_keeps_the_last_list(self, tmp_path):
        path = tmp_path / "names.txt"
        path.write_text("Gong\n", encoding="utf-8")
        names = ClientNames(str(path))
        path.write_text("", encoding="utf-8")  # the moment between truncate and write
        assert [e.text for e in names.detect("Gong wants a demo")] == ["Gong"]

    def test_a_change_inside_one_timestamp_tick_is_still_read(self, tmp_path):
        path = tmp_path / "names.txt"
        path.write_text("Gong\n", encoding="utf-8")
        stamp = os.stat(path).st_mtime_ns
        names = ClientNames(str(path))
        path.write_text("Gong\nBreeze Holdings\n", encoding="utf-8")
        os.utime(path, ns=(stamp, stamp))  # same time, different size
        assert [e.text for e in names.detect("Breeze Holdings asked")] == ["Breeze Holdings"]


class TestBoundedBatches:
    def test_a_long_document_goes_to_the_encoder_a_few_windows_at_a_time(self, monkeypatch):
        calls = []

        class Model:
            def batch_predict_entities(self, texts, labels, threshold):
                calls.append(len(texts))
                return [[] for _ in texts]

        detector = NerDetector()
        monkeypatch.setitem(nd._LOADED, detector._settings.model, Model())
        text = " ".join(f"word{i}" for i in range(6000))
        detector.detect(text)

        windows = len(nd._windows(text, nd.WINDOW_CHARS, nd.WINDOW_OVERLAP))
        assert max(calls) <= nd.PREDICT_BATCH
        assert len(calls) >= math.ceil(windows / nd.PREDICT_BATCH)
