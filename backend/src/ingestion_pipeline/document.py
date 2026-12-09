"""The unit of ingestion: one external document, addressed by one key.

A document is one link the reviewer kept. The page behind it is fetched, its
article is extracted to markdown, and that markdown is the source text: it is
chunked, embedded and loaded. The reviewer's own text never reaches the index;
it is the answer's evidence, not the corpus.

Every stage reads one named file and writes one named file, both derived from
`ExternalDocument.key`. Nothing scans a directory, so a request only ever touches
the documents it was given and two requests that share a URL land on the same
paths rather than on the same directory listing.

The directories below are storage locations, never work queues.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse, urlsplit, urlunsplit

from claude.model import ReviewedExternalEvidence
from ingestion_pipeline.provenance import FETCHED, UNDECLARED

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent

FETCHED_DIR = HERE / "scraped_pages"
CHUNK_DIR = HERE / "chunked_pages"
EMBEDDED_DIR = HERE / "embedded_pages"
LEDGER_DIR = HERE / "ingested"
LOCK_DIR = HERE / "locks"


# A key is a readable label plus a short digest of the whole address. Both
# halves earn their place: the digest is what keeps two documents apart, and the
# label is what makes a directory listing, a log line and a source_name legible.
KEY_DIGEST_LENGTH = 8
KEY_MAX_LENGTH = 120
KEY_LABEL_LENGTH = KEY_MAX_LENGTH - KEY_DIGEST_LENGTH - 1


def canonical_url(url: str) -> str:
    """The spelling of an address that two links to one page agree on.

    Only what identifies the page is kept, so one page reached two ways gets one
    key rather than being fetched and indexed twice. The scheme goes
    because http and https serve the same document. The fragment goes because it
    selects a position inside a document that is fetched whole. A trailing slash
    goes because it is not a path segment. The host is lowercased and the path is
    not: hosts are case-insensitive, paths are not.
    """
    parts = urlparse(url.strip())
    canonical = parts.netloc.lower() + parts.path.rstrip("/")

    return f"{canonical}?{parts.query}" if parts.query else canonical


_DEFAULT_PORTS = {"http": 80, "https": 443}


def normal_url(url: str) -> str:
    """The one spelling an address is stored under.

    Applied once, before anything is fetched or stored. The index used to keep
    whatever spelling arrived first, so a page first seen as
    https://site.com/#frag or HTTPS://SITE.COM/ was missed by every later
    lookup and recorded a second time. Lowercases the scheme and host, drops
    the fragment, any user:password (which was fetched with and then stored in
    the citation) and the default port. The path and query are kept: they can
    name a different page.

    An address this cannot parse is returned as it was, and the fetch refuses it.
    """
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
        port = parts.port
    except (ValueError, AttributeError):
        return url.strip() if isinstance(url, str) else url

    scheme = parts.scheme.lower()
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"

    return urlunsplit((scheme, host, parts.path, parts.query, ""))


def url_spellings(url: str) -> list[str]:
    """Every spelling of this address that canonical_url folds together.

    The index stores a page under the address it was fetched from, so "is this
    page indexed" has to ask about each spelling: a page saved from
    https://site.com/pricing and surfaced later as http://site.com/pricing/
    was fetched and indexed a second time. canonical_url drops the scheme, so
    it cannot be compared with a stored address directly; this puts the scheme
    and the slash back onto it instead, which keeps the stored rows as they are.
    """
    address, _, query = canonical_url(url).partition("?")
    query = f"?{query}" if query else ""

    spellings = {url.strip()}
    for scheme in ("https", "http"):
        for slash in ("", "/"):
            spellings.add(f"{scheme}://{address}{slash}{query}")

    return sorted(spellings)


def document_label(url: str) -> str:
    """The readable half of the key: the URL path as one slug.

    Path segments joined with underscores, so parser.py's Path(sourcePath).stem
    yields the source_name shape the existing corpus uses:
    https://knowledge.hubspot.com/workflows/create-workflows
      -> workflows_create-workflows

    Not unique, and not used as a name on its own. It is the key's readable
    half, and what a log line shows when a document reaches us untitled.
    """
    segments = [
        re.sub(r"[^a-zA-Z0-9]+", "-", segment).strip("-").lower()
        for segment in urlparse(url).path.strip("/").split("/")
    ]
    segments = [segment for segment in segments if segment]

    if not segments:
        segments = [
            re.sub(r"[^a-zA-Z0-9]+", "-", urlparse(url).netloc).strip("-").lower()
        ]

    return "_".join(segments)[:KEY_LABEL_LENGTH] or "page"


def document_key(url: str) -> str:
    """Filesystem-safe name for one URL, unique to that URL.

    https://knowledge.hubspot.com/workflows/create-workflows
      -> workflows_create-workflows_c6d64ccd

    The label was the whole key until 2026-08-19, which dropped the host and the
    query string, so knowledge.hubspot.com/workflows/create-workflows and
    developers.hubspot.com/workflows/create-workflows shared every path in this
    pipeline. The lock is named after the key, so the two runs took turns; that
    stopped them tearing a file and did nothing about them being different
    documents. The second run indexed the first one's fetched page while citing
    its own URL, and its load overwrote the first one's chunks through the
    manifest path they shared. Paths that different hosts have in common are
    ordinary (/docs, /pricing, /blog/<slug>), and the URLs here come from public
    search results, so this was reachable rather than theoretical.

    The digest covers the canonical address, so it separates two pages while
    still bringing two spellings of one page together.
    """
    digest = hashlib.sha256(canonical_url(url).encode("utf-8")).hexdigest()

    return f"{document_label(url)}_{digest[:KEY_DIGEST_LENGTH]}"


# The pipeline used to call this slugify. Kept so the CLI entry points and any
# outside caller do not break on the rename.
slugify = document_key


@dataclass(frozen=True)
class ExternalDocument:
    """One link to ingest: where to fetch it from and what to call it.

    It carries no text. The markdown that gets indexed is produced mid-pipeline,
    by extraction from the fetched page, so holding a copy here would only
    invite someone to index the wrong one.
    """

    url: str
    title: str
    # Where the text came from. Defaults to the value the ingestion boundary
    # refuses, so a path that never considered provenance is stopped rather
    # than trusted. See provenance.py.
    provenance: str = UNDECLARED

    # Set when the source names its own documents. ClickUp's download links are
    # signed and expire in minutes, and canonical_url keeps the query string, so
    # deriving a key from one would produce a different key on every fetch and
    # index the same report over and over. Sources like that pass a key built
    # from their own stable ids instead.
    explicit_key: str | None = None

    @property
    def key(self) -> str:
        return self.explicit_key or document_key(self.url)

    @property
    def label(self) -> str:
        """The key's readable half, for text a person reads rather than a name."""
        return document_label(self.url)

    @property
    def fetched_path(self) -> Path:
        """The page's main content as markdown: the pipeline's source text."""
        return FETCHED_DIR / f"{self.key}.md"

    @property
    def chunk_path(self) -> Path:
        return CHUNK_DIR / f"{self.key}-chunks.txt"

    @property
    def embedded_path(self) -> Path:
        return EMBEDDED_DIR / f"{self.key}.json"

    @property
    def ledger_path(self) -> Path:
        return LEDGER_DIR / f"{self.key}.json"


def group_reviews(
    reviews: Iterable[ReviewedExternalEvidence],
) -> list[ExternalDocument]:
    """Collapse reviews onto one ExternalDocument per document key.

    The reviewer routinely returns several entries for the same page, and two
    spellings of one address share a key. Grouping first is what stops the same
    page being fetched, chunked and embedded once per entry within a
    single request. The first title seen for a key wins; they describe the same
    page.

    A review the reviewer emptied out is dropped. It said the source was not
    worth keeping, and fetching it anyway would ingest what the reviewer just
    rejected.
    """
    by_key: dict[str, ExternalDocument] = {}

    for review in reviews:
        # One malformed entry is skipped, not allowed to raise: raising here
        # dropped every good review in the same call along with it.
        url = getattr(review, "url", None)
        evidence = getattr(review, "relevant_evidence", None)
        if not isinstance(url, str) or not url.strip():
            continue
        if not isinstance(evidence, str) or not evidence.strip():
            continue

        url = normal_url(url)
        title = getattr(review, "title", "")
        by_key.setdefault(
            document_key(url),
            ExternalDocument(
                url=url,
                title=title if isinstance(title, str) else "",
                # The page's own text, extracted from what the source
                # published. Never the reviewer's words about it.
                provenance=FETCHED,
            ),
        )

    return list(by_key.values())


def atomic_write_text(path: Path, text: str) -> Path:
    """Write text so a concurrent reader sees either the old file or the new one.

    Path.write_text truncates first, so a reader that opens the file mid-write
    gets a partial document. Writing a sibling temp file and renaming it makes
    the swap a single filesystem operation.
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    handle, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as temp_file:
            temp_file.write(text)
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise

    return path


def write_if_changed(path: Path, text: str) -> bool:
    """Write only when the content differs. Returns whether it wrote.

    Rewriting a file with its own contents looks harmless but moves its mtime,
    and the retry path compares mtimes to decide whether earlier work is still
    valid. Leaving an unchanged file alone keeps that comparison meaningful.
    """
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass

    atomic_write_text(path, text)
    return True


def strip_front_matter(text: str) -> str:
    """The document without its header block."""
    if not text.startswith("---"):
        return text

    parts = text.split("---", 2)
    return parts[2].lstrip("\n") if len(parts) == 3 else text


def page_body(path: Path) -> str | None:
    """The content of a fetched page, without the front matter.

    Hashing the body rather than the file is what makes the change check
    meaningful: `fetched_at` moves on every write, so a whole-file hash would
    report a change every time a site that sends no validators is re-fetched,
    and the pipeline would re-chunk and re-embed identical text forever.
    """
    try:
        return strip_front_matter(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


# Characters that carry no meaning but do change a hash.
#
# knowledge.hubspot.com serves the same article with either a plain space or a
# no-break space in the same position depending on which render answers, and
# half the HubSpot corpus contains at least one. Hashing those apart means
# re-embedding a document to store text nobody can tell from what it replaced.
#
# Zs is Unicode's space-separator category, so this covers the thin, figure and
# ideographic spaces too rather than only the one that has shown up so far.
_SPACE_LIKE = {
    codepoint
    for codepoint in range(0x110000)
    if unicodedata.category(chr(codepoint)) == "Zs"
} - {0x20}

# Zero-width characters, invisible in both directions: they move the hash and
# no reader can see them.
_ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0xFEFF}

_DIGEST_TRANSLATION = {codepoint: " " for codepoint in _SPACE_LIKE} | {
    codepoint: None for codepoint in _ZERO_WIDTH
}


def normalise_for_digest(text: str) -> str:
    """The text as a content hash should see it.

    Separate from what gets stored, deliberately. Indexed text keeps whatever
    the source served, so this changes nothing a citation resolves to; it only
    stops a whitespace class from being mistaken for an edit.
    """
    return text.translate(_DIGEST_TRANSLATION).strip()


def content_hash(text: str) -> str:
    """The one content hash, shared by ingestion and the weekend sweep.

    One definition rather than two, because they have to agree. They did not:
    the ingest hashed raw text and the sweep hashed normalised text, so a page
    ingested by the fallback could not be recorded with a hash the sweep would
    recognise, and had to be left unprimed for a sweep to fill in. The two
    pipelines produce identical text for the same page; only the hashing
    differed, and a trailing newline was enough to break it.
    """
    return hashlib.sha256(normalise_for_digest(text).encode("utf-8")).hexdigest()


def read_ledger(document: ExternalDocument) -> dict | None:
    """What the last completed ingest of this document recorded, if any.

    Written only after the database upsert commits, so its presence means the
    whole pipeline finished for that exact content hash. It is a record, not a
    gate: whether a page is indexed is the database's answer
    (`source_is_indexed`), and the two can disagree without harm.
    """
    try:
        return json.loads(document.ledger_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def write_ledger(
    document: ExternalDocument, source_hash: str, chunk_count: int
) -> None:
    atomic_write_text(
        document.ledger_path,
        json.dumps(
            {
                "url": document.url,
                "title": document.title,
                "source_hash": source_hash,
                "chunk_count": chunk_count,
                "ingested_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ),
            },
            indent=2,
            ensure_ascii=False,
        ),
    )
