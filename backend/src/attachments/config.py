"""Everything about the attachment route a deployment gets to decide."""

from __future__ import annotations

import os

from config import GENERATION_MODEL


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from None


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


# Whether references are collected by the poll and whether `/attachment`
# answers. Off, the command says so and the poll leaves the table alone.
ENABLED = _flag("ATTACHMENTS_ENABLED", "1")

# Fetching a Google export or a web page: a connect timeout only. The ruling is
# no timeouts on this route, and the read side has none, so a slow, large file
# arrives however long it takes. The connect timeout stays because a host that
# never answers is not a slow file, it is an unreachable one, and without it
# the answer would hang forever on a dead link.
CONNECT_TIMEOUT_SECONDS = float(os.environ.get("ATTACHMENT_CONNECT_TIMEOUT_SECONDS", "30"))

# Ceiling on one fetched attachment, in bytes. 25 MB by default: the file is
# read into memory on the machine that holds the model. A file over it is
# reported as not read, with the reason, in the answer. 0 is no ceiling.
MAX_BYTES = _int("ATTACHMENT_MAX_BYTES", 25 * 1024 * 1024)

# Ceiling on how much of one attachment is read, in characters. The reader
# costs one model call per window of WINDOW_CHARS per question. Measured on
# 2026-09-07 on the Intel development Mac, on the CPU: one to four minutes a
# window. 200,000 characters is 40 windows, about 60 pages of prose, an hour
# or more here and minutes on Apple silicon. A longer document is read up to
# the ceiling and the answer says how much was left unread, so a partial read
# is never mistaken for a whole one. 0 is no ceiling. How many attachments a
# command opens, and how many questions it asks, stay unbounded on purpose.
MAX_CHARS = _int("ATTACHMENT_MAX_CHARS", 200_000)

# The model that reads an opened attachment. Always Ollama, whatever
# GENERATION_BACKEND says: the file is client material and is read on this
# machine. Defaults to the generation model so nothing extra has to be pulled.
READER_MODEL = os.environ.get("ATTACHMENT_READER_MODEL", GENERATION_MODEL).strip()

# An attachment is read in windows so the model sees a whole piece rather than
# a truncated one, with overlap so a passage on a boundary is whole in one of
# the two. Characters, because the tokenizer is the model's. Unlike the
# ceilings above, 0 is not "no limit" here: a window must hold at least one
# character and the overlap must be smaller than the window, or the reader
# advances one character at a time and makes one model call per character.
WINDOW_CHARS = _int("ATTACHMENT_WINDOW_CHARS", 5000)
WINDOW_OVERLAP = _int("ATTACHMENT_WINDOW_OVERLAP", 300)
if WINDOW_CHARS <= 0:
    raise RuntimeError(
        f"ATTACHMENT_WINDOW_CHARS must be a positive number of characters, got {WINDOW_CHARS}"
    )
if not 0 <= WINDOW_OVERLAP < WINDOW_CHARS:
    raise RuntimeError(
        "ATTACHMENT_WINDOW_OVERLAP must be at least 0 and smaller than "
        f"ATTACHMENT_WINDOW_CHARS ({WINDOW_CHARS}), got {WINDOW_OVERLAP}"
    )

# The reader returns quoted passages as JSON; a window dense with relevant
# rows needs room for them, and a list cut off mid-object reads as no JSON.
READER_MAX_TOKENS = _int("ATTACHMENT_READER_MAX_TOKENS", 1536)

# The writer's budget for one answer on this route, in tokens. The corpus
# answer keeps its own default of 1024; an answer built from a whole file,
# with a numbered list and a citation per line, was cut mid-sentence by that.
# 0 is no ceiling.
ANSWER_MAX_TOKENS = _int("ATTACHMENT_ANSWER_MAX_TOKENS", 4096)

USER_AGENT = os.environ.get("ATTACHMENT_USER_AGENT", "TheVault/0.1 (attachment reader)")
