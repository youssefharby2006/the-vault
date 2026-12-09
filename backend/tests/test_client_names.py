"""The client-name list catches what no language model can see.

A client named like a tool ("Gong") or in ordinary words ("Pipeline") was the
one leak two red teams found that no rule could close. No GLiNER weights: the
encoder is a stub that finds nothing, so every catch here is the list's.
"""

from __future__ import annotations

import os
import time

from LLM.model import GenerationRequest, GenerationResponse, Message
from LLM.sanitizing_server import CombinedDetector, SanitizingServer
from sanitize.client_names import SOURCE, ClientNames
from sanitize.model import Entity
from sanitize.registry import EntityRegistry


class FindsNothing:
    def detect(self, text):
        return []


class Recorder:
    def __init__(self):
        self.sent = ""

    def generate(self, request):
        self.sent = "\n".join(m.content for m in request.messages if m.role != "system")
        return GenerationResponse(text=self.sent, model="fake", input_tokens=0,
                                  output_tokens=0, finish_reason="stop")

    def stream(self, request):
        yield self.generate(request).text

    def health(self):
        return True


def names_file(tmp_path, *lines):
    path = tmp_path / "client_names.txt"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def through_gate(names, text):
    inner = Recorder()
    server = SanitizingServer(inner, CombinedDetector(names, FindsNothing()))
    answer = server.generate(GenerationRequest([Message("user", text)]))
    return inner.sent, answer.text


class TestTheList:
    def test_comments_and_blank_lines_are_ignored(self, tmp_path):
        names = ClientNames(str(names_file(tmp_path, "# a comment", "", "Gong", "  Breeze  ")))
        assert names.count == 2

    def test_no_file_configured_means_an_empty_list(self):
        names = ClientNames(None)
        assert not names.configured and names.count == 0
        assert names.detect("Gong is the client") == []

    def test_a_missing_file_means_an_empty_list_not_a_crash(self, tmp_path):
        names = ClientNames(str(tmp_path / "nope.txt"))
        assert names.configured and names.count == 0

    def test_an_edited_file_is_re_read_without_a_restart(self, tmp_path):
        path = names_file(tmp_path, "Gong")
        names = ClientNames(str(path))
        assert [e.text for e in names.detect("Breeze asked")] == []

        path.write_text("Gong\nBreeze", encoding="utf-8")
        later = time.time() + 5
        os.utime(path, (later, later))

        assert [e.text for e in names.detect("Breeze asked")] == ["Breeze"]


class TestWhatItCatches:
    def test_a_client_named_like_a_tool_is_replaced(self, tmp_path):
        names = ClientNames(str(names_file(tmp_path, "Gong", "Breeze")))
        sent, answer = through_gate(names, "Gong is the client. Our client Breeze wants a form.")
        assert "Gong" not in sent and "Breeze" not in sent
        assert answer == "Gong is the client. Our client Breeze wants a form."

    def test_an_ordinary_word_client_is_only_found_as_written(self, tmp_path):
        """"the deal pipeline" alone does not name the client."""
        names = ClientNames(str(names_file(tmp_path, "Pipeline")))
        sent, _ = through_gate(names, "Rebuild the deal pipeline in HubSpot.")
        assert sent == "Rebuild the deal pipeline in HubSpot."

    def test_once_found_every_spelling_in_that_prompt_is_replaced(self, tmp_path):
        """The gate's substitution ignores case, so the client's name goes
        everywhere in a prompt that names it. Over-redaction, the safe way.

        Restore gives each placeholder one spelling, the client's, so the
        ordinary word comes back capitalised ("the deal Pipeline"): a wording
        change in prompts that name the client, never a leak."""
        names = ClientNames(str(names_file(tmp_path, "Pipeline")))
        text = "Pipeline wants us to rebuild the deal pipeline."
        sent, answer = through_gate(names, text)
        assert "ipeline" not in sent
        assert answer.lower() == text.lower()

    def test_any_other_name_matches_in_any_case(self, tmp_path):
        names = ClientNames(str(names_file(tmp_path, "Veltrano Dental")))
        sent, _ = through_gate(names, "VELTRANO DENTAL and veltrano dental both renewed.")
        assert "veltrano" not in sent.lower()

    def test_the_longest_listed_name_wins(self, tmp_path):
        names = ClientNames(str(names_file(tmp_path, "Pipeline", "Pipeline Holdings FZ-LLC")))
        found = {e.text for e in names.detect("Signed by Pipeline Holdings FZ-LLC today.")}
        assert "Pipeline Holdings FZ-LLC" in found

    def test_a_listed_name_is_never_split_into_pieces(self):
        registry = EntityRegistry()
        expanded = registry.register([Entity("Capital Ventures", "client", SOURCE)])
        assert [e.text for e in expanded] == ["Capital Ventures"]

    def test_a_listed_name_is_kept_whole_even_when_the_encoder_found_it(self, tmp_path):
        names = ClientNames(str(names_file(tmp_path, "Capital Ventures")))

        class FindsItToo:
            def detect(self, text):
                return [Entity("Capital Ventures", "client", "ner")]

        found = CombinedDetector(names, FindsItToo()).detect("Capital Ventures signed.")
        assert [e.source for e in found] == [SOURCE]
