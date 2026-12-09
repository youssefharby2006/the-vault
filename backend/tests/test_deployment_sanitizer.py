"""Provisioning must run inference, and startup must refuse a missing cache."""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deployment import sanitizer
from sanitize import ner_detector


def test_offline_startup_refuses_missing_weights(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("HF_HUB_DISABLE_TELEMETRY", "1")
    monkeypatch.setattr(sys, "argv", ["sanitizer"])
    monkeypatch.setattr(ner_detector, "encoder_available", lambda: False)
    with pytest.raises(RuntimeError, match="missing"):
        sanitizer.main()
    import os
    assert os.environ["HF_HUB_OFFLINE"] == "1"


def test_cached_startup_performs_inference(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("HF_HUB_DISABLE_TELEMETRY", "1")
    monkeypatch.setattr(sys, "argv", ["sanitizer"])
    monkeypatch.setattr(ner_detector, "encoder_available", lambda: True)
    detector = Mock()
    monkeypatch.setattr(ner_detector, "NerDetector", lambda: detector)
    sanitizer.main()
    detector.detect.assert_called_once()


def test_download_resolves_inference_dependencies_before_offline_verification(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("HF_HUB_DISABLE_TELEMETRY", "1")
    monkeypatch.setattr(sys, "argv", ["sanitizer", "--download"])
    snapshot = Mock()
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=snapshot))
    detector = Mock()
    monkeypatch.setattr(ner_detector, "NerDetector", lambda: detector)
    sanitizer.main()
    snapshot.assert_called_once_with(ner_detector.DEFAULT_MODEL)
    detector.detect.assert_called_once()
