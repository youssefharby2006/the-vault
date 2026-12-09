"""Verify the connectivity diagnostic without contacting Forge or ingesting data."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location("forge_check", Path(__file__).parents[1] / "check_forge_gateway.py")
forge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(forge)


class ForgeCheckTests(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_reads_only_gateway_fields_without_executing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "settings"
            p.write_text("VAULT_GATEWAY_KEY='test-key'\nUNRELATED=$(never-execute)\n")
            self.assertEqual(forge.configuration(p), "test-key")

    @patch.dict(os.environ, {"VAULT_GATEWAY_KEY": "test-key", "VAULT_GATEWAY_URL": "https://example.com"}, clear=True)
    def test_refuses_other_origin_before_sending_credential(self):
        with self.assertRaisesRegex(ValueError, "approved Forge"):
            forge.configuration()

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_key_fails(self):
        with self.assertRaisesRegex(ValueError, "VAULT_GATEWAY_KEY"):
            forge.configuration()

    @patch.object(forge.socket, "getaddrinfo", return_value=[(None, None, None, None, ("100.127.209.119", 8443))])
    @patch.object(forge.http.client, "HTTPSConnection")
    def test_only_authenticated_gets_and_no_redirect_following(self, connection, dns):
        response = MagicMock(status=200)
        response.read.return_value = b'{}'
        connection.return_value.getresponse.return_value = response
        forge.check("test-key")
        requests = connection.return_value.request.call_args_list
        self.assertEqual([c.args for c in requests], [("GET", "/api/me"), ("GET", "/health")])
        self.assertEqual(requests[0].kwargs["headers"]["Authorization"], "Bearer test-key")
        for status in (301, 401, 403, 500):
            with self.subTest(status=status):
                connection.reset_mock()
                response.status = status
                with self.assertRaises(ValueError):
                    forge.check("test-key")
                self.assertEqual(connection.return_value.request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
