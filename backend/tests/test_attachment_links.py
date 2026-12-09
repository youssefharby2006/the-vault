"""Recognising and normalising the links a task carries."""

from __future__ import annotations

from attachments import links


class TestExtraction:
    def test_links_are_pulled_out_of_prose_without_their_punctuation(self):
        text = ("See https://docs.google.com/spreadsheets/d/abc_123/edit#gid=0, "
                "and (https://www.loom.com/share/xyz?sid=1). Done.")
        assert links.extract_urls(text) == [
            "https://docs.google.com/spreadsheets/d/abc_123",
            "https://www.loom.com/share/xyz",
        ]

    def test_the_same_link_spelled_twice_is_one_link(self):
        text = ("https://docs.google.com/spreadsheets/d/abc/edit?usp=sharing "
                "https://docs.google.com/spreadsheets/d/abc/edit#gid=5")
        assert links.extract_urls(text) == ["https://docs.google.com/spreadsheets/d/abc"]

    def test_a_markdown_link_keeps_only_the_target(self):
        text = "[the brief](https://example.com/brief.pdf) says so"
        assert links.extract_urls(text) == ["https://example.com/brief.pdf"]

    def test_clickups_autolinked_words_are_not_links(self):
        """The editor links a scope name or a filename as if it were a site."""
        text = ("Checks scopes: crm.objects.contacts, [crm.objects.deals](http://crm.objects.deals), "
                "[crm.schemas.read](http://crm.schemas.read). Bugs in [bugs.md](http://bugs.md/).")
        assert links.extract_urls(text) == []

    def test_a_link_someone_labelled_with_a_host_still_counts_when_it_has_a_path(self):
        text = "[example.com](https://example.com/brief.pdf)"
        assert links.extract_urls(text) == ["https://example.com/brief.pdf"]

    def test_a_bare_link_to_a_site_is_still_a_link(self):
        assert links.extract_urls("see https://example.com") == ["https://example.com/"]

    def test_no_links_is_an_empty_list(self):
        assert links.extract_urls("nothing here") == []
        assert links.extract_urls("") == []


class TestWhatTheTextCallsALink:
    """Found live: "the shared reference doc on the Adatum task" found the
    description naming the doc and never the doc, whose chunks did not carry
    the name the task gave it."""

    DOC = "https://docs.google.com/document/d/1abc/edit?usp=sharing"

    def test_the_words_before_it_on_its_line(self):
        text = f"## Links\n\n- Shared reference doc: {self.DOC}\n- Other: https://x.example/y"
        assert links.link_label(text, self.DOC) == "Shared reference doc"

    def test_clickups_url_wrapping_does_not_hide_the_words_before_it(self):
        """ClickUp stores a pasted link as `[url](url)`."""
        text = f"- Shared reference doc: [{self.DOC}]({self.DOC})"
        assert links.link_label(text, self.DOC) == "Shared reference doc"

    def test_a_markdown_label(self):
        assert links.link_label(f"see [Kickoff notes]({self.DOC}) first", self.DOC) == "Kickoff notes"

    def test_clickups_preview_block_is_not_a_label(self):
        """The only words in it are the host."""
        text = f"[\n\ndocs.google.com\n\n{self.DOC}\n\n]({self.DOC})"
        assert links.link_label(text, self.DOC) == ""

    def test_a_bare_link_has_no_label(self):
        assert links.link_label(self.DOC, self.DOC) == ""
        assert links.link_label("", self.DOC) == ""

    def test_the_same_file_spelled_differently_still_matches(self):
        text = "- Brief: https://docs.google.com/document/d/1abc/edit#heading=h.x"
        assert links.link_label(text, self.DOC) == "Brief"

    def test_another_link_on_the_page_is_not_this_one(self):
        text = f"- Notes: https://x.example/notes\n- Plan: {self.DOC}"
        assert links.link_label(text, self.DOC) == "Plan"

    def test_a_long_sentence_is_cut_short(self):
        text = "word " * 60 + self.DOC
        assert len(links.link_label(text, self.DOC)) <= links.LABEL_MAX_CHARS


class TestExtractionEdges:
    def test_no_links_is_still_an_empty_list(self):
        assert links.extract_urls("nothing here") == []
        assert links.extract_urls("") == []


class TestNormalisation:
    def test_a_clickup_download_link_loses_its_signature(self):
        url = ("https://t36010450.p.clickup-attachments.com/t36010450/"
               "3c0bb85f-7bac-4f75-8276-6a44bfa45c29/report.pdf?Signature=abc&Expires=1")
        assert links.normalize_url(url) == (
            "https://t36010450.p.clickup-attachments.com/t36010450/"
            "3c0bb85f-7bac-4f75-8276-6a44bfa45c29/report.pdf"
        )

    def test_a_drive_file_link_is_canonical(self):
        assert links.normalize_url("https://drive.google.com/file/d/FILE1/view?usp=sharing") == (
            "https://drive.google.com/file/d/FILE1"
        )
        assert links.normalize_url("https://drive.google.com/open?id=FILE1") == (
            "https://drive.google.com/file/d/FILE1"
        )

    def test_an_ordinary_link_keeps_its_query_and_loses_its_fragment(self):
        assert links.normalize_url("https://Example.com/a?b=1#top") == "https://example.com/a?b=1"

    def test_figma_keeps_the_node_it_points_at(self):
        url = "https://www.figma.com/design/KEY/Name?node-id=1-2"
        assert links.normalize_url(url) == url


class TestGoogleShapes:
    """Spellings of a Google address that are not the editor's `/d/<id>`."""

    def test_published_files_and_forms_keep_their_own_ids(self):
        """Every one of them collapsed to `/d/e`: one reference for all."""
        text = ("https://docs.google.com/forms/d/e/1FAIpQLSabc123/viewform?usp=sf_link "
                "https://docs.google.com/forms/d/e/1FAIpQLSxyz789/viewform")
        assert links.extract_urls(text) == [
            "https://docs.google.com/forms/d/e/1FAIpQLSabc123/viewform",
            "https://docs.google.com/forms/d/e/1FAIpQLSxyz789/viewform",
        ]

    def test_a_published_link_keeps_what_selects_the_page(self):
        assert links.normalize_url(
            "https://docs.google.com/spreadsheets/d/e/2PACX-1vTaaa/pubhtml?gid=0&single=true&usp=sharing#top"
        ) == "https://docs.google.com/spreadsheets/d/e/2PACX-1vTaaa/pubhtml?gid=0&single=true"
        assert links.normalize_url("https://docs.google.com/document/d/e/2PACX-1vRbbb/pub") == (
            "https://docs.google.com/document/d/e/2PACX-1vRbbb/pub"
        )

    def test_a_published_file_is_a_web_page_with_no_export_id(self):
        """The export endpoints do not take a 2PACX id; asked for `e`, they 404."""
        for url in ("https://docs.google.com/spreadsheets/d/e/2PACX-1vTaaa/pubhtml",
                    "https://docs.google.com/document/d/e/2PACX-1vRbbb/pub",
                    "https://docs.google.com/forms/d/e/1FAIpQLSabc123/viewform"):
            assert links.classify(url) == ("web", "link"), url
            assert links.google_id(url) is None, url

    def test_the_multi_account_spelling_is_the_same_file(self):
        """`/u/1/` was a web page with its own row, never the export."""
        assert links.normalize_url("https://docs.google.com/spreadsheets/u/1/d/abc/edit#gid=0") == (
            links.normalize_url("https://docs.google.com/spreadsheets/d/abc/edit")
        ) == "https://docs.google.com/spreadsheets/d/abc"
        doc = links.normalize_url("https://docs.google.com/document/u/0/d/abc/edit?usp=sharing")
        assert doc == "https://docs.google.com/document/d/abc"
        assert links.classify("https://docs.google.com/document/u/0/d/abc/edit") == ("google_docs", "link")
        assert links.normalize_url("https://drive.google.com/file/u/0/d/xyz/view?usp=sharing") == (
            "https://drive.google.com/file/d/xyz"
        )
        assert links.google_id("https://docs.google.com/spreadsheets/u/1/d/abc/edit") == "abc"
        assert links.google_id("https://drive.google.com/file/u/0/d/xyz/view") == "xyz"


class TestClassification:
    def test_hosts_map_to_providers(self):
        cases = {
            "https://t1.p.clickup-attachments.com/t1/uuid/x.xlsx": ("clickup", "file"),
            "https://app.clickup.com/t/868j1zcc7": ("clickup_app", "link"),
            "https://docs.google.com/spreadsheets/d/abc": ("google_sheets", "link"),
            "https://docs.google.com/document/d/abc": ("google_docs", "link"),
            "https://docs.google.com/presentation/d/abc": ("google_slides", "link"),
            "https://drive.google.com/file/d/abc": ("google_drive", "link"),
            "https://www.loom.com/share/abc": ("loom", "link"),
            "https://www.figma.com/design/abc/x": ("figma", "link"),
            "https://app.hubspot.com/contacts/1234567/record/0-3/987": ("hubspot_app", "link"),
            "https://app-eu1.hubspot.com/contacts/1/record/0-1/2": ("hubspot_app", "link"),
            "https://knowledge.hubspot.com/workflows/create-workflows": ("web", "link"),
            "https://www.ezdihar.com/page": ("web", "link"),
        }
        for url, expected in cases.items():
            assert links.classify(url) == expected, url

    def test_the_uuid_is_read_from_a_clickup_link_and_an_attachment_id(self):
        uuid = "3c0bb85f-7bac-4f75-8276-6a44bfa45c29"
        assert links.clickup_file_uuid(
            f"https://t36010450.p.clickup-attachments.com/t36010450/{uuid}/report.pdf"
        ) == uuid
        assert links.uuid_prefix(f"{uuid}.png") == uuid
        assert links.uuid_prefix("report.pdf") is None
        assert links.clickup_file_uuid("https://docs.google.com/spreadsheets/d/abc") is None

    def test_google_ids_are_read_from_every_google_shape(self):
        assert links.google_id("https://docs.google.com/spreadsheets/d/abc_1") == "abc_1"
        assert links.google_id("https://drive.google.com/file/d/xyz") == "xyz"
        assert links.google_id("https://example.com/") is None

    def test_a_link_reference_id_is_scoped_to_its_task(self):
        one = links.link_reference_id("task-a", "https://x.y/z")
        two = links.link_reference_id("task-b", "https://x.y/z")
        assert one != two
        assert one.startswith("link:") and len(one) == len("link:") + 32
        assert links.link_reference_id("task-a", "https://x.y/z") == one

    def test_a_record_in_a_hubspot_portal_is_kept_and_never_opened(self):
        from attachments.model import PROVIDER_LABELS, READABLE_PROVIDERS

        assert "hubspot_app" not in READABLE_PROVIDERS
        assert PROVIDER_LABELS["hubspot_app"] == "HubSpot record"

    def test_filenames_are_decoded(self):
        url = "https://t1.p.clickup-attachments.com/t1/uuid/segmentation%20roadmap.drawio"
        assert links.filename_from_url(url) == "segmentation roadmap.drawio"
