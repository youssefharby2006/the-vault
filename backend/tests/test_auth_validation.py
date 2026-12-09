"""The rules a submitted value must satisfy.

Pure functions, no database, no server. These are the cases that would
otherwise be discovered by a person who could not create an account, and the
ones that keep the browser copy in frontend/src/lib/auth/validation.ts honest.
"""

from __future__ import annotations

import pytest

from auth import config, validation
from auth.validation import ValidationError


class TestEmail:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("dev@example.com", "dev@example.com"),
            ("  dev@example.com  ", "dev@example.com"),
            ("Dev@Example.COM", "dev@example.com"),
            ("first.last+tag@sub.example.co.uk", "first.last+tag@sub.example.co.uk"),
        ],
    )
    def test_accepts_and_normalises(self, raw, expected):
        assert validation.normalise_email(raw).address == expected

    def test_case_folding_is_what_stops_two_accounts_for_one_person(self):
        """The reason the whole address is folded, not just the domain."""
        assert (
            validation.normalise_email("Sam@example.com").address
            == validation.normalise_email("sam@example.com").address
        )

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "no-at-sign",
            "@example.com",
            "dev@",
            "dev@localhost",  # no dot, so no public domain
            "dev@example.c",  # final label too short
            "dev name@example.com",  # space
            "dev@exa mple.com",
            "dev@@example.com",
            "dev@example..com",
            "dev@-example.com",
            "dev@example.com\nBcc: someone@else.com",  # header injection shape
            None,
            42,
        ],
    )
    def test_rejects(self, raw):
        with pytest.raises(ValidationError) as caught:
            validation.normalise_email(raw)
        assert caught.value.field == "email"

    def test_rejects_an_address_past_the_length_limit(self):
        long_local = "a" * 250
        with pytest.raises(ValidationError):
            validation.normalise_email(f"{long_local}@example.com")

    def test_rejects_a_local_part_past_its_own_limit(self):
        with pytest.raises(ValidationError):
            validation.normalise_email("a" * 65 + "@example.com")

    def test_splits_the_domain_out(self):
        parsed = validation.normalise_email("dev@meticulosity.ae")
        assert parsed.local_part == "dev"
        assert parsed.domain == "meticulosity.ae"


class TestAllowedDomain:
    def test_accepts_a_listed_domain(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({"example.com"}))
        validation.require_allowed_domain(validation.normalise_email("a@example.com"))

    def test_refuses_an_unlisted_domain(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({"example.com"}))
        with pytest.raises(ValidationError) as caught:
            validation.require_allowed_domain(validation.normalise_email("a@gmail.com"))
        assert "company email" in caught.value.message

    def test_refuses_a_subdomain_that_was_not_listed(self, monkeypatch):
        """A domain does not imply its subdomains. Anyone who can create one
        could otherwise mint themselves an account."""
        monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({"example.com"}))
        with pytest.raises(ValidationError):
            validation.require_allowed_domain(
                validation.normalise_email("a@mail.example.com")
            )

    def test_an_empty_allowlist_refuses_everything(self, monkeypatch):
        """The control's whole job is to say no, so unconfigured means no."""
        monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset())
        with pytest.raises(ValidationError):
            validation.require_allowed_domain(validation.normalise_email("a@example.com"))

    @pytest.mark.parametrize("address", ["a@gmail.com", "a@mail.example.com"])
    def test_a_star_admits_any_address(self, monkeypatch, address):
        """Opening signups to everyone is written out, never inferred."""
        monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({"*"}))
        validation.require_allowed_domain(validation.normalise_email(address))

    def test_a_star_wins_over_listed_domains(self, monkeypatch):
        monkeypatch.setattr(
            config, "ALLOWED_EMAIL_DOMAINS", frozenset({"*", "example.com"})
        )
        validation.require_allowed_domain(validation.normalise_email("a@gmail.com"))


class TestName:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Youssef Harby", "Youssef Harby"),
            ("  Youssef   Harby  ", "Youssef Harby"),
            ("Youssef\tHarby", "Youssef Harby"),
            ("Ada", "Ada"),
            ("Zoë Müller-O'Brien", "Zoë Müller-O'Brien"),
        ],
    )
    def test_accepts_and_tidies(self, raw, expected):
        assert validation.normalise_name(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        ["", " ", "A", "x" * 81, "<script>alert(1)</script>", 'quote"inside', None],
    )
    def test_rejects(self, raw):
        with pytest.raises(ValidationError) as caught:
            validation.normalise_name(raw)
        assert caught.value.field == "fullName"

    def test_rejects_a_control_character(self):
        with pytest.raises(ValidationError):
            validation.normalise_name("Ada\x00Lovelace")


class TestPassword:
    def test_accepts_a_reasonable_one(self):
        assert validation.check_password("CorrectHorse42") == "CorrectHorse42"

    def test_returns_the_password_unchanged(self):
        """Not normalised. The same keystrokes must keep matching forever."""
        raw = "  Leading And Trailing 42  "
        assert validation.check_password(raw) == raw

    @pytest.mark.parametrize(
        "raw,fragment",
        [
            ("Short1A", "12 characters"),
            ("alllowercase42", "capital"),
            ("ALLUPPERCASE42", "lower-case"),
            ("NoDigitsInHereAtAll", "number"),
            ("x" * 129, "128"),
            (None, "Choose a password"),
        ],
    )
    def test_rejects(self, raw, fragment):
        with pytest.raises(ValidationError) as caught:
            validation.check_password(raw)
        assert fragment in caught.value.message

    def test_rejects_a_blocklisted_password(self):
        with pytest.raises(ValidationError) as caught:
            validation.check_password("Password1234")
        assert "guess" in caught.value.message

    def test_rejects_the_email_local_part(self):
        """The first thing tried by anyone who knows the address format."""
        email = validation.normalise_email("youssef@example.com")
        with pytest.raises(ValidationError) as caught:
            validation.check_password("Youssef12345", email=email)
        assert "email address" in caught.value.message

    def test_a_short_local_part_does_not_ban_half_the_dictionary(self):
        """'a@x.com' must not make every password containing 'a' invalid."""
        email = validation.normalise_email("ab@example.com")
        validation.check_password("Absolutely42x", email=email)


class TestStrength:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("short", 0),
            ("Password1234", 1),
            ("Password1234!", 2),
            ("CorrectHorseBattery42!", 4),
        ],
    )
    def test_scores(self, raw, expected):
        assert validation.password_strength(raw) == expected

    def test_is_advisory_only(self):
        """A strong score never admits a password check_password refuses."""
        assert validation.password_strength("password1234!!!!") >= 2
        with pytest.raises(ValidationError):
            validation.check_password("password1234!!!!")
