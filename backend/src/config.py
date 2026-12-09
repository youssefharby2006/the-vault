import os
from dataclasses import dataclass
from ipaddress import ip_address


@dataclass(frozen=True)
class MetricsSettings:
    enabled: bool
    host: str
    port: int

    @classmethod
    def from_env(cls):
        enabled = os.environ.get("METRICS_ENABLED", "true").lower()
        if enabled not in {"true", "false", "1", "0"}:
            raise ValueError("METRICS_ENABLED must be true or false")
        host = os.environ.get("METRICS_HOST", "127.0.0.1")
        port = int(os.environ.get("METRICS_PORT", "9101"))
        if not ip_address(host).is_loopback:
            raise ValueError("METRICS_HOST must be a literal loopback address")
        if not 1 <= port <= 65535:
            raise ValueError("METRICS_PORT must be between 1 and 65535")
        return cls(enabled in {"true", "1"}, host, port)


# Windows resolves the bare name through PATHEXT, so this finds claude.cmd or
# claude.exe depending on how Claude Code was installed. Naming one extension
# outright breaks on machines that have the other.
CLAUDE_COMMAND = os.environ.get("CLAUDE_COMMAND", "claude")

GENERATION_MODEL = os.environ.get("GENERATION_MODEL", "qwen3:8b")
# Claude by default, everywhere that writes text.
#
# This is a deliberate departure from the PRD's NFR-1, which requires the
# internal answer path to be fully on-premise. Local generation on the target
# hardware is tens of seconds to minutes for a single answer, and the team's
# decision is that a usable product through Claude beats an unusable one on
# the machine. It needs a PRD amendment, not just this line.
#
# Two things do NOT follow this setting, on purpose:
#
#   the sanitizer      SANITIZER_MODEL stays local, because sending raw client
#                      material to a hosted model to have it sanitized is
#                      circular. See SanitizationService.
#   the embedder       EMBEDDING_MODEL stays local for the same reason: it
#                      reads the corpus.
#
# Set GENERATION_BACKEND=ollama to put everything back on the machine.
GENERATION_BACKEND = os.environ.get("GENERATION_BACKEND", "claude").lower()
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "qwen3-embedding:4b")
EMBEDDING_STORAGE_DIMENSION = int(
    os.environ.get("EMBEDDING_STORAGE_DIMENSION", "2560")
)
SANITIZER_MODEL = os.environ.get("SANITIZER_MODEL", "qwen3:8b")

# Which detector finds the names, in the middle layer of the sanitization gate.
#
#   auto        the encoder when its weights are on the machine, the
#               generative model when they are not. The default.
#   encoder     the encoder, or fail. For a deployment that has decided.
#   generative  SANITIZER_MODEL through Ollama. What ran before ADR-004, and
#               what the tests use, so a unit test does not depend on half a
#               gigabyte of weights being present.
#
# Measured, not assumed: on a three-window document the encoder caught every
# planted name in 12.4s and kept every public technology name, against 291.1s
# and one lost name for qwen3:8b. See bench/detector_recall.py and ADR-004.
SANITIZER_DETECTOR = os.environ.get("SANITIZER_DETECTOR", "auto").lower()

# Which backend writes the final review, separately from the one that answers
# questions.
#
# They are split because the two have different constraints. An answer is the
# on-premise path and stays local. The review's last stage only arranges
# findings that Claude already produced, over text that is already sanitized,
# and on a CPU-bound Ollama it measured 183s against 19s through Claude.
#
# Defaults to GENERATION_BACKEND, so nothing moves unless it is asked for, and
# /ask is unaffected either way.
REVIEW_GENERATION_BACKEND = os.environ.get(
    "REVIEW_GENERATION_BACKEND", GENERATION_BACKEND
).lower()
REVIEW_GENERATION_MODEL = os.environ.get(
    "REVIEW_GENERATION_MODEL", GENERATION_MODEL
)
# Which backend writes the proposal, independently of the reviewer.
#
# Not chained to REVIEW_GENERATION_BACKEND on purpose. They are not the same
# workload: a review's final stage arranges findings that already exist, while
# a proposal writes a dozen sections from nothing. The likely end state is
# review local and proposal through Claude, and chaining the settings would
# make that combination impossible to express.
#
# Both default to GENERATION_BACKEND, so the two document-writing paths start
# on the same backend and nothing moves unless it is asked for.
PROPOSAL_GENERATION_BACKEND = os.environ.get(
    "PROPOSAL_GENERATION_BACKEND", GENERATION_BACKEND
).lower()
PROPOSAL_GENERATION_MODEL = os.environ.get(
    "PROPOSAL_GENERATION_MODEL", GENERATION_MODEL
)

CLAUDE_TIMEOUT_SECONDS = 600

# ---------------------------------------------------------------- /review
# Safety limits, not workflow assumptions. The reviewer takes an arbitrary
# list of documents; these exist so a hostile or accidental upload cannot
# exhaust the machine, and every one of them is a ceiling rather than an
# expectation about how many files a real review has.
REVIEW_MAX_FILES = int(os.environ.get("REVIEW_MAX_FILES", "50"))
REVIEW_MAX_FILE_BYTES = int(
    os.environ.get("REVIEW_MAX_FILE_BYTES", str(25 * 1024 * 1024))
)
REVIEW_MAX_TOTAL_BYTES = int(
    os.environ.get("REVIEW_MAX_TOTAL_BYTES", str(100 * 1024 * 1024))
)
REVIEW_MAX_ARCHIVE_ENTRIES = int(
    os.environ.get("REVIEW_MAX_ARCHIVE_ENTRIES", "200")
)
# A zip bomb is small on disk and enormous once expanded, so the guard has to
# be on the ratio as well as on the totals above.
REVIEW_MAX_ARCHIVE_RATIO = int(
    os.environ.get("REVIEW_MAX_ARCHIVE_RATIO", "100")
)

CLAUDE_MAX_CONCURRENCY = int(os.environ.get("CLAUDE_MAX_CONCURRENCY", "3"))

CLAUDE_RETRY_COUNT = 1

# ---------------------------------------------------------- the backup model
# When a Claude call fails, the same prompt goes to Gemini (claude/fallback.py).
# Claude is still tried first on every call; this only decides what answers
# when Claude cannot. An empty key means no backup, and every Claude failure
# surfaces exactly as it did before.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
# gemini-2.5-flash is listed by the API but answered 404 on the team's free key
# on 2026-09-15; gemini-3.5-flash answered in about 1.5s.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash").strip()
# The free tier's allowance is per Google Cloud project, not per key. Match the
# number AI Studio's rate-limit page shows for GEMINI_MODEL.
GEMINI_REQUESTS_PER_MINUTE = int(os.environ.get("GEMINI_REQUESTS_PER_MINUTE", "10"))
GEMINI_MAX_CONCURRENCY = int(os.environ.get("GEMINI_MAX_CONCURRENCY", "2"))
GEMINI_TIMEOUT_SECONDS = float(os.environ.get("GEMINI_TIMEOUT_SECONDS", "300"))
