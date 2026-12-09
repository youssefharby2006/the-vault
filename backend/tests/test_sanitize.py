"""Sanitization, including the leak gate.

The gate is the point of this file. The PRD makes a confidential-token leak an
absolute failure, so these are not "does it mostly work" tests: a planted
identifier appearing in outbound text is a failing test, and the pipeline is
expected to refuse rather than degrade.

The local model is faked. What is being tested is the pipeline around it -
substitution order, the registry, residue verification and the outbound checks -
because those are deterministic and are what turns a probabilistic detector into
a fail-closed one.
"""

import unittest

from LLM.model import GenerationResponse
from sanitize import patterns
from sanitize.detector import SemanticDetector
from sanitize.model import Entity, SanitizationFailure
from sanitize.registry import EntityRegistry
from sanitize.service import SanitizationService
from sanitize.verify import find_residue, substitute, unsafe_tokens


class FakeLocalModel:
    """Stands in for the on-machine model. Returns scripted detections."""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0
        self.saw = []

    def generate(self, request):
        self.calls += 1
        self.saw.append(request.messages[-1].content)
        payload = (
            self.payloads.pop(0)
            if self.payloads
            else '{"entities": []}'
        )
        return GenerationResponse(
            text=payload,
            model="fake-local",
            input_tokens=0,
            output_tokens=0,
            finish_reason="stop",
        )

    def stream(self, request):
        yield ""

    def health(self):
        return True


def service_with(payloads, registry=None):
    model = FakeLocalModel(payloads)
    return (
        SanitizationService(
            model_server=model,
            registry=EntityRegistry() if registry is None else registry,
            detector=SemanticDetector(model),
        ),
        model,
    )


CLIENT_PAYLOAD = (
    '{"entities": ['
    '{"text": "Northwind Traders LLC", "kind": "client"},'
    '{"text": "Sara Malik", "kind": "person"}'
    ']}'
)


class PatternTests(unittest.TestCase):
    def test_public_products_are_never_matched(self):
        text = (
            "The stack is HubSpot, Salesforce, Google Ads, AWS, Slack, "
            "Zapier and Microsoft Excel."
        )
        self.assertEqual(patterns.detect(text), [])

    def test_hubspot_is_not_split_by_the_identifier_rule(self):
        # "hub" is a label word for portal identifiers, and an earlier version
        # matched the "Hub" in "HubSpot" and replaced "Spot".
        found = [entity.text for entity in patterns.detect("HubSpot workflows")]
        self.assertEqual(found, [])

    def test_ordinary_words_after_a_label_are_not_identifiers(self):
        self.assertEqual(patterns.detect("The client name is on file."), [])

    def test_labelled_identifier_is_matched_without_its_label(self):
        found = patterns.detect("See portal 4419 for details.")
        self.assertEqual([(e.kind, e.text) for e in found], [("identifier", "4419")])

    def test_dates_and_costs_are_not_phone_numbers(self):
        self.assertEqual(patterns.detect("Due 2026 09 30, cost 1 250 4000"), [])

    def test_emails_and_keys_are_matched(self):
        found = {e.kind for e in patterns.detect(
            "mail a@b.co and rotate pat-eu1-9f3a2b7c-1122"
        )}
        self.assertEqual(found, {"email", "identifier"})

    def test_a_pasted_gateway_credential_block_is_caught_line_by_line(self):
        # Found live in the indexed corpus on 2026-09-16. API_KEY_RE matches
        # none of these and LABELLED_ID_RE caught only the two with "ID" in the
        # label, so a transaction key and a client key were reaching the writer.
        text = (
            "Authorize.net Sandbox credentials:\n"
            "API Login ID: 63PpM7VSCrb\n"
            "Transaction Key: 224Nh69bzQbM76Y4\n"
            "Public Client Key: 9zykAAAA"
        )
        found = {entity.text for entity in patterns.detect(text)}
        for secret in ("63PpM7VSCrb", "224Nh69bzQbM76Y4", "9zykAAAA"):
            self.assertIn(secret, found, f"{secret} would travel to the writer")

    def test_a_client_named_by_its_field_is_caught(self):
        # The gap real data kept finding: a two-letter client code carries no
        # digit, is not a word, and reaches the client-name list only if
        # somebody remembered. VF and KM went out on 2026-09-21, CM on
        # 2026-09-22. The label is evidence the text itself provides.
        for line, value in (
            ("Folder: CM", "CM"),
            ("Folder: BLUESM", "BLUESM"),
            ("End Client: Northwind Traders LLC", "Northwind Traders LLC"),
            ("Agency: ALM", "ALM"),
            ("Client: Acme", "Acme"),
        ):
            found = {e.text for e in patterns.detect(line)}
            self.assertIn(value, found, line)

    def test_the_client_label_registers_as_a_client(self):
        """[[CLIENT_1]] reads as the thing it stands for; [[ID_1]] does not."""
        found = {(e.kind, e.text) for e in patterns.detect("Folder: CM")}
        self.assertIn(("client", "CM"), found)

    def test_a_process_folder_is_not_a_client(self):
        """Measured on 179 real pages: 5 of 31 folder values were process
        folders, not clients. Redacting them costs the writer context, and a
        client entity is split into tokens, so "Onboarding" and "Inbound"
        would start disappearing from the body text."""
        for line in (
            "Folder: Inbound Marketing",
            "Folder: Client Onboarding",
            "Folder: Employee Onboarding",
            "Folder: Inbound/SummitBound",
        ):
            self.assertEqual(patterns.detect(line), [], line)

    def test_a_named_party_field_takes_the_whole_value(self):
        """The shape rule is for `Folder` only: these fields exist to name a
        party, so the value is taken whatever shape it has."""
        found = {e.text for e in patterns.detect("End Client: Northwind Traders LLC")}
        self.assertIn("Northwind Traders LLC", found)

    def test_the_project_line_is_left_alone(self):
        """A list name is a descriptive title far more often than a party, and
        the real client names among them are caught by the encoder."""
        self.assertEqual(patterns.detect("Project: HTP Task List"), [])

    def test_the_word_client_in_prose_is_not_a_label(self):
        for text in (
            "The client asked for a workflow.",
            "Ask the client: do they want this?",
            "client",
        ):
            self.assertEqual(patterns.detect(text), [], text)

    def test_an_empty_field_matches_nothing(self):
        self.assertEqual(patterns.detect("Folder: "), [])

    def test_a_signature_key_is_caught_by_both_layers(self):
        # Found live in the corpus on 2026-09-16 and missed by the detector AND
        # by the outbound sweep: a real payment gateway's request-signing secret
        # would have gone to the writer intact. The lesson is in the assertion
        # on unsafe_tokens: a label the detector misses must still refuse.
        line = (
            "Signature Key: "
            "7B2705C96132B0B6A5B6D6BAB3BEBB404CCF6C6F75D4A25EC515939FB1F755D4"
        )
        found = {entity.text for entity in patterns.detect(line)}
        self.assertIn(
            "7B2705C96132B0B6A5B6D6BAB3BEBB404CCF6C6F75D4A25EC515939FB1F755D4",
            found,
        )
        self.assertIn("labelled credential", unsafe_tokens(line))

    def test_a_substituted_credential_passes_the_outbound_sweep(self):
        # The point of the gate is to let sanitized text through. A placeholder
        # contains a digit, so a value rule matching "4+ chars with a digit"
        # matches [[ID_9]] itself and refuses text that was correctly cleaned.
        # Same bug as the residue check's, which refused nearly every ClickUp
        # prompt before placeholders were masked there too.
        self.assertEqual(
            unsafe_tokens("Transaction Key: [[ID_9]] and Signature Key: [[ID_4]]"),
            [],
            "a correctly sanitized prompt must not be refused",
        )

    def test_merchant_and_login_ids_do_not_rely_on_the_bare_id_rule(self):
        # Both were caught only because LABELLED_ID_RE matches the word "ID",
        # and the outbound sweep missed both. Named explicitly now.
        for line in ("Merchant ID:  800000274665", "API Login ID: 638efF86PRE7"):
            self.assertIn("labelled credential", unsafe_tokens(line), line)

    def test_a_labelled_password_and_username_are_caught(self):
        text = "Username:  DB354882\nPassword: Sup3rSecret1!"
        found = {entity.text for entity in patterns.detect(text)}
        self.assertIn("DB354882", found)
        self.assertIn("Sup3rSecret1!", found)

    def test_an_ordinary_word_after_a_credential_label_is_not_redacted(self):
        # Without the digit requirement these redact "see" and "rotate", which
        # would make ordinary sentences unreadable for no gain.
        for text in (
            "Login: see the runbook",
            "API key: rotate before Friday",
            "username: the contact owner field",
            "The password reset flow is broken.",
        ):
            self.assertEqual(patterns.detect(text), [], text)

    def test_short_numeric_constants_stay_visible(self):
        # A three-digit constant is not a secret on its own, and redacting it
        # would poison a technical corpus.
        self.assertEqual(patterns.detect("Terminal ID: 001"), [])
        self.assertEqual(patterns.detect("Bin: 0"), [])

    def test_the_outbound_sweep_refuses_a_missed_credential(self):
        # The deterministic backstop: whoever put it there, it does not leave.
        self.assertIn(
            "labelled credential",
            unsafe_tokens("Transaction Key: 224Nh69bzQbM76Y4"),
        )
        self.assertEqual(unsafe_tokens("Login: see the runbook"), [])


class RegistryTests(unittest.TestCase):
    def test_one_placeholder_per_entity_across_documents(self):
        registry = EntityRegistry()
        first = registry.placeholder_for(Entity("Northwind", "client", "llm"))
        second = registry.placeholder_for(Entity("northwind", "client", "llm"))
        self.assertEqual(first, second)

    def test_a_short_form_is_caught_with_a_placeholder_of_its_own(self):
        """Reversed on 2026-09-14. Sharing the full name's placeholder made
        restore write the full name where only the short form was written,
        and gave two people with one surname the same token."""
        registry = EntityRegistry()
        registry.register([Entity("Northwind Traders LLC", "client", "llm")])

        full = registry.mapping_for("northwind traders llc")
        short = registry.mapping_for("northwind")
        self.assertIsNotNone(short)
        self.assertNotEqual(full, short)
        self.assertEqual(registry.restore(f"{short} signed"), "Northwind signed")

    def test_corporate_suffixes_do_not_become_entities(self):
        registry = EntityRegistry()
        registry.register([Entity("Northwind Traders LLC", "client", "llm")])
        self.assertIsNone(registry.mapping_for("llc"))
        self.assertIsNone(registry.mapping_for("traders"))

    def test_kinds_get_distinguishable_prefixes(self):
        registry = EntityRegistry()
        client = registry.placeholder_for(Entity("Acme", "client", "llm"))
        person = registry.placeholder_for(Entity("Dana", "person", "llm"))
        self.assertTrue(client.startswith("[[CLIENT_"))
        self.assertTrue(person.startswith("[[PERSON_"))

    def test_placeholders_cannot_be_mistaken_for_citations(self):
        # Answers cite evidence as "[1]". A single-bracket placeholder would
        # render as a citation marker in the UI.
        registry = EntityRegistry()
        placeholder = registry.placeholder_for(Entity("Acme", "client", "llm"))
        self.assertTrue(placeholder.startswith("[["))
        self.assertTrue(placeholder.endswith("]]"))


class SubstitutionTests(unittest.TestCase):
    def test_longest_match_is_replaced_first(self):
        replacements = {
            "Northwind Traders": "[[CLIENT_1]]",
            "Northwind": "[[CLIENT_1]]",
        }
        out = substitute("Northwind Traders signed.", replacements)
        # Replacing the short form first would leave "[[CLIENT_1]] Traders",
        # which still names the company.
        self.assertEqual(out, "[[CLIENT_1]] signed.")

    def test_possessives_and_case_are_covered(self):
        out = substitute(
            "NORTHWIND's deadline and northwind's budget",
            {"Northwind": "[[CLIENT_1]]"},
        )
        self.assertNotIn("orthwind", out)
        self.assertEqual(out.count("[[CLIENT_1]]"), 2)

    def test_substitution_does_not_mangle_its_own_placeholders(self):
        out = substitute(
            "Acme and Client",
            {"Acme": "[[CLIENT_1]]", "Client": "[[CLIENT_2]]"},
        )
        self.assertIn("[[CLIENT_1]]", out)
        self.assertIn("[[CLIENT_2]]", out)


class VerificationTests(unittest.TestCase):
    def test_residue_is_detected_case_insensitively(self):
        residue = find_residue(
            "northwind still here", [Entity("Northwind", "client", "llm")]
        )
        self.assertEqual(residue, ["Northwind"])

    def test_clean_text_has_no_residue(self):
        self.assertEqual(
            find_residue("[[CLIENT_1]] only", [Entity("Northwind", "client", "llm")]),
            [],
        )

    def test_outbound_check_is_independent_of_detection(self):
        # Catches what the detector missed entirely, which is the failure mode
        # that matters most.
        self.assertEqual(unsafe_tokens("write to a.b@c.io"), ["email address"])
        self.assertEqual(unsafe_tokens("clean text"), [])


class ServiceTests(unittest.TestCase):
    def test_full_pipeline_replaces_and_restores(self):
        service, _ = service_with([CLIENT_PAYLOAD])
        text = (
            "Sara Malik at Northwind Traders LLC confirmed the HubSpot "
            "migration for portal 4419. Reach her on sara@northwind.ae."
        )

        result = service.sanitize(text, label="doc")

        for secret in ("Sara Malik", "Northwind", "4419", "sara@northwind.ae"):
            self.assertNotIn(secret, result.text)
        # The public platform is what the review needs and must survive.
        self.assertIn("HubSpot", result.text)
        self.assertEqual(service.restore(result.text), text)

    def test_registry_is_shared_across_documents(self):
        registry = EntityRegistry()
        service, _ = service_with([CLIENT_PAYLOAD, CLIENT_PAYLOAD], registry)

        first = service.sanitize("Northwind Traders LLC proposed.", label="a")
        second = service.sanitize("Northwind Traders LLC invoiced.", label="b")

        placeholder = registry.mapping_for("northwind traders llc")
        self.assertIn(placeholder, first.text)
        self.assertIn(placeholder, second.text)

    def test_an_empty_registry_passed_in_is_actually_used(self):
        # EntityRegistry defines __len__, so an empty one is falsy. Building
        # the service with `registry or EntityRegistry()` discarded it and made
        # a private one, which broke placeholder sharing in exactly the case
        # that matters: a fresh review.
        registry = EntityRegistry()
        service = SanitizationService(
            model_server=FakeLocalModel([CLIENT_PAYLOAD]),
            registry=registry,
            detector=SemanticDetector(FakeLocalModel([CLIENT_PAYLOAD])),
        )

        service.sanitize("Northwind Traders LLC proposed.", label="a")

        self.assertGreater(len(registry), 0)
        self.assertIsNotNone(registry.mapping_for("northwind traders llc"))

    def test_detector_failure_refuses_rather_than_sending(self):
        service, _ = service_with(["this is not json at all"])
        with self.assertRaises(SanitizationFailure):
            service.sanitize("Northwind Traders LLC", label="doc")

    def test_outbound_check_blocks_an_email_the_detector_missed(self):
        # The fake model reports nothing; the deterministic layer must still
        # catch the address, and here the regex layer removes it. If both were
        # bypassed the outbound check is the last gate, which the next test
        # exercises directly.
        service, _ = service_with(['{"entities": []}'])
        result = service.sanitize("mail me at a.b@c.io", label="doc")
        self.assertNotIn("a.b@c.io", result.text)

    def test_unknown_kind_is_still_replaced(self):
        service, _ = service_with(
            ['{"entities": [{"text": "Project Atlas", "kind": "nonsense"}]}']
        )
        result = service.sanitize("Project Atlas starts Monday.", label="doc")
        # A badly labelled entity must not be dropped; dropping it leaks it.
        self.assertNotIn("Project Atlas", result.text)

    def test_empty_text_is_a_no_op_and_costs_no_model_call(self):
        service, model = service_with([])
        result = service.sanitize("   ", label="doc")
        self.assertEqual(result.text, "   ")
        self.assertEqual(model.calls, 0)

    def test_long_text_is_windowed_so_nothing_is_truncated_away(self):
        service, model = service_with(
            ['{"entities": []}'] * 5
        )
        service.sanitize("word " * 4000, label="doc")
        self.assertGreater(model.calls, 1)


class LeakGateTests(unittest.TestCase):
    """The planted-identifier corpus. Any hit here is a release blocker."""

    CORPUS = [
        (
            "Northwind Traders LLC engaged us for the Atlas migration.",
            CLIENT_PAYLOAD.replace("Sara Malik", "Atlas"),
            ["Northwind", "Atlas"],
        ),
        (
            "Sara Malik (sara.malik@northwind-traders.ae) signs off. "
            "Portal 4419. Mobile: 050 123 4567.",
            '{"entities": [{"text": "Sara Malik", "kind": "person"}]}',
            ["Sara Malik", "sara.malik@northwind-traders.ae", "4419", "050 123 4567"],
        ),
        (
            "NORTHWIND and Northwind's team both appear.",
            '{"entities": [{"text": "Northwind", "kind": "client"}]}',
            ["NORTHWIND", "Northwind"],
        ),
    ]

    def test_no_planted_identifier_survives(self):
        for text, payload, secrets in self.CORPUS:
            with self.subTest(text=text[:40]):
                service, _ = service_with([payload])
                result = service.sanitize(text, label="doc")

                for secret in secrets:
                    self.assertNotIn(
                        secret.lower(),
                        result.text.lower(),
                        f"{secret!r} leaked into outbound text",
                    )

    def test_public_technology_survives_every_case(self):
        for text, payload, _ in self.CORPUS:
            with self.subTest(text=text[:40]):
                service, _ = service_with([payload])
                result = service.sanitize(text + " Uses HubSpot.", label="doc")
                self.assertIn("HubSpot", result.text)


if __name__ == "__main__":
    unittest.main()
