"""Document metadata reaching chunk rows, and what a document is (2026-09-16).

Two changes that travel together. `_task_scope`'s keys and every
`clickup_field_*` were written into the inventory and stopped there, so nothing
could filter a search by task, client or Skill Tier. And a Templates task
retrieves and cites exactly like delivered client work once it is chunked,
which the ingestion guide asks us to prevent by labelling it.

The third class is the one that matters most: `embed_chunk_file` is shared with
the corpus refresh and with external document ingestion, and neither may change
behaviour because of this.

No network and no database.
"""

from __future__ import annotations

import json

import pytest

from clickup import config
from clickup.documents import _sensitivity, _task_scope
from clickup.model import Task
from ingestion_pipeline import embed


def task(*, space_id: str = "54026090", **over) -> Task:
    fields = dict(
        id="abc123",
        name="A finished task",
        url="https://app.clickup.com/t/abc123",
        status="Closed",
        status_type="closed",
        list_id="900",
        list_name="Work Orders",
        space_id=space_id,
        folder_name="VF",
        date_updated=1789353122717,
        description="A description.",
    )
    fields.update(over)
    return Task(**fields)


class TestWhatADocumentIs:
    def test_a_templates_task_is_boilerplate(self):
        assert _sensitivity(task(space_id="60294245")) == "boilerplate"

    @pytest.mark.parametrize(
        "space_id",
        ["54026090", "90114062597", "90113837328"],
    )
    def test_delivered_work_keeps_the_configured_sensitivity(self, space_id):
        assert _sensitivity(task(space_id=space_id)) == config.SENSITIVITY

    def test_the_private_space_is_restricted(self):
        """Scitecs Operations: in the ingest column, handled with care (2026-09-22)."""
        assert _sensitivity(task(space_id="90113843989")) == "restricted"

    def test_the_key_is_in_the_document_scope(self):
        scope = _task_scope(task(space_id="60294245"), "")
        assert scope["clickup_sensitivity"] == "boilerplate"

    def test_a_task_with_no_space_is_ordinary_work(self):
        """Judged rather than raising, like the space block."""
        from types import SimpleNamespace

        assert _sensitivity(SimpleNamespace(list_id="900")) == config.SENSITIVITY

    def test_labelling_can_be_switched_off(self, monkeypatch):
        monkeypatch.setattr(config, "TEMPLATE_SPACE_IDS", frozenset())
        assert _sensitivity(task(space_id="60294245")) == config.SENSITIVITY


def chunk_file_with(tmp_path, chunks):
    path = tmp_path / "doc-chunks.txt"
    path.write_text(json.dumps(chunks), encoding="utf-8")
    return path


class TestMetadataReachesTheChunks:
    """`embed_chunk_file` is patched at the embedding call so no Ollama is
    needed; everything else is the real function."""

    @pytest.fixture(autouse=True)
    def _no_ollama(self, monkeypatch):
        monkeypatch.setattr(embed, "embed_text", lambda text: [0.0, 0.0])
        monkeypatch.setattr(
            embed, "parse_chunk_file",
            lambda path, collection=None: [
                {"content": "one", "metadata": {"chunk_kind": "prose"}},
                {"content": "two"},
            ],
        )

    def _run(self, tmp_path, **kwargs):
        out = embed.embed_chunk_file(
            tmp_path / "doc-chunks.txt", output_dir=tmp_path / "out", **kwargs
        )
        assert out is not None
        return json.loads(out.read_text(encoding="utf-8"))

    def test_document_metadata_lands_on_every_chunk(self, tmp_path):
        written = self._run(
            tmp_path,
            metadata={"clickup_task_id": "abc123", "clickup_field_skilltier": "Tier 2"},
        )
        for chunk in written:
            assert chunk["metadata"]["clickup_task_id"] == "abc123"
            assert chunk["metadata"]["clickup_field_skilltier"] == "Tier 2"

    def test_the_chunkers_own_keys_win_a_collision(self, tmp_path):
        """Document metadata describes the document; a chunk key describes the
        chunk, and must never be overwritten by it."""
        written = self._run(tmp_path, metadata={"chunk_kind": "WRONG"})
        assert written[0]["metadata"]["chunk_kind"] == "prose"
        assert written[1]["metadata"]["chunk_kind"] == "WRONG", "absent, so it is set"

    def test_title_still_works_alongside(self, tmp_path):
        written = self._run(tmp_path, title="A Title", metadata={"k": "v"})
        assert written[0]["metadata"]["title"] == "A Title"
        assert written[0]["metadata"]["k"] == "v"


class TestTheSharedPathIsUnchanged:
    """The corpus refresh (refresh/sweep.py) and external document ingestion
    (ingestion_pipeline/service.py) call this without `metadata`. With it unset
    the new branch must not run at all, so their chunks are what they were."""

    @pytest.fixture(autouse=True)
    def _no_ollama(self, monkeypatch):
        monkeypatch.setattr(embed, "embed_text", lambda text: [0.0, 0.0])
        monkeypatch.setattr(
            embed, "parse_chunk_file",
            lambda path, collection=None: [{"content": "one"}],
        )

    def test_without_metadata_nothing_is_added(self, tmp_path):
        out = embed.embed_chunk_file(
            tmp_path / "doc-chunks.txt", output_dir=tmp_path / "out", title="T"
        )
        written = json.loads(out.read_text(encoding="utf-8"))
        assert written[0]["metadata"] == {"title": "T"}, "external chunks unchanged"

    def test_an_empty_metadata_dict_is_also_a_no_op(self, tmp_path):
        out = embed.embed_chunk_file(
            tmp_path / "doc-chunks.txt", output_dir=tmp_path / "out", metadata={}
        )
        written = json.loads(out.read_text(encoding="utf-8"))
        assert "metadata" not in written[0] or written[0]["metadata"] == {}
