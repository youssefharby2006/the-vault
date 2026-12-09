"""What an upload route reads into memory, and what it writes to the log.

Two rules, both of which the three upload routes broke in the same way.

**The size ceiling has to bound the read, not follow it.** All three did
`await upload.read()` with no argument and checked the length afterwards, so
the ceiling described what would be rejected rather than what would be held.
Starlette spools an UploadFile past 1 MB to a temporary file, so the bytes
reach disk whatever happens; the unbounded read is what pulls every one of
them into memory. The API unit on the VM is capped at 2.5 GB.

**A file name is client data** (FR-30). The log stays on the machine but is
not sanitized, and "Northwind Traders Q3 audit.pdf" in it is the client's name
in it. Type and size say everything an operator needs.

No lifespan: constructing TestClient without `with` skips the startup handler,
so no model loads and no graph builds. The routes under test run before any of
that would matter.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi.testclient import TestClient

import api
from auth import config as auth_config

CLIENT_NAME = "Northwind Traders Q3 audit"


@pytest.fixture
def client(monkeypatch):
    # The gate itself is covered in test_api_auth_gate.py. Off here, so these
    # reach the handler.
    monkeypatch.setattr(auth_config, "ENFORCE", False)
    return TestClient(api.app)


class FakeUpload:
    """Enough of Starlette's UploadFile for `_read_within`."""

    def __init__(self, data: bytes):
        self._data = data
        self._at = 0

    async def read(self, size: int = -1) -> bytes:
        if size < 0:
            block, self._at = self._data[self._at:], len(self._data)
            return block
        block = self._data[self._at:self._at + size]
        self._at += len(block)
        return block


class EndlessUpload:
    """A file that never ends, which is what the ceiling exists for."""

    def __init__(self):
        self.given = 0

    async def read(self, size: int = -1) -> bytes:
        assert size > 0, "read() with no bound defeats the ceiling"
        self.given += size
        return b"x" * size


def read_within(payload: bytes, ceiling: int) -> bytes | None:
    return asyncio.run(api._read_within(FakeUpload(payload), ceiling))


class TestTheReadIsBounded:
    def test_a_file_within_the_ceiling_comes_back_whole(self):
        payload = b"x" * 5000

        assert read_within(payload, 10_000) == payload

    def test_a_file_exactly_at_the_ceiling_is_allowed(self):
        """The check is `>`, so the ceiling is a size a caller may send."""
        payload = b"x" * 10_000

        assert read_within(payload, 10_000) == payload

    def test_a_file_past_the_ceiling_is_refused(self):
        assert read_within(b"x" * 10_001, 10_000) is None

    def test_an_empty_file_is_not_an_error(self):
        assert read_within(b"", 10_000) == b""

    def test_it_stops_reading_rather_than_finishing_the_file(self):
        """The whole point. A 2 GB upload must not become 2 GB of memory."""
        upload = EndlessUpload()

        assert asyncio.run(api._read_within(upload, 100_000)) is None
        # A little over the ceiling, not the endless file it was offered.
        assert upload.given <= 100_000 + 2 * 64 * 1024


class TestUploadRefusesAnOversizeFile:
    def test_the_message_and_status_are_unchanged(self, client, monkeypatch):
        monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 1024)

        response = client.post(
            "/api/upload",
            files={"file": ("notes.txt", b"x" * 2048, "text/plain")},
        )

        assert response.status_code == 400
        assert response.json()["error"] == "File exceeds 0 MB limit"

    def test_a_file_within_the_ceiling_is_still_parsed(self, client):
        response = client.post(
            "/api/upload",
            files={"file": ("notes.txt", b"A short report about workflows.", "text/plain")},
        )

        assert response.status_code == 200
        assert response.json()["status"] == "parsed"


class TestTheLogNeverCarriesTheFileName:
    def test_a_parsed_upload_is_logged_by_type_and_size(self, client, caplog):
        with caplog.at_level(logging.INFO):
            response = client.post(
                "/api/upload",
                files={
                    "file": (
                        f"{CLIENT_NAME}.txt",
                        b"A short report about workflows.",
                        "text/plain",
                    )
                },
            )

        assert response.status_code == 200
        assert CLIENT_NAME not in caplog.text
        assert "Parsed upload type=" in caplog.text

    def test_a_file_that_cannot_be_parsed_is_logged_by_extension(
        self, client, caplog, monkeypatch
    ):
        def explode(*_args, **_kwargs):
            raise RuntimeError("the extractor gave up")

        monkeypatch.setattr(api.document_parser, "parse", explode)

        with caplog.at_level(logging.ERROR):
            response = client.post(
                "/api/upload",
                files={"file": (f"{CLIENT_NAME}.txt", b"whatever", "text/plain")},
            )

        assert response.status_code == 422
        assert CLIENT_NAME not in caplog.text
        assert "Failed to parse an uploaded .txt" in caplog.text
