"""The encoder detector's own logic, without the encoder.

Everything here is the part that decides what a predicted span becomes: which
kind it maps to, whether it is public technology that must survive, and how
text is cut into windows. The model itself is measured by
`bench/detector_recall.py`, because recall against planted names is the only
thing worth knowing about it and a unit test cannot say anything useful there.

Nothing here loads weights or reaches the network.
"""

from __future__ import annotations

import unittest

from sanitize.model import Entity
from sanitize.ner_detector import (
    LABELS,
    PUBLIC_TECHNOLOGY,
    NerDetector,
    NerSettings,
    _entity,
    _windows,
)


def span(text: str, label: str = "company") -> dict:
    return {"text": text, "label": label, "score": 0.9}


class WhatASpanBecomes(unittest.TestCase):
    def test_a_company_becomes_a_client(self):
        found = _entity(span("Northwind Traders LLC"))

        self.assertIsInstance(found, Entity)
        self.assertEqual("client", found.kind)
        self.assertEqual("ner", found.source)

    def test_every_label_maps_to_a_kind_the_registry_knows(self):
        from sanitize.model import KIND_PREFIXES

        for label, kind in LABELS.items():
            with self.subTest(label):
                self.assertIn(kind, KIND_PREFIXES)

    def test_an_unknown_label_still_produces_an_entity(self):
        """A model that returns something off-list is a model that found a
        name. Redacting it under a generic kind is the safe direction."""
        found = _entity(span("Contoso Holdings", label="invented"))

        self.assertIsNotNone(found)
        self.assertEqual("brand", found.kind)


class PublicTechnologySurvives(unittest.TestCase):
    """A sanitized document that says [[BRAND_4]] where it said HubSpot has
    lost the word the research needs."""

    def test_a_listed_platform_is_not_an_entity(self):
        for name in ("HubSpot", "hubspot", "  Salesforce  "):
            with self.subTest(name):
                self.assertIsNone(_entity(span(name)))

    def test_the_list_is_matched_case_insensitively(self):
        self.assertIsNone(_entity(span("AWS")))
        self.assertIsNone(_entity(span("aws")))

    def test_a_client_that_merely_contains_a_platform_name_is_not_spared(self):
        """Substring matching here would be a leak: a client called
        "Slack Retail Group" is still a client."""
        found = _entity(span("Slack Retail Group"))

        self.assertIsNotNone(found)

    def test_the_list_is_lowercase_so_lookups_work(self):
        for name in PUBLIC_TECHNOLOGY:
            with self.subTest(name):
                self.assertEqual(name, name.lower())


class Noise(unittest.TestCase):
    def test_a_single_character_is_dropped(self):
        self.assertIsNone(_entity(span("A")))

    def test_punctuation_only_is_dropped(self):
        self.assertIsNone(_entity(span("--")))

    def test_an_empty_span_is_dropped(self):
        self.assertIsNone(_entity(span("   ")))


class Windows(unittest.TestCase):
    def test_short_text_is_one_window(self):
        self.assertEqual(["short"], _windows("short", 100, 10))

    def test_long_text_is_split_with_overlap(self):
        # Varied characters, so "overlaps" is a real claim rather than a
        # tautology about a string of one repeated letter.
        text = "".join(chr(97 + index % 26) for index in range(250))
        windows = _windows(text, 100, 20)

        self.assertGreater(len(windows), 2)
        # The last window reaches the end, so no tail is dropped.
        self.assertTrue(text.endswith(windows[-1]))
        # Consecutive windows overlap, so nothing falls between two of them.
        for first, second in zip(windows, windows[1:]):
            self.assertTrue(first.endswith(second[:20]))

    def test_a_name_on_a_boundary_survives_whole_in_one_window(self):
        """The reason overlap exists. Without it, a name split across the cut
        is invisible to both windows."""
        text = "a" * 95 + "Northwind Traders" + "b" * 95
        windows = _windows(text, 100, 40)

        self.assertTrue(
            any("Northwind Traders" in window for window in windows),
            "no window contains the whole name",
        )


class Configuration(unittest.TestCase):
    def test_the_threshold_errs_toward_redacting(self):
        """For a gate whose failure mode is a leak, low is the safe direction:
        a spurious placeholder is an inconvenience, a miss is a leak."""
        self.assertLess(NerSettings().threshold, 0.5)

    def test_the_window_is_far_shorter_than_the_generative_one(self):
        """An encoder has a few hundred tokens of context and truncates past
        it silently, which would be a leak rather than an error."""
        from sanitize.detector import CHUNK_CHARS

        self.assertLess(NerSettings().window_chars, CHUNK_CHARS)

    def test_building_one_loads_nothing(self):
        """A process that never sanitizes never pays for the weights."""
        detector = NerDetector()

        self.assertIsNone(detector._model)

    def test_both_detectors_satisfy_the_one_interface(self):
        """The seam, checked from both sides. If these drift apart, swapping
        the middle layer stops being a configuration change."""
        from sanitize.detector import SemanticDetector
        from sanitize.interface import Detector

        encoder: Detector = NerDetector()
        generative: Detector = SemanticDetector(model_server=None)

        for detector in (encoder, generative):
            with self.subTest(type(detector).__name__):
                self.assertTrue(callable(detector.detect))

    def test_empty_text_is_answered_without_loading_anything(self):
        detector = NerDetector()

        self.assertEqual([], detector.detect("   "))
        self.assertIsNone(detector._model)


class WhichDetectorRuns(unittest.TestCase):
    """The switch that decides what guards the gate.

    Worth testing because the failure mode is silent: a deployment that thinks
    it is running the encoder and is quietly running the slow path looks
    identical from the outside until somebody times a review.
    """

    def choose(self, setting: str):
        from unittest.mock import patch

        import sanitize.service as service

        with patch.object(service, "SANITIZER_DETECTOR", setting):
            return service.default_detector(model_server=None)

    def test_generative_is_explicit_and_loads_nothing(self):
        from sanitize.detector import SemanticDetector

        self.assertIsInstance(self.choose("generative"), SemanticDetector)

    def test_encoder_is_explicit_and_does_not_ask_whether_it_is_available(self):
        """A deployment that has decided should fail rather than quietly run
        the slow path."""
        from unittest.mock import patch

        with patch(
            "sanitize.service.encoder_available", side_effect=AssertionError
        ):
            self.assertIsInstance(self.choose("encoder"), NerDetector)

    def test_auto_takes_the_encoder_when_the_weights_are_there(self):
        from unittest.mock import patch

        with patch("sanitize.service.encoder_available", return_value=True):
            self.assertIsInstance(self.choose("auto"), NerDetector)

    def test_auto_falls_back_when_they_are_not(self):
        from unittest.mock import patch

        from sanitize.detector import SemanticDetector

        with patch("sanitize.service.encoder_available", return_value=False):
            self.assertIsInstance(self.choose("auto"), SemanticDetector)

    def test_an_unrecognised_setting_is_treated_as_auto(self):
        """Not as "encoder". A typo must not turn the gate into something that
        fails when the weights are missing."""
        from unittest.mock import patch

        from sanitize.detector import SemanticDetector

        with patch("sanitize.service.encoder_available", return_value=False):
            self.assertIsInstance(self.choose("nonsense"), SemanticDetector)

    def test_the_weights_are_loaded_once_for_the_whole_process(self):
        """SanitizationService is constructed per request in five places.
        Loading the model in each would be seconds of CPU per request."""
        from sanitize import ner_detector

        sentinel = object()
        ner_detector._LOADED[ner_detector.DEFAULT_MODEL] = sentinel
        self.addCleanup(ner_detector._LOADED.pop, ner_detector.DEFAULT_MODEL, None)

        self.assertIs(sentinel, NerDetector()._load())


if __name__ == "__main__":
    unittest.main()
