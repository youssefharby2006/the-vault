"""That the answering endpoints are actually gated.

The flows themselves are covered in test_auth_api.py against a router mounted
on its own. This file exists for the one thing that cannot prove: that api.py
wired the dependency onto /api/ask and /api/upload, and that AUTH_ENFORCE
really does switch it.

Deliberately no lifespan. Constructing TestClient without `with` skips the
startup handler, so no model loads, no graph builds and no Claude subprocess
starts. The gate runs before the handler, which is the point: an unauthenticated
caller is refused before any of that would have mattered.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import api
from auth import config as auth_config


@pytest.fixture
def client():
    return TestClient(api.app)


@pytest.fixture
def enforced(monkeypatch):
    monkeypatch.setattr(auth_config, "ENFORCE", True)


class TestGate:
    def test_ask_refuses_an_anonymous_caller(self, client, enforced):
        response = client.post("/api/ask", json={"question": "what is a workflow"})

        assert response.status_code == 401
        assert response.json()["detail"]["code"] == "not_authenticated"

    def test_upload_refuses_an_anonymous_caller(self, client, enforced):
        response = client.post(
            "/api/upload", files={"file": ("report.pdf", b"%PDF-1.4", "application/pdf")}
        )

        assert response.status_code == 401

    def test_the_refusal_costs_nothing(self, client, enforced, monkeypatch):
        """No retrieval, no generation, no parse. The gate is in front of the
        work, not behind it."""
        called = {"n": 0}

        def boom(*args, **kwargs):
            called["n"] += 1
            raise AssertionError("the handler should not have run")

        monkeypatch.setattr(api, "compiled_graph", type("G", (), {"astream": boom})())

        client.post("/api/ask", json={"question": "anything"})

        assert called["n"] == 0


class TestHealthStaysOpen:
    def test_health_needs_no_session(self, client, enforced):
        """The container healthcheck and whoever is on call both call this
        without a browser."""
        assert client.get("/api/health").status_code == 200

    def test_health_says_whether_the_gate_is_on(self, client, enforced):
        assert client.get("/api/health").json()["auth_enforced"] is True

    def test_health_says_whether_anyone_can_still_be_given_an_account(self, client):
        body = client.get("/api/health").json()
        assert "signup_open" in body


class TestEnforcementSwitch:
    def test_turning_it_off_lets_an_anonymous_caller_through(
        self, client, monkeypatch
    ):
        """The development escape hatch, pinned so it cannot rot into a hole
        that is always open or a switch that never works."""
        monkeypatch.setattr(auth_config, "ENFORCE", False)

        response = client.post("/api/ask", json={"question": "anything"})

        # Past the gate and into the handler, which has no graph because no
        # startup ran. 200 with an error event in the stream, not a 401.
        assert response.status_code == 200
        assert "service_unavailable" in response.text
