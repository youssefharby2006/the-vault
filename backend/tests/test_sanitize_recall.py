"""The gate's recall fixes from the 2026-09-14 red-team runs.

48 of 242 planted secrets reached the fake Claude before these; 2 after the
first round. No GLiNER weights: the encoder is a fake that returns spans the
way the real one was measured to, so these hold in CI.
"""

from __future__ import annotations

from sanitize import ner_detector as nd
from sanitize.model import Entity
from sanitize.ner_detector import NerDetector, _complete, _entity, _windows
from sanitize.registry import EntityRegistry
from sanitize.verify import find_residue, substitute


def span(text, label="person", start=None, end=None, score=0.9):
    found = {"text": text, "label": label, "score": score}
    if start is not None:
        found.update(start=start, end=end)
    return found


class FakeModel:
    """Returns, for each text, the spans `answers` gives for it."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def batch_predict_entities(self, texts, labels, threshold):
        self.calls.append(list(texts))
        out = []
        for text in texts:
            spans = []
            for literal, label in self.answers.get(text, []):
                start = text.find(literal)
                spans.append(span(literal, label, start, start + len(literal)))
            out.append(spans)
        return out


def detector_with(answers, monkeypatch):
    model = FakeModel(answers)
    detector = NerDetector()
    monkeypatch.setitem(nd._LOADED, detector._settings.model, model)
    return detector, model


class TestWhatIsNotAName:
    def test_two_letter_spans_are_dropped(self):
        """"IT" became an entity and every "it" in the text went with it."""
        assert _entity(span("IT", "product name")) is None

    def test_spans_made_only_of_ordinary_words_are_dropped(self):
        for literal in ("June", "three sales reps", "Q4 review", "CFO", "Phase 2",
                        "lifecycle stage cleanup job", "Closed Won"):
            assert _entity(span(literal, "project name")) is None, literal

    def test_a_name_with_one_ordinary_word_is_still_a_name(self):
        assert _entity(span("Meridel Health", "company")) is not None

    def test_a_client_named_after_a_tool_is_still_a_name(self):
        """A regression: counting tool names as ordinary words dropped these."""
        for literal in ("Notion Health", "Zoom Dental", "Slack Retail"):
            assert _entity(span(literal, "company")) is not None, literal

    def test_a_client_named_after_a_tool_in_a_list_is_re_read(self, monkeypatch):
        text = "Clients: Notion Health, Zoom Dental."
        detector, model = detector_with(
            {text: [], "Notion Health": [("Notion Health", "company")],
             "Zoom Dental": [("Zoom Dental", "company")]},
            monkeypatch,
        )
        found = {entity.text for entity in detector.detect(text)}
        assert {"Notion Health", "Zoom Dental"} <= found

    def test_hubspot_products_and_the_product_itself_are_public(self):
        for literal in ("Sales Hub Professional", "Marketing Hub", "The Vault", "Zoho"):
            assert _entity(span(literal, "product name")) is None, literal


class TestSpansAreCompleted:
    def test_a_fragment_grows_to_its_whole_word(self):
        text = "Put it in the H column please."
        start = text.find("lumn")
        grown = _complete(span("lumn", "product name", start, start + 4), text)
        assert grown["text"] == "column"
        assert _entity(grown) is None

    def test_a_surname_takes_in_the_first_name_beside_it(self):
        text = "Attendees: Anjali Deshmukh, Yuto Hanazawa."
        start = text.find("Deshmukh")
        grown = _complete(span("Deshmukh", "last name", start, start + 8), text)
        assert grown["text"] == "Anjali Deshmukh"

    def test_a_name_does_not_swallow_the_word_that_introduces_it(self):
        text = "Please ask Anjali Deshmukh."
        start = text.find("Anjali")
        grown = _complete(span("Anjali", "first name", start, start + 6), text)
        assert grown["text"] == "Anjali Deshmukh"


class TestWindowsCutOnWhitespace:
    def test_no_window_starts_or_ends_inside_a_word(self):
        text = " ".join(f"word{i:04d}" for i in range(600))
        windows = _windows(text, 1200, 200)
        assert len(windows) > 1
        for window in windows:
            assert window == window.strip()
            assert window in text
            assert all(piece.startswith("word") for piece in window.split())

    def test_every_word_is_in_some_window(self):
        text = " ".join(f"w{i}" for i in range(2000))
        windows = _windows(text, 300, 60)
        covered = {word for window in windows for word in window.split()}
        assert covered == set(text.split())


class TestTheSecondPass:
    def test_a_name_the_dense_list_hid_is_caught_on_its_own(self, monkeypatch):
        text = "Attendees: Rania Haddad, Mei-Ling Tsao, Ciaran Doyle."
        detector, model = detector_with(
            {
                text: [("Rania Haddad", "person"), ("Ciaran Doyle", "person")],
                "Mei-Ling Tsao": [("Mei-Ling", "first name"), ("Tsao", "last name")],
            },
            monkeypatch,
        )

        found = {entity.text for entity in detector.detect(text)}

        assert "Mei-Ling Tsao" in found
        assert model.calls[1] == ["Mei-Ling Tsao"], "only the uncovered item is re-read"

    def test_public_tools_and_ordinary_words_are_not_re_read(self, monkeypatch):
        text = "We use HubSpot, Zapier, Sales Hub. Next steps: Closed Won."
        detector, model = detector_with({}, monkeypatch)

        detector.detect(text)

        assert len(model.calls) == 1


class TestCompoundsAndPieces:
    def test_a_hyphenated_or_underscored_compound_is_replaced(self):
        replacements = {"Quillmark": "[[CLIENT_1]]"}
        out = substitute("the Quillmark-owned portal and quillmark_sow_v3.docx", replacements)
        assert out == "the [[CLIENT_1]]-owned portal and [[CLIENT_1]]_sow_v3.docx"

    def test_the_residue_check_sees_a_compound(self):
        assert find_residue("a Quillmark-led rollout", [Entity("Quillmark", "client", "ner")])

    def test_an_address_is_kept_whole(self):
        registry = EntityRegistry()
        expanded = registry.register([Entity("14 Larkspur Lane, Fernhollow", "address", "ner")])
        assert [e.text for e in expanded] == ["14 Larkspur Lane, Fernhollow"]

    def test_an_ordinary_word_in_a_name_is_not_a_short_form(self):
        registry = EntityRegistry()
        expanded = {e.text for e in registry.register([Entity("Meridel Health", "client", "ner")])}
        assert "Meridel" in expanded
        assert "Health" not in expanded


class TestHubSpotRecordIds:
    """Ruled 2026-09-14: record IDs are confidential, amounts are not."""

    @staticmethod
    def found(text):
        from sanitize import patterns

        return {entity.text for entity in patterns.detect(text)}

    def test_field_names_and_id_words_mark_a_record_id(self):
        for text, literal in [
            ("hs_object_id: 88123", "88123"),
            ('{"hs_object_id":88123,"email":"x"}', "88123"),
            ("the contact ID 5512345 is a duplicate", "5512345"),
            ("deal id is 99812", "99812"),
            ("objectId=4471", "4471"),
            ("company record id 3320", "3320"),
        ]:
            assert literal in self.found(text), text

    def test_the_numbers_inside_a_hubspot_address_are_caught(self):
        found = self.found("see app.hubspot.com/contacts/48291034/record/0-1/88123 for it")
        assert {"48291034", "88123"} <= found

    def test_years_and_amounts_stay_visible(self):
        for text in ("the deal 2026 renewal", "Contact 2026 plan", "AED 84,500 per deal",
                     "Q4 2026 company offsite"):
            assert self.found(text) == set(), text
