"""A saved email as text: who sent it, when, about what, and what it said.

`.eml` is RFC 822, which Python's standard library parses, so this is mostly a
matter of choosing what to keep. A forwarded thread is the common case here:
somebody attaches the email a client sent, and the question asked about it is
"what did they say", not "what were the MIME boundaries".

Kept: the headers a person would read off the top, the body, and the names of
the files that came attached. The body is taken as plain text where the message
carries a plain part, and reduced from the HTML part where it does not, because
a marketing HTML email flattened by a tag stripper is unreadable.

Dropped: routing headers, the HTML part when a plain one exists, inline images,
and the attachments' contents. An attachment inside an email is a file of its
own; naming it is honest, and opening it here would hide a whole document
inside another one's text.

The headers are one segment and the body another, so a finding can say which
it came from.
"""

from __future__ import annotations

from email import message_from_bytes, policy
from email.message import EmailMessage

from documents.model import DocumentSegment
from documents.text import UnreadableDocument, _from_html

# What a person reads off the top of a message. Order is the order they are
# written out, not the order they appear in the file.
HEADERS = ("From", "To", "Cc", "Date", "Subject")


def read(data: bytes) -> tuple[str, list[DocumentSegment], dict[str, object]]:
    """The message's text, its segments, and what was in it."""
    try:
        message = message_from_bytes(data, policy=policy.default)
    except Exception as err:  # noqa: BLE001 - the email package raises broadly
        raise UnreadableDocument(f"not a readable .eml: {err}") from err

    if not isinstance(message, EmailMessage):
        raise UnreadableDocument("not a readable .eml: no message could be parsed")

    headers = [
        f"{name}: {_flat(message.get(name))}" for name in HEADERS if message.get(name)
    ]
    attachments = [
        part.get_filename() or "(unnamed)" for part in message.iter_attachments()
    ]
    body = _body(message)

    if not body and not headers:
        raise UnreadableDocument("the message has no headers and no readable body")

    sections: list[str] = []
    segments: list[DocumentSegment] = []

    if headers:
        block = "\n".join(headers)
        sections.append(block)
        segments.append(
            DocumentSegment(index=len(segments), kind="headers", locator="headers", text=block)
        )

    if body:
        sections.append(body)
        segments.append(
            DocumentSegment(index=len(segments), kind="body", locator="body", text=body)
        )

    if attachments:
        listed = "Attached files: " + ", ".join(attachments)
        sections.append(listed)
        segments.append(
            DocumentSegment(
                index=len(segments), kind="attachments", locator="attachments", text=listed
            )
        )

    return (
        "\n\n".join(sections),
        segments,
        {
            "subject": _flat(message.get("Subject")),
            "attachment_count": len(attachments),
            "attachment_names": attachments,
            "has_plain_part": message.get_body(preferencelist=("plain",)) is not None,
        },
    )


def _flat(value: object) -> str:
    """One line: a header can be folded across several, and often is."""
    return " ".join(str(value or "").split())


def _body(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""

    try:
        content = part.get_content()
    except Exception:  # noqa: BLE001 - a broken charset should not lose the headers
        return ""

    if part.get_content_type() == "text/html":
        try:
            return _from_html(content).strip()
        except UnreadableDocument:
            return ""

    return "\n".join(line.rstrip() for line in str(content).splitlines()).strip()
