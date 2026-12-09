"""What may enter the corpus.

The rule: the Vault indexes text a source published, never text a model
produced. A generated proposal is the case that prompted this, but the reason
is older. Index a model's output and a later answer cites it, and a third cites
that; every claim still carries a citation and none of them mean anything any
more.

The guard is at the ingestion boundary rather than inside the proposal builder,
because a rule enforced in the feature that exists today is bypassed by the
feature written next year. Nothing can currently reach it with anything but
FETCHED, which is the point: the contribution path in P0 gets built against a
refusal that already exists.

Nothing here touches the database, the network or the filesystem.
"""

from __future__ import annotations

import unittest

from ingestion_pipeline import service
from ingestion_pipeline.document import ExternalDocument
from ingestion_pipeline.provenance import (
    FETCHED,
    GENERATED,
    NotIndexable,
    UNDECLARED,
    admit,
)

URL = "https://knowledge.hubspot.com/workflows/create-workflows"


class WhatGetsIn(unittest.TestCase):
    def test_a_fetched_page_is_admitted(self):
        self.assertIsNone(admit(FETCHED, key="k"))

    def test_generated_text_is_refused(self):
        with self.assertRaises(NotIndexable):
            admit(GENERATED, key="k")

    def test_silence_is_refused(self):
        """The default is the refusing value. A path that never considered
        provenance is exactly the path not to trust with it."""
        with self.assertRaises(NotIndexable):
            admit(UNDECLARED, key="k")

        with self.assertRaises(NotIndexable):
            admit("", key="k")

    def test_an_unrecognised_value_is_refused_rather_than_guessed_at(self):
        with self.assertRaises(NotIndexable):
            admit("probably-fine", key="k")

    def test_the_refusal_says_what_the_rule_is(self):
        with self.assertRaises(NotIndexable) as caught:
            admit(GENERATED, key="k")

        self.assertIn("not text a model produced", str(caught.exception))


class TheBoundary(unittest.TestCase):
    """The check has to be at the door, not inside the room."""

    def setUp(self):
        self.ran: list[str] = []
        self.original = service._run_stages
        service._run_stages = lambda document, dsn: self.ran.append(document.key)
        self.addCleanup(setattr, service, "_run_stages", self.original)

    def test_an_undeclared_document_never_reaches_the_pipeline(self):
        document = ExternalDocument(url=URL, title="Workflows")

        with self.assertRaises(NotIndexable):
            service._ingest_document(document, "postgresql://unused")

        self.assertEqual([], self.ran, "nothing should have been fetched")

    def test_the_refusal_is_not_swallowed_by_the_failure_barrier(self):
        """_ingest_document absorbs a document that fails, because one bad URL
        must not end a request. A document that is not allowed in is a
        different thing: the caller asked for something the rule forbids, and
        returning zero would leave them believing the index holds it."""
        with self.assertRaises(NotIndexable):
            service._ingest_document(
                ExternalDocument(url=URL, title="", provenance=GENERATED),
                "postgresql://unused",
            )

    def test_a_declared_page_passes_through(self):
        service._ingest_document(
            ExternalDocument(url=URL, title="", provenance=FETCHED),
            "postgresql://unused",
        )

        self.assertEqual(1, len(self.ran))


class WhatTheRealCallersDeclare(unittest.TestCase):
    """The two paths that exist today, checked at their construction sites."""

    def test_evidence_kept_from_a_review_is_a_fetched_page(self):
        from claude.model import ReviewedExternalEvidence
        from ingestion_pipeline.document import group_reviews

        [document] = group_reviews(
            [
                ReviewedExternalEvidence(
                    url=URL,
                    title="Workflows",
                    relevant_evidence="Workflows are built per portal.",
                )
            ]
        )

        self.assertEqual(FETCHED, document.provenance)

    def test_the_default_is_the_refusing_one(self):
        self.assertEqual(UNDECLARED, ExternalDocument(url=URL, title="").provenance)


if __name__ == "__main__":
    unittest.main()
