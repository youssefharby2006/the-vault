"""Recognising, normalising and classifying the links a task carries.

Normalisation is what makes a reference stable. ClickUp signs its download
links, Google appends `#gid=0` and `?usp=sharing`, and people paste the same
sheet three different ways; without one canonical form the same file would be
three references and "is this still on the task" could never be answered.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import unquote, urlsplit, urlunsplit

URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.IGNORECASE)

# Punctuation that belongs to the sentence, not the link.
_TRAILING = ".,;:!?'\""

# `/u/<n>/` is Google's multi-account spelling of the same file, and has to
# normalise to the same URL or one file is two references.
GOOGLE_DOC_RE = re.compile(
    r"^/(spreadsheets|document|presentation|forms)/(?:u/\d+/)?d/([A-Za-z0-9_-]+)"
)
# Published to the web, and every Google Form's public page: `/d/e/<id>`. The
# `e` is not the id, which every such link collapsed to, and the id is not one
# the export endpoints take: the page is public HTML and is read as one. The
# last group is the page (`/pub`, `/pubhtml`, `/viewform`), which is part of
# the address.
GOOGLE_PUBLISHED_RE = re.compile(
    r"^/(spreadsheets|document|presentation|forms)/(?:u/\d+/)?d/e/([A-Za-z0-9_-]+)(/[A-Za-z]+)?"
)
DRIVE_FILE_RE = re.compile(r"^/file/(?:u/\d+/)?d/([A-Za-z0-9_-]+)")
DRIVE_OPEN_RE = re.compile(r"[?&]id=([A-Za-z0-9_-]+)")
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
CLICKUP_FILE_RE = re.compile(rf"^/t\d+/({UUID})/", re.IGNORECASE)
UUID_RE = re.compile(rf"^{UUID}", re.IGNORECASE)
# A ClickUp Doc: `/<workspace>/docs/<doc>[/<page>]`, or the older `/v/dc/`
# spelling. One reference per Doc, whichever page the link was copied from.
CLICKUP_DOC_RE = re.compile(r"^/(\d+)/(?:docs|v/dc)/([A-Za-z0-9_-]+)")

GOOGLE_PROVIDERS = {
    "spreadsheets": "google_sheets",
    "document": "google_docs",
    "presentation": "google_slides",
    "forms": "web",
}

# A record in a HubSpot portal: behind a sign-in, and a client's portal
# besides. Kept as a reference so "where is the deal record" is answerable,
# never opened.
HUBSPOT_APP_HOSTS = frozenset({"app.hubspot.com", "app-eu1.hubspot.com"})


# ClickUp's editor links anything shaped like a domain: "crm.objects.deals" in
# a list of OAuth scopes, "bugs.md" in a checklist, each stored as
# "[crm.objects.deals](http://crm.objects.deals)". The label is the address
# itself and there is no path, so it names no document and nobody pasted it.
# Recorded, it became a reference `/attachment` offered and could never open.
_AUTOLINK_RE = re.compile(r"\[([^\]\s]+)\]\((https?://[^)\s]+)\)", re.IGNORECASE)


def _is_autolink(label: str, url: str) -> bool:
    parts = urlsplit(url)
    return (
        parts.path in ("", "/")
        and not parts.query
        and label.strip().rstrip("/").lower() == parts.netloc.lower()
    )


def _without_autolinks(text: str) -> str:
    return _AUTOLINK_RE.sub(
        lambda match: match.group(1) if _is_autolink(match.group(1), match.group(2))
        else match.group(0),
        text,
    )


_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", re.IGNORECASE)
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
LABEL_MAX_CHARS = 120


def _is_label(text: str) -> bool:
    """Words a person wrote, not an address or leftover punctuation. ClickUp's
    preview block puts the bare host ("docs.google.com") where a label would
    go, and its closing `](` is on a line of its own."""
    return (
        bool(re.search(r"[A-Za-z0-9]", text or ""))
        and not URL_RE.search(text)
        and not (" " not in text and "." in text)
    )


def link_label(text: str, url: str) -> str:
    """What the text calls this link, or "" when it only pastes it.

    `[Kickoff notes](url)` is labelled by its brackets, and "Shared reference
    doc: url" by what comes before the link on its line, but only when a
    separator (`:`, `-`, `–`) says so: "see url" pastes a link, it does not
    name it. A doc indexed on its own does not carry that name otherwise, so a
    question asking for "the shared reference doc" found the description that
    names it and never the doc.
    """
    target = normalize_url(url)
    for match in _MARKDOWN_LINK_RE.finditer(text or ""):
        if normalize_url(match.group(2)) != target:
            continue
        label = " ".join(URL_RE.sub(" ", match.group(1)).split())
        if _is_label(label):
            return label[:LABEL_MAX_CHARS]

    for line in (text or "").splitlines():
        found = next(
            (m for m in URL_RE.finditer(line) if normalize_url(m.group(0).rstrip(_TRAILING)) == target),
            None,
        )
        if found is None:
            continue
        before = line[: found.start()]
        bracket = before.rfind("[")
        if bracket != -1 and "](" not in before[bracket:]:
            before = before[:bracket]  # the link is the target of `[url](url)`
        stripped = before.rstrip()
        if not stripped or stripped[-1] not in ":-–—":
            continue  # "see <link>" pastes it; "Name: <link>" names it
        label = _LIST_MARKER_RE.sub("", stripped).rstrip(":-–—").strip()
        if _is_label(label):
            return label[:LABEL_MAX_CHARS]
    return ""


def extract_urls(text: str) -> list[str]:
    """Every link in `text`, normalised, in order of first appearance."""
    seen: set[str] = set()
    found: list[str] = []

    for match in URL_RE.finditer(_without_autolinks(text or "")):
        raw = match.group(0).rstrip(_TRAILING)
        # A markdown link leaves its closing bracket on the URL when the
        # regex stopped at a space: "[sheet](https://...)" is already handled
        # by the character class, but "(see https://x.y/z)" is not.
        raw = raw.rstrip(")")
        if not raw:
            continue

        url = normalize_url(raw)
        if url in seen:
            continue

        seen.add(url)
        found.append(url)

    return found


def normalize_url(url: str) -> str:
    """One canonical spelling per resource."""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    host = parts.netloc.lower()
    path = parts.path or "/"
    query = parts.query

    bare_host = host[4:] if host.startswith("www.") else host

    if bare_host == "docs.google.com":
        published = GOOGLE_PUBLISHED_RE.match(path)
        if published:
            kind, identifier, page = published.groups()
            # The query picks what is served (`gid`, `single`, `output`), so it
            # stays; `usp` only says where the link was copied from.
            kept = "&".join(part for part in query.split("&") if part and not part.startswith("usp="))
            return urlunsplit(
                ("https", "docs.google.com", f"/{kind}/d/e/{identifier}{page or ''}", kept, "")
            )
        match = GOOGLE_DOC_RE.match(path)
        if match:
            return f"https://docs.google.com/{match.group(1)}/d/{match.group(2)}"

    if bare_host == "drive.google.com":
        match = DRIVE_FILE_RE.match(path)
        if match:
            return f"https://drive.google.com/file/d/{match.group(1)}"
        opened = DRIVE_OPEN_RE.search(f"?{query}")
        if opened and path.startswith("/open"):
            return f"https://drive.google.com/file/d/{opened.group(1)}"

    if bare_host == "app.clickup.com":
        doc = CLICKUP_DOC_RE.match(path)
        if doc:
            return doc_url(doc.group(1), doc.group(2))

    if host.endswith(".clickup-attachments.com"):
        # The query is the signature. It changes on every fetch and says
        # nothing about which file this is.
        query = ""

    if bare_host == "loom.com":
        query = ""

    return urlunsplit((scheme, host, path, query, ""))


def classify(url: str) -> tuple[str, str]:
    """(provider, kind) for a link. Kind is `file` only for a ClickUp upload."""
    parts = urlsplit(url)
    host = parts.netloc.lower()
    bare_host = host[4:] if host.startswith("www.") else host
    path = parts.path or ""

    if host.endswith(".clickup-attachments.com"):
        return "clickup", "file"
    if bare_host == "app.clickup.com":
        # A Doc is a document; a task, list or view link is navigation.
        if CLICKUP_DOC_RE.match(path):
            return "clickup_doc", "link"
        return "clickup_app", "link"
    # A published file is a web page like any other; only the editor's
    # `/d/<id>` goes through an export. Anything else here is a web page too.
    if bare_host == "docs.google.com" and not GOOGLE_PUBLISHED_RE.match(path):
        match = GOOGLE_DOC_RE.match(path)
        if match:
            return GOOGLE_PROVIDERS[match.group(1)], "link"
    if bare_host == "drive.google.com":
        return "google_drive", "link"
    if bare_host == "loom.com":
        return "loom", "link"
    if bare_host == "figma.com":
        return "figma", "link"
    if bare_host in HUBSPOT_APP_HOSTS:
        return "hubspot_app", "link"

    return "web", "link"


def clickup_file_uuid(url: str) -> str | None:
    """The attachment id inside a ClickUp download link, if it is one."""
    parts = urlsplit(url)
    if not parts.netloc.lower().endswith(".clickup-attachments.com"):
        return None
    match = CLICKUP_FILE_RE.match(parts.path or "")
    return match.group(1).lower() if match else None


def uuid_prefix(identifier: str) -> str | None:
    """The uuid at the front of a ClickUp attachment id such as `<uuid>.png`."""
    match = UUID_RE.match(identifier.strip())
    return match.group(0).lower() if match else None


def google_id(url: str) -> str | None:
    path = urlsplit(url).path or ""
    # A published file's id is not one the export endpoints take.
    if GOOGLE_PUBLISHED_RE.match(path):
        return None
    match = GOOGLE_DOC_RE.match(path) or DRIVE_FILE_RE.match(path)
    if match is None:
        return None
    return match.group(match.lastindex or 1)


def filename_from_url(url: str) -> str:
    """The last path segment, decoded, for a link that points at a file."""
    path = urlsplit(url).path or ""
    name = unquote(path.rsplit("/", 1)[-1]).strip()
    return name


def clickup_doc_id(url: str) -> tuple[str, str] | None:
    """(workspace id, doc id) for a ClickUp Doc link, else None."""
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if (host[4:] if host.startswith("www.") else host) != "app.clickup.com":
        return None
    match = CLICKUP_DOC_RE.match(parts.path or "")
    return (match.group(1), match.group(2)) if match else None


def doc_url(workspace_id: str, doc_id: str) -> str:
    """The one spelling of a ClickUp Doc's address."""
    return f"https://app.clickup.com/{workspace_id}/docs/{doc_id}"


def link_reference_id(task_id: str, url: str) -> str:
    """The identity of a link found in text: stable, and scoped to its task."""
    digest = hashlib.sha256(f"{task_id}\n{url}".encode("utf-8")).hexdigest()
    return f"link:{digest[:32]}"
