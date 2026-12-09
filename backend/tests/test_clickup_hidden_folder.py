"""ClickUp's placeholder folder is not a folder (2026-09-21).

A list outside any folder is filed under a placeholder folder literally named
"hidden", flagged `"hidden": true`. The folder name is read as the client key
and printed into every document header, so it came out as "Folder: hidden".
A real-data sanitization run found it: 11 of the 13 surviving "client codes"
were this word.

No network and no database.
"""

from __future__ import annotations

import httpx
import pytest

from clickup.documents import description_document
from clickup.gateway import GatewayClient
from clickup.model import Task, folder_label


class TestFolderLabel:
    @pytest.mark.parametrize("name", ["hidden", "Hidden", " HIDDEN "])
    def test_the_placeholder_name_is_dropped(self, name):
        assert folder_label(name) == ""

    def test_the_hidden_flag_is_enough_on_its_own(self):
        assert folder_label("anything", hidden=True) == ""

    @pytest.mark.parametrize("name", ["VF", "HTP", "BLUESM", "Hiddenite Labs"])
    def test_a_real_folder_keeps_its_name(self, name):
        """Only the exact placeholder goes: a client whose name merely starts
        with the word must never be blanked."""
        assert folder_label(name) == name

    @pytest.mark.parametrize("name", [None, 42, ""])
    def test_a_missing_name_is_empty_not_an_error(self, name):
        assert folder_label(name) == ""


def raw_task(folder):
    return {
        "id": "abc123",
        "name": "A finished task",
        "status": {"status": "Closed", "type": "closed"},
        "list": {"id": "li1", "name": "HTP Task List"},
        "space": {"id": "sp1"},
        "folder": folder,
        "text_content": "A description long enough to become a document.",
    }


class TestTaskParse:
    def test_a_folderless_list_has_no_folder_name(self):
        task = Task.parse(raw_task({"id": "fo9", "name": "hidden", "hidden": True}))
        assert task is not None and task.folder_name == ""

    def test_a_real_folder_is_kept(self):
        task = Task.parse(raw_task({"id": "fo1", "name": "VF", "hidden": False}))
        assert task is not None and task.folder_name == "VF"


class TestTheHeader:
    def test_no_folder_line_is_written_for_the_placeholder(self):
        task = Task.parse(raw_task({"id": "fo9", "name": "hidden", "hidden": True}))
        doc = description_document(task)
        assert doc is not None
        assert "Folder:" not in doc.markdown
        assert "hidden" not in doc.markdown.lower()

    def test_a_real_folder_line_is_still_written(self):
        """The client key is the most useful identifier in the workspace."""
        task = Task.parse(raw_task({"id": "fo1", "name": "VF"}))
        doc = description_document(task)
        assert doc is not None and "Folder: VF" in doc.markdown


class TestTheGatewayLookup:
    def test_the_name_table_drops_the_placeholder(self):
        def handler(request):
            path = request.url.path
            if path == "/api/spaces":
                return httpx.Response(200, json={"items": [{"id": "sp1"}]})
            if path == "/api/folders":
                return httpx.Response(200, json={"items": [
                    {"id": "fo1", "name": "VF"},
                    {"id": "fo9", "name": "hidden", "hidden": True},
                ]})
            if path == "/api/lists":
                return httpx.Response(200, json={"items": []})
            return httpx.Response(404)

        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://gw.invalid")
        with GatewayClient(key="vault_test", client=http) as c:
            c._load_names()
            assert c._folder_names == {"fo1": "VF", "fo9": ""}
