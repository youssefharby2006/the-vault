"""Which backend each part of the system generates with.

Three separate decisions live in config, and mixing them up has consequences
that no other test would catch:

  * the answer path must stay local, because that is the on-premise requirement
  * the reviewer's final write-up may leave the machine, because by then the
    text is sanitized and Claude wrote the findings being arranged
  * the sanitizer must NEVER leave the machine, because it is the one component
    that reads raw client material

The third is the one worth a test. Handing the sanitizer a hosted backend would
send the client's real names to the exact place the sanitizer exists to protect
them from, and it would look like it was working.
"""

import importlib
import os
import unittest
from unittest import mock

import config


def reloaded(**env):
    """Re-read config under a given environment."""
    with mock.patch.dict(os.environ, env, clear=False):
        for key in (
            "GENERATION_BACKEND",
            "GENERATION_MODEL",
            "REVIEW_GENERATION_BACKEND",
            "REVIEW_GENERATION_MODEL",
            "SANITIZER_MODEL",
        ):
            if key not in env:
                os.environ.pop(key, None)
        return importlib.reload(config)


class BackendConfigTests(unittest.TestCase):
    def tearDown(self):
        # Leave the module as the rest of the suite expects to find it.
        importlib.reload(config)

    def test_review_follows_the_answer_backend_by_default(self):
        settings = reloaded()
        self.assertEqual(
            settings.REVIEW_GENERATION_BACKEND, settings.GENERATION_BACKEND
        )
        self.assertEqual(
            settings.REVIEW_GENERATION_MODEL, settings.GENERATION_MODEL
        )

    def test_the_review_backend_can_move_without_moving_the_answer_path(self):
        settings = reloaded(
            GENERATION_BACKEND="ollama",
            REVIEW_GENERATION_BACKEND="claude",
        )
        # The whole point of the split: one moves, the other does not.
        self.assertEqual(settings.GENERATION_BACKEND, "ollama")
        self.assertEqual(settings.REVIEW_GENERATION_BACKEND, "claude")

    def test_setting_the_shared_backend_still_moves_both(self):
        settings = reloaded(GENERATION_BACKEND="claude")
        self.assertEqual(settings.REVIEW_GENERATION_BACKEND, "claude")

    def test_backend_names_are_case_insensitive(self):
        settings = reloaded(REVIEW_GENERATION_BACKEND="Claude")
        self.assertEqual(settings.REVIEW_GENERATION_BACKEND, "claude")

    def test_the_sanitizer_model_is_never_a_hosted_backend(self):
        """SANITIZER_MODEL names an Ollama model, and only ever an Ollama one.

        There is deliberately no SANITIZER_BACKEND. The sanitizer is
        constructed as OllamaServer directly so that no configuration, however
        it is set, can route raw client text to a hosted model.
        """
        settings = reloaded(
            GENERATION_BACKEND="claude",
            REVIEW_GENERATION_BACKEND="claude",
        )
        self.assertFalse(hasattr(settings, "SANITIZER_BACKEND"))
        self.assertIsInstance(settings.SANITIZER_MODEL, str)
        self.assertTrue(settings.SANITIZER_MODEL)


if __name__ == "__main__":
    unittest.main()
