"""Custom field rendering (2026-09-15).

Every value shape here was measured against the live workspace, because none
of them is what the field type suggests: a drop_down stores an orderindex int,
labels store option id strings, users store dicts, dates store epoch ms.

No network and no database.
"""

from __future__ import annotations

import pytest

from clickup import config, fields


def drop_down(name="Skill Tier", value=1):
    return {
        "name": name,
        "type": "drop_down",
        "value": value,
        "type_config": {
            "options": [
                {"id": "opt-a", "name": "Tier 1", "orderindex": 0, "color": None},
                {"id": "opt-b", "name": "Tier 2", "orderindex": 1, "color": None},
            ]
        },
    }


def labels(name="Type of Work", value=("lab-1", "lab-2")):
    return {
        "name": name,
        "type": "labels",
        "value": list(value),
        "type_config": {
            "options": [
                {"id": "lab-1", "label": "Migration", "orderindex": 0},
                {"id": "lab-2", "label": "Reporting/Dashboard", "orderindex": 1},
                {"id": "lab-3", "label": "Training", "orderindex": 2},
            ]
        },
    }


class TestValueShapes:
    def test_a_drop_down_resolves_by_orderindex(self):
        assert fields.render_value(drop_down(value=1)) == "Tier 2"

    def test_a_drop_down_also_resolves_by_id(self):
        """Belt and braces: the shape differs between endpoints."""
        assert fields.render_value(drop_down(value="opt-a")) == "Tier 1"

    def test_labels_resolve_by_option_id_and_join(self):
        assert fields.render_value(labels()) == "Migration, Reporting/Dashboard"

    def test_users_render_names_and_never_emails(self):
        field = {
            "name": "CEM Owner",
            "type": "users",
            "value": [
                {"username": "Sara Nasr", "email": "sara@meticulosity.ae", "id": 1},
                {"username": "Omar Adly", "email": "omar@meticulosity.ae", "id": 2},
            ],
        }
        rendered = fields.render_value(field)
        assert rendered == "Sara Nasr, Omar Adly"
        assert "@" not in rendered, "an address travels to Claude and answers nothing"

    def test_a_date_becomes_a_plain_day(self):
        # 1789353122717 ms is 2026-09-14 UTC
        assert fields.render_value({"name": "Request Date", "type": "date",
                                    "value": "1789353122717"}) == "2026-09-14"

    def test_a_scalar_is_passed_through(self):
        assert fields.render_value(
            {"name": "HubSpot Portal ID", "type": "short_text", "value": "  48291034 "}
        ) == "48291034"

    @pytest.mark.parametrize("value", [None, "", [], {}])
    def test_an_empty_value_renders_nothing(self, value):
        assert fields.render_value({"name": "End Client", "type": "short_text",
                                    "value": value}) == ""

    def test_a_field_with_no_value_key_renders_nothing(self):
        assert fields.render_value({"name": "End Client", "type": "short_text"}) == ""


class TestWhatIsNeverRendered:
    @pytest.mark.parametrize(
        "name", ["Access & Credentials", "access and credentials", "ACCESSCREDENTIALS"]
    )
    def test_the_credentials_field_is_dropped_however_it_is_spelled(self, name):
        rendered = fields.rendered_fields(
            [{"name": name, "type": "text", "value": "portal login: admin/hunter2"}]
        )
        assert rendered == [], "client portal logins are permanently out of scope"

    def test_a_formula_field_is_skipped(self):
        """Derived and self-recomputing: indexing it re-embeds for nothing."""
        rendered = fields.rendered_fields(
            [{"name": "Budget Status", "type": "formula", "value": "On budget"}]
        )
        assert rendered == []

    def test_a_denylisted_field_is_skipped(self, monkeypatch):
        monkeypatch.setattr(config, "FIELD_DENYLIST", frozenset({"requesteremail"}))
        rendered = fields.rendered_fields(
            [{"name": "Requester Email", "type": "email", "value": "x@y.com"}]
        )
        assert rendered == []

    def test_an_unreadable_field_does_not_cost_the_document(self):
        """One odd field must not take the whole page down with it."""
        rendered = fields.rendered_fields(
            ["not a dict", {"no name": True}, drop_down(value=0)]
        )
        assert rendered == [("Skill Tier", "Tier 1")]


class TestHeaderAndMetadata:
    def test_header_lines_read_as_name_colon_value(self):
        assert fields.header_lines([drop_down(value=0)]) == ["Skill Tier: Tier 1"]

    def test_metadata_keys_are_prefixed_and_normalised(self):
        meta = fields.metadata([drop_down(name="Skill Tier", value=0)])
        assert meta == {"clickup_field_skilltier": "Tier 1"}

    def test_order_is_the_order_clickup_sent(self):
        got = fields.header_lines([
            drop_down(name="Skill Tier", value=0),
            labels(name="Type of Work", value=["lab-3"]),
        ])
        assert got == ["Skill Tier: Tier 1", "Type of Work: Training"]

    def test_a_non_list_payload_is_survivable(self):
        assert fields.rendered_fields(None) == []
        assert fields.header_lines("nonsense") == []
        assert fields.metadata(42) == {}
