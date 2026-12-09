"""Provision or exercise the sanitizer cache without processing client data.

Run provisioning before activation; run verification offline on every API start.
HF_HOME is supplied by the deployment script or systemd environment.
"""
from __future__ import annotations

import argparse
import os


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    if not os.environ.get("HF_HOME"):
        raise RuntimeError("HF_HOME must name the persistent sanitizer cache")
    os.environ["HF_HUB_OFFLINE"] = "0" if args.download else "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    # Import only after setting offline policy: the hub reads it at import.
    from sanitize.ner_detector import DEFAULT_MODEL, NerDetector, encoder_available
    if args.download:
        from huggingface_hub import snapshot_download
        snapshot_download(DEFAULT_MODEL)
        # GLiNER may resolve a separate encoder/tokenizer repository as well.
        NerDetector().detect("Contact Jane Smith at jane@example.com.")
        print("Sanitizer weights cached; offline verification follows.")
        return
    if not encoder_available():
        raise RuntimeError("Sanitizer dependencies or cached model are missing")
    # Exercise an actual inference, not only the existence of a cache directory.
    NerDetector().detect("Contact Jane Smith at jane@example.com.")
    print("Sanitizer loaded and inference completed offline.")


if __name__ == "__main__":
    main()
