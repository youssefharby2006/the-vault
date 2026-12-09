"""The one switch that decides which client reads the workspace.

Before `clickup.source` existed the choice was made in `sync.py` and nowhere
else, so the cleanup sweep and the `/attachment` route each built a
`ClickUpClient` directly. Under `CLICKUP_SOURCE=gateway`, which is the
deployed default, both talked to api.clickup.com with a `vault_...` key and
were refused on every request.
"""

from __future__ import annotations

import pytest

from clickup import config, source


class TestBuildClient:
    def test_the_default_source_is_clickups_own_api(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "clickup")

        from clickup.client import ClickUpClient

        client = source.build_client()
        try:
            assert isinstance(client, ClickUpClient)
        finally:
            client.close()

    def test_the_gateway_source_builds_the_mirror_client(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "gateway")
        monkeypatch.setenv("VAULT_GATEWAY_KEY", "vault_test_key")

        from clickup.gateway import GatewayClient

        client = source.build_client()
        try:
            assert isinstance(client, GatewayClient)
        finally:
            client.close()

    @pytest.mark.parametrize("source_name", ["clickup", "gateway"])
    def test_either_client_satisfies_the_contract_its_callers_use(
        self, source_name, monkeypatch
    ):
        """What the cleanup sweep and `/attachment` need, and nothing more."""
        monkeypatch.setattr(config, "SOURCE", source_name)
        monkeypatch.setenv("VAULT_GATEWAY_KEY", "vault_test_key")

        client = source.build_client()
        try:
            assert isinstance(client, source.TaskSource)
        finally:
            client.close()


class TestCredentialsPresent:
    def test_a_gateway_deployment_needs_only_the_gateway_key(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "gateway")
        monkeypatch.setattr(config, "TOKEN", "")
        monkeypatch.setenv("VAULT_GATEWAY_KEY", "vault_test_key")

        assert source.credentials_present()

    def test_a_gateway_deployment_with_no_key_has_no_credential(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "gateway")
        monkeypatch.setattr(config, "TOKEN", "")
        monkeypatch.delenv("VAULT_GATEWAY_KEY", raising=False)

        assert not source.credentials_present()

    def test_clickups_own_api_needs_a_token_and_a_team(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "clickup")
        monkeypatch.setattr(config, "TOKEN", "pk_1234")
        monkeypatch.setattr(config, "TEAM_ID", "9001")

        assert source.credentials_present()

        monkeypatch.setattr(config, "TEAM_ID", "")
        assert not source.credentials_present()

    def test_a_gateway_key_pointed_at_clickup_is_not_a_credential(self, monkeypatch):
        """The pairing that used to 401 silently for the life of a deployment."""
        monkeypatch.setattr(config, "SOURCE", "clickup")
        monkeypatch.setattr(config, "TOKEN", "vault_looks_like_a_gateway_key")
        monkeypatch.setattr(config, "TEAM_ID", "9001")

        assert not source.credentials_present()
