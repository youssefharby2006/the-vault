"""Opening a reference, with every way in and every honest refusal."""

from __future__ import annotations

import io

import httpx
import pytest
from openpyxl import Workbook

from attachments.fetch import CannotOpen, Opener
from attachments.model import Reference
from clickup.client import AttachmentGone

UUID = "3c0bb85f-7bac-4f75-8276-6a44bfa45c29"


def xlsx_bytes(rows):
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def ref(provider, url, *, rid="r1", kind="link", found_in="description", title="", extension=""):
    return Reference(
        reference_id=rid, task_id="t1", task_url="https://app.clickup.com/t/t1", task_name="T",
        list_id="l", list_name="L", kind=kind, provider=provider, title=title, url=url,
        extension=extension, found_in=found_in,
    )


def opener_with(handler, **kwargs):
    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    return Opener(http=http, **kwargs)


class TestGoogle:
    def test_a_shared_sheet_is_exported_and_read_with_its_cells(self):
        def handler(request):
            assert request.url.path == "/spreadsheets/d/abc/export"
            assert request.url.params["format"] == "xlsx"
            return httpx.Response(200, content=xlsx_bytes([["Region", "Deals"], ["Gulf", 42]]),
                                  headers={"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                           "content-disposition": 'attachment; filename="Budget.xlsx"'})

        parsed = opener_with(handler).open(ref("google_sheets", "https://docs.google.com/spreadsheets/d/abc"))
        assert "Gulf" in parsed.content and "42" in parsed.content
        assert parsed.segments, "cell locators survive, the sanitizer wants them"

    def test_a_private_file_answers_with_a_sign_in_page_and_is_refused(self):
        def handler(request):
            return httpx.Response(200, content=b"<!DOCTYPE html><html>Sign in</html>",
                                  headers={"content-type": "text/html"})

        with pytest.raises(CannotOpen, match="requires Google sign-in"):
            opener_with(handler).open(ref("google_docs", "https://docs.google.com/document/d/abc"))

    def test_a_doc_export_is_plain_text(self):
        def handler(request):
            assert request.url.path == "/document/d/abc/export"
            return httpx.Response(200, content=b"The plan is three phases.", headers={"content-type": "text/plain"})

        parsed = opener_with(handler).open(ref("google_docs", "https://docs.google.com/document/d/abc"))
        assert "three phases" in parsed.content

    def test_a_drive_download_is_typed_from_its_bytes(self):
        def handler(request):
            return httpx.Response(200, content=xlsx_bytes([["a", "b"]]),
                                  headers={"content-type": "application/octet-stream"})

        parsed = opener_with(handler).open(ref("google_drive", "https://drive.google.com/file/d/xyz"))
        assert parsed.file_type in ("xlsx", ".xlsx") or "a" in parsed.content


class TestWeb:
    def test_a_page_is_reduced_to_its_text(self):
        html = b"""<html><head><title>Pricing</title></head><body><nav>menu menu</nav>
        <article><h1>Pricing</h1><p>The Professional tier costs 800 a month and includes workflows.</p>
        <p>Enterprise adds custom objects and sandboxes for larger teams.</p></article></body></html>"""

        def handler(request):
            return httpx.Response(200, content=html, headers={"content-type": "text/html; charset=utf-8"})

        parsed = opener_with(handler).open(ref("web", "https://www.example.com/pricing"))
        assert "Professional tier" in parsed.content and parsed.file_type == "html"

    def test_a_pdf_link_on_the_web_is_parsed_as_a_pdf(self):
        def handler(request):
            return httpx.Response(200, content=b"%PDF-1.4 not really", headers={"content-type": "application/pdf"})

        with pytest.raises(CannotOpen, match="could not be parsed as .pdf"):
            opener_with(handler).open(ref("web", "https://www.example.com/brief.pdf"))

    def test_dead_and_forbidden_links_say_so(self):
        for status, phrase in ((404, "dead link"), (403, "not accessible")):
            def handler(request, status=status):
                return httpx.Response(status)

            with pytest.raises(CannotOpen, match=phrase):
                opener_with(handler).open(ref("web", "https://www.example.com/x"))

    def test_a_server_error_is_retried_then_refused(self, monkeypatch):
        from ingestion_pipeline import retry
        monkeypatch.setattr(retry, "DEFAULT_BASE_DELAY", 0.0)
        monkeypatch.setattr(retry.time, "sleep", lambda s: None)
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(503)

        with pytest.raises(CannotOpen, match="HTTP 503"):
            opener_with(handler).open(ref("web", "https://www.example.com/x"))
        assert calls["n"] == 3


class TestASignInWall:
    """A private page redirects to its sign-in screen, which answers 200.

    It was read as the document, and the link reported as opened with nothing
    relevant in it: a file nobody could see, mistaken for one with nothing to say.
    """

    LOGIN = (b"<html><head><title>Sign in</title></head><body><main><h1>Sign in to your account</h1>"
             b"<p>Enter your email address and your password to continue to the portal.</p>"
             b"<p>Forgotten your password? We will send a reset link to your inbox.</p></main></body></html>")

    def redirected_to(self, location, page):
        def handler(request):
            if request.url.host == "www.example.com" and request.url.path == "/report":
                return httpx.Response(302, headers={"location": location})
            return httpx.Response(200, content=page, headers={"content-type": "text/html"})

        return opener_with(handler)

    @pytest.mark.parametrize("location", [
        "https://www.example.com/login?next=/report",
        "https://login.microsoftonline.com/common/oauth2/authorize?client_id=x",
    ])
    def test_a_redirect_to_a_sign_in_page_is_refused_not_read(self, location):
        with pytest.raises(CannotOpen, match="requires sign-in"):
            self.redirected_to(location, self.LOGIN).open(ref("web", "https://www.example.com/report"))

    def test_a_page_about_authentication_is_still_read(self):
        """Whole path segments: `authentication` is not `auth`."""
        article = (b"<html><body><article><h1>Private apps</h1><p>A private app authenticates with an access "
                   b"token that an account administrator creates in the settings.</p><p>Scopes decide which "
                   b"records it can read.</p></article></body></html>")
        opener = self.redirected_to("https://www.example.com/docs/apps/authentication/private-apps", article)
        assert "access token" in opener.open(ref("web", "https://www.example.com/report")).content


class TestUnreadable:
    def test_a_loom_or_figma_is_never_fetched(self):
        def handler(request):
            raise AssertionError("must not fetch")

        for provider, url in (("loom", "https://www.loom.com/share/x"), ("figma", "https://www.figma.com/design/k/n"),
                              ("hubspot_app", "https://app.hubspot.com/contacts/1/record/0-3/2")):
            with pytest.raises(CannotOpen, match="cannot be read as text"):
                opener_with(handler).open(ref(provider, url))


class FakeClickUp:
    def __init__(self, data=None, gone=False):
        self.data = data
        self.gone = gone
        self.calls = []

    def download_attachment(self, task_id, attachment_id, *, max_bytes=None):
        self.calls.append((task_id, attachment_id))
        if self.gone:
            raise AttachmentGone("gone")
        return self.data


class TestClickUp:
    def test_a_listed_file_is_downloaded_through_the_connector(self):
        client = FakeClickUp(data=xlsx_bytes([["k", "v"], ["leads", 7]]))
        opener = Opener(clickup_client=client, http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
        parsed = opener.open(ref("clickup", f"https://t1.p.clickup-attachments.com/t1/{UUID}/data.xlsx",
                                 rid=f"{UUID}.xlsx", kind="file", found_in="attachments", title="data.xlsx", extension="xlsx"))
        assert "leads" in parsed.content
        assert client.calls == [("t1", f"{UUID}.xlsx")]

    def test_a_vanished_file_says_so(self):
        opener = Opener(clickup_client=FakeClickUp(gone=True), http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
        with pytest.raises(CannotOpen, match="no longer on the task"):
            opener.open(ref("clickup", "https://t1.p.clickup-attachments.com/t1/x/data.xlsx",
                            rid=f"{UUID}.xlsx", kind="file", found_in="attachments", extension="xlsx"))

    def test_a_file_pasted_in_a_comment_is_fetched_by_its_link_with_the_token(self):
        seen = {}

        def handler(request):
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(200, content=b"plain notes about the migration", headers={"content-type": "text/plain"})

        opener = opener_with(handler, clickup_client=None, clickup_token="pk_secret")
        parsed = opener.open(ref("clickup", f"https://t1.p.clickup-attachments.com/t1/{UUID}/notes.txt",
                                 rid="link:abc", kind="file", found_in="comment", title="notes.txt", extension="txt"))
        assert "migration" in parsed.content and seen["auth"] == "pk_secret"

    def test_an_unreadable_type_names_the_readable_ones(self):
        """A .png needs OCR, which is a project rather than a reader."""
        opener = Opener(clickup_client=FakeClickUp(data=b"x" * 10), http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
        with pytest.raises(CannotOpen, match="\\.png files cannot be read; readable types are"):
            opener.open(ref("clickup", "https://t1.p.clickup-attachments.com/t1/x/shot.png",
                            rid=f"{UUID}.png", kind="file", found_in="attachments", extension="png"))

    def test_bytes_that_are_not_the_claimed_type_are_refused(self):
        opener = Opener(clickup_client=FakeClickUp(data=b"<html>login</html>" + b"x" * 100), http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
        with pytest.raises(CannotOpen, match="not a real .pdf file"):
            opener.open(ref("clickup", "https://t1.p.clickup-attachments.com/t1/x/r.pdf",
                            rid=f"{UUID}.pdf", kind="file", found_in="attachments", extension="pdf"))


class TestTextShapedLinks:
    def test_a_markdown_link_is_read_as_markdown(self):
        def handler(request):
            return httpx.Response(200, headers={"content-type": "text/markdown"}, content=b"# Notes\n\nbody")

        parsed = opener_with(handler).open(ref("web", "https://x.y/notes.md"))
        assert parsed.file_type == "md" and parsed.content == "# Notes\n\nbody"

    def test_a_json_link_is_fenced(self):
        def handler(request):
            return httpx.Response(200, headers={"content-type": "application/json"}, content=b'{"a": 1}')

        parsed = opener_with(handler).open(ref("web", "https://x.y/data.json"))
        assert parsed.content == '{"a": 1}', "the model is handed the file, not a page for the index"

    def test_binary_bytes_under_a_text_name_are_refused(self):
        def handler(request):
            return httpx.Response(200, headers={"content-type": "application/octet-stream"}, content=b"\x00\x01\x02")

        with pytest.raises(CannotOpen, match="not text"):
            opener_with(handler).open(ref("web", "https://x.y/script.py"))


class TestTransientVersusPermanent:
    def test_a_server_error_is_transient(self, monkeypatch):
        from ingestion_pipeline import retry
        monkeypatch.setattr(retry, "DEFAULT_BASE_DELAY", 0.0)
        monkeypatch.setattr(retry.time, "sleep", lambda s: None)

        with pytest.raises(CannotOpen) as caught:
            opener_with(lambda request: httpx.Response(503)).open(ref("web", "https://www.example.com/x"))
        assert caught.value.transient is True

    def test_a_throttled_fetch_is_transient(self, monkeypatch):
        """A 429 is Google throttling an export, not a verdict on the file.
        Read as one, the poll skipped a newly linked file for good."""
        from ingestion_pipeline import retry
        monkeypatch.setattr(retry, "DEFAULT_BASE_DELAY", 0.0)
        monkeypatch.setattr(retry.time, "sleep", lambda s: None)

        for reference in (ref("web", "https://www.example.com/x"),
                          ref("google_docs", "https://docs.google.com/document/d/abc")):
            with pytest.raises(CannotOpen) as caught:
                opener_with(lambda request: httpx.Response(429)).open(reference)
            assert caught.value.transient is True, reference.provider

    def test_a_dead_link_and_a_private_file_are_verdicts(self):
        for status in (404, 403):
            with pytest.raises(CannotOpen) as caught:
                opener_with(lambda request, status=status: httpx.Response(status)).open(
                    ref("web", "https://www.example.com/x")
                )
            assert caught.value.transient is False

    def test_the_poll_can_ask_for_the_full_length(self, monkeypatch):
        from attachments import config as attachments_config
        monkeypatch.setattr(attachments_config, "MAX_CHARS", 5)

        def handler(request):
            return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"0123456789")

        cut = opener_with(handler).open(ref("web", "https://x.y/a.txt"))
        whole = opener_with(handler).open(ref("web", "https://x.y/a.txt"), apply_ceiling=False)
        assert len(cut.content) == 5 and whole.content == "0123456789"


class TestAPrivateGoogleFile:
    """The common failure on this route deserves the message written for it.

    Google's export endpoint answers 401 for a document that is not shared, and
    the status was raised before the body was looked at, so the reader only
    ever said "is not accessible (HTTP 401)". That tells the person nothing
    they can do about it.
    """

    def refuse_with(self, status: int):
        def handler(request):
            return httpx.Response(status, content=b"")

        return opener_with(handler)

    @pytest.mark.parametrize("status", [401, 403])
    def test_a_refused_export_says_to_share_the_file(self, status):
        with pytest.raises(CannotOpen, match="share the file with anyone who has the link"):
            self.refuse_with(status).open(
                ref("google_docs", "https://docs.google.com/document/d/abc")
            )

    def test_a_deleted_document_still_says_it_is_a_dead_link(self):
        """404 is a different thing and must not be reported as unshared."""
        with pytest.raises(CannotOpen, match="dead link"):
            self.refuse_with(404).open(
                ref("google_docs", "https://docs.google.com/document/d/abc")
            )

    def test_a_sign_in_page_with_a_200_still_says_the_same_thing(self):
        def handler(request):
            return httpx.Response(
                200, content=b"<!DOCTYPE html><html>Sign in</html>",
                headers={"content-type": "text/html"},
            )

        with pytest.raises(CannotOpen, match="share the file with anyone who has the link"):
            opener_with(handler).open(
                ref("google_docs", "https://docs.google.com/document/d/abc")
            )

    def test_a_401_on_another_route_keeps_the_plain_message(self):
        """Only a Google export endpoint means "not shared" by a 401."""
        with pytest.raises(CannotOpen, match="is not accessible"):
            self.refuse_with(401).open(ref("web", "https://example.com/report.pdf"))
