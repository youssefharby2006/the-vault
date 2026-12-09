"""Opening a reference: bytes from wherever it lives, text from the bytes.

Every kind of reference has its own way in, and every failure is a reason the
person can read. A Google file behind a sign-in wall says so; a Loom says it is
a video; a dead link says it is dead. Nothing here guesses at content it could
not fetch.

Timeouts: connect only. The ruling for this route is no timeouts, and the read
side has none, so a large export arrives however long it takes. A host that
never answers is not a slow file, and the connect timeout is what keeps that
from hanging the answer forever.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
import trafilatura

from attachments import config, links
from attachments.model import PROVIDER_LABELS, Reference
from documents.model import ParsedDocument
from documents import reader as document_reader
from documents.text import UnreadableDocument
from ingestion_pipeline.retry import is_transient_httpx, with_retries

log = logging.getLogger(__name__)


class CannotOpen(Exception):
    """The reference could not be turned into text. The message is displayable.

    `transient` separates an outage from a verdict: a server error or a dead
    connection may pass, a private file or a dead link will not. The poll
    freezes its cursor on the first kind and counts the second.
    """

    def __init__(self, message: str, *, transient: bool = False, status: int = 0):
        super().__init__(message)
        self.transient = transient
        # The HTTP status behind it, where there was one. A caller that knows
        # what a status means for its own provider can say something better
        # than the generic line: a 401 from a Google export endpoint means the
        # file is not shared, which is a thing the reader can act on.
        self.status = status


# What to say about a Google file the Vault cannot open. One message for every
# way Google refuses, because the person reading it has one thing to do about
# it whichever way that was.
NOT_SHARED = (
    "requires Google sign-in. The Vault holds no Google credential; "
    "share the file with anyone who has the link, or open it yourself"
)

# Where a private page sends a visitor with no session. A fetch that ended on
# one read the sign-in screen as the document and reported the link as opened
# with nothing relevant in it: a missing file mistaken for an empty one. Whole
# path segments, never substrings, so /docs/authentication and /authors stay
# readable.
SIGN_IN_HOSTS = frozenset({"accounts.google.com", "login.microsoftonline.com", "login.live.com"})
SIGN_IN_SEGMENTS = frozenset({"login", "log-in", "signin", "sign-in", "sign_in", "auth", "sso"})

# Where a Google file's plain export lives, and what arrives.
EXPORTS: dict[str, tuple[str, str]] = {
    "google_sheets": ("https://docs.google.com/spreadsheets/d/{id}/export?format=xlsx", "xlsx"),
    "google_docs": ("https://docs.google.com/document/d/{id}/export?format=txt", "txt"),
    "google_slides": ("https://docs.google.com/presentation/d/{id}/export/txt", "txt"),
    "google_drive": ("https://drive.google.com/uc?export=download&id={id}", ""),
}

CONTENT_TYPES: dict[str, str] = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsm",
    "application/vnd.ms-word.document.macroenabled.12": "docm",
    "message/rfc822": "eml",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "text/csv": "csv",
    "text/plain": "txt",
    "text/markdown": "md",
    "text/html": "html",
    "application/json": "json",
}

HTML_START = re.compile(rb"^\s*(?:<!doctype html|<html|<head|<body|<meta|<script)", re.IGNORECASE)
FILENAME_RE = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', re.IGNORECASE)


class Fetched:
    """One HTTP response, read in full."""

    def __init__(self, data: bytes, headers: httpx.Headers, final_url: str):
        self.data = data
        self.headers = headers
        self.final_url = final_url

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def filename(self) -> str:
        match = FILENAME_RE.search(self.headers.get("content-disposition", ""))
        return match.group(1).strip() if match else ""

    @property
    def declared_extension(self) -> str:
        """The extension the response names for itself: its content type, else its filename."""
        return CONTENT_TYPES.get(self.content_type, "") or _extension_of(self.filename)

    @property
    def looks_like_html(self) -> bool:
        return self.content_type.startswith("text/html") or bool(HTML_START.match(self.data[:512]))


class Opener:
    """Turns a reference into a parsed document, or says why it cannot."""

    def __init__(
        self,
        *,
        clickup_client: Any | None = None,
        clickup_token: str = "",
        http: httpx.Client | None = None,
    ):
        self._clickup = clickup_client
        self._token = clickup_token
        self._owns_http = http is None
        self._http = http or httpx.Client(
            timeout=httpx.Timeout(
                connect=config.CONNECT_TIMEOUT_SECONDS, read=None, write=None, pool=None
            ),
            follow_redirects=True,
            headers={"User-Agent": config.USER_AGENT},
        )
    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    # ------------------------------------------------------------- dispatch

    def open(self, reference: Reference, *, apply_ceiling: bool = True) -> ParsedDocument:
        if not reference.readable:
            label = PROVIDER_LABELS.get(reference.provider, "This kind of link")
            raise CannotOpen(f"{label} cannot be read as text; open it directly")

        if reference.provider == "clickup":
            parsed = self._open_clickup(reference)
        elif reference.provider == "clickup_doc":
            parsed = self._open_clickup_doc(reference)
        elif reference.provider in EXPORTS:
            parsed = self._open_google(reference)
        else:
            parsed = self._open_web(reference)

        return within_ceiling(parsed) if apply_ceiling else parsed

    # -------------------------------------------------------------- clickup

    def _open_clickup(self, reference: Reference) -> ParsedDocument:
        extension = reference.extension or _extension_of(reference.title)

        if reference.is_task_attachment and self._clickup is not None:
            # Through the connector's client: it re-reads the task for a fresh
            # signed link, because the stored one has long expired.
            from clickup.client import AttachmentGone, ClickUpError

            try:
                data = self._clickup.download_attachment(
                    reference.task_id, reference.reference_id, max_bytes=config.MAX_BYTES
                )
            except AttachmentGone:
                raise CannotOpen("is no longer on the task") from None
            except ClickUpError as err:
                raise CannotOpen(f"could not be downloaded: {err}") from err
            except Exception as err:
                raise CannotOpen(f"could not be downloaded: {type(err).__name__}") from err
        else:
            # A file pasted into a comment that ClickUp does not list on the
            # task. Its link is the only handle there is.
            headers = {"Authorization": self._token} if self._token else {}
            fetched = self._fetch(reference.url, headers=headers)
            if fetched.looks_like_html:
                raise CannotOpen("the download link answered with a web page rather than the file")
            data = fetched.data
            if not extension:
                extension = fetched.declared_extension

        return self._parse(data, extension, name=reference.label)

    def _open_clickup_doc(self, reference: Reference) -> ParsedDocument:
        """Every page of the Doc, live, through the connector's client."""
        ids = links.clickup_doc_id(reference.url)
        if ids is None:
            raise CannotOpen("is not a ClickUp Doc link The Vault recognises")
        if self._clickup is None:
            raise CannotOpen("is a ClickUp Doc, and no ClickUp token is configured to read it")

        from clickup.client import ClickUpError

        try:
            text = self._clickup.doc_markdown(ids[1])
        except httpx.HTTPStatusError as err:
            status = err.response.status_code
            if status in (403, 404):
                # ClickUp gives the same 403 for a deleted Doc and a hidden one.
                raise CannotOpen(
                    "no longer exists in ClickUp, or The Vault's ClickUp token cannot see it",
                    status=status,
                ) from None
            raise CannotOpen(
                f"could not be read from ClickUp (HTTP {status})",
                transient=status >= 500 or status in (408, 429),
                status=status,
            ) from err
        except ClickUpError as err:
            # The client's own verdict, which it states in words. Permanent:
            # the gateway serves no Docs, and asking again tomorrow gets the
            # same answer.
            raise CannotOpen(str(err)) from None
        except Exception as err:
            raise CannotOpen(
                f"could not be read from ClickUp ({type(err).__name__})", transient=True
            ) from err

        if not text.strip():
            raise CannotOpen("is an empty Doc")
        return self._parse(text.encode("utf-8"), "md", name=reference.label)

    # --------------------------------------------------------------- google

    def _open_google(self, reference: Reference) -> ParsedDocument:
        identifier = links.google_id(reference.url)
        if not identifier:
            raise CannotOpen("the Google link carries no file id")

        template, extension = EXPORTS[reference.provider]

        try:
            fetched = self._fetch(template.format(id=identifier))
        except CannotOpen as err:
            # A Google export endpoint answers 401 or 403 for a file that is
            # not shared, and that is the common case on this route: somebody
            # pasted a link to a document only they can open. Reported as the
            # bare status it read as "is not accessible (HTTP 401)", which
            # tells the person nothing they can do. The sign-in message below
            # was written for exactly this and was unreachable, because the
            # status is raised before the body is ever looked at.
            if err.status in (401, 403):
                raise CannotOpen(NOT_SHARED) from err
            raise

        # A file that is shared but needs a sign-in redirect, or that answers
        # with the sign-in page itself rather than a status.
        if "accounts.google.com" in fetched.final_url or fetched.looks_like_html:
            raise CannotOpen(NOT_SHARED)

        if not extension:
            extension = fetched.declared_extension or _sniff(fetched.data)
            if not extension:
                raise CannotOpen(
                    f"is a {fetched.content_type or 'file of unknown type'}, "
                    "which cannot be read as text"
                )

        name = fetched.filename or reference.label
        return self._parse(fetched.data, extension, name=name)

    # ------------------------------------------------------------------ web

    def _open_web(self, reference: Reference) -> ParsedDocument:
        fetched = self._fetch(reference.url)

        if _landed_on_sign_in(reference.url, fetched.final_url):
            raise CannotOpen("requires sign-in; open it directly")

        extension = fetched.declared_extension
        if not extension and not fetched.looks_like_html:
            extension = _sniff(fetched.data) or _extension_of(reference.url)

        if extension and document_reader.handles(extension):
            return self._parse(fetched.data, extension, name=fetched.filename or reference.label)

        if not fetched.looks_like_html:
            raise CannotOpen(
                f"is a {fetched.content_type or 'file of unknown type'}, "
                "which cannot be read as text"
            )

        html = fetched.data.decode("utf-8", errors="replace")
        text = trafilatura.extract(html, include_tables=True, include_comments=False) or ""
        if not text.strip():
            raise CannotOpen("has no readable text on the page")

        return ParsedDocument(
            name=reference.label,
            file_type="html",
            content=text,
            metadata={},
        )

    # ------------------------------------------------------------- plumbing

    def _fetch(self, url: str, *, headers: dict[str, str] | None = None) -> Fetched:
        ceiling = config.MAX_BYTES

        def attempt() -> Fetched:
            with self._http.stream("GET", url, headers=headers or {}) as response:
                if response.status_code in (401, 403):
                    raise CannotOpen(
                        f"is not accessible (HTTP {response.status_code})",
                        status=response.status_code,
                    )
                if response.status_code == 404:
                    raise CannotOpen("is a dead link (HTTP 404)", status=404)
                response.raise_for_status()

                buffer = bytearray()
                for block in response.iter_bytes(64 * 1024):
                    buffer.extend(block)
                    if ceiling and len(buffer) > ceiling:
                        raise CannotOpen(f"is larger than the {ceiling:,} byte ceiling")

                return Fetched(bytes(buffer), response.headers, str(response.url))

        # CannotOpen is a verdict: is_transient_httpx never matches it, so it
        # is raised once and passes through the handlers below untouched.
        try:
            return with_retries(
                attempt, description=f"fetch {url[:60]}", should_retry=is_transient_httpx
            )
        except httpx.HTTPStatusError as err:
            status = err.response.status_code
            # A throttle or a request timeout is an outage like a 5xx: the poll
            # holds its cursor and tries again rather than skipping the file
            # for good, as it does for a verdict.
            raise CannotOpen(
                f"could not be fetched (HTTP {status})",
                transient=status >= 500 or status in (408, 429),
            ) from err
        except httpx.HTTPError as err:
            raise CannotOpen(
                f"could not be fetched ({type(err).__name__})", transient=True
            ) from err

    def _parse(self, data: bytes, extension: str, *, name: str) -> ParsedDocument:
        """The text, through the one reader.

        Every format this route can open is in `documents.reader`, along with
        the header checks and the reasons. Nothing about reading a file is
        decided here: what an attachment is readable as must not depend on
        which route asked.
        """
        try:
            return document_reader.read(data, extension, name=name)
        except UnreadableDocument as err:
            raise CannotOpen(str(err)) from err


def within_ceiling(parsed: ParsedDocument) -> ParsedDocument:
    """The document cut to the reading ceiling, remembering what it was.

    Cut rather than refused: the first part of a long report answers most
    questions, and the answer says how much went unread. `truncated_from` in
    the metadata is the original length, and it is what the read node reports.
    """
    ceiling = config.MAX_CHARS
    if not ceiling or len(parsed.content) <= ceiling:
        return parsed
    return ParsedDocument(
        name=parsed.name,
        file_type=parsed.file_type,
        content=parsed.content[:ceiling],
        metadata={**(parsed.metadata or {}), "truncated_from": len(parsed.content)},
    )


def _extension_of(name: str) -> str:
    name = (name or "").strip()
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _landed_on_sign_in(requested: str, final: str) -> bool:
    """Whether a fetch was redirected to a sign-in page it did not ask for.

    Only a redirect counts: a link that is itself a login page, or whose path
    already says `auth`, was asked for as it is.
    """
    asked, landed = urlsplit(requested), urlsplit(final)
    asked_host, landed_host = asked.netloc.lower(), landed.netloc.lower()
    if landed_host in SIGN_IN_HOSTS and landed_host != asked_host:
        return True
    asked_segments = {part.lower() for part in asked.path.split("/") if part}
    landed_segments = {part.lower() for part in landed.path.split("/") if part}
    return bool((landed_segments & SIGN_IN_SEGMENTS) - asked_segments)


def _sniff(data: bytes) -> str:
    """The format from the bytes, for a download that arrived without a name."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        # An Open XML package. The part names inside say which one.
        head = data[:4096]
        if b"xl/" in head:
            return "xlsx"
        if b"word/" in head:
            return "docx"
        if b"ppt/" in head:
            return "pptx"
        return ""
    if data.lstrip()[:5] == b"{\\rtf":
        return "rtf"
    return ""
