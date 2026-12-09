"""Configuration that is easy to get wrong and expensive to debug.

Two things live here. The Google App Password spacing, which costs an hour the
first time because Gmail answers it with "bad credentials" rather than "bad
format". And the startup guards, which exist so a deployment that cannot protect
a session, or cannot deliver the mail it promises, never reaches the point of
serving.
"""

from __future__ import annotations

import importlib

import pytest


def load_config(monkeypatch, **environment):
    """Re-import auth.config with a given environment.

    The module reads os.environ at import, on purpose, so a misconfiguration
    fails once at startup rather than on the first login. Testing it therefore
    means re-importing it rather than setting attributes.
    """
    from auth import config as module

    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    return importlib.reload(module)


@pytest.fixture(autouse=True)
def restore_config():
    """Leave the module as the rest of the suite expects to find it."""
    yield
    from auth import config as module

    importlib.reload(module)


class TestStartupGuards:
    def test_samesite_none_without_secure_is_refused(self, monkeypatch):
        """Browsers reject the pairing, so every request would look signed out."""
        config = load_config(
            monkeypatch,
            AUTH_COOKIE_SAMESITE="none",
            AUTH_COOKIE_SECURE="0",
            AUTH_EMAIL_BACKEND="console",
        )
        with pytest.raises(RuntimeError, match="requires AUTH_COOKIE_SECURE"):
            config.validate()

    def test_argon2_parameters_below_the_floor_are_refused(self, monkeypatch):
        config = load_config(
            monkeypatch,
            AUTH_ARGON2_MEMORY_KIB="64",
            AUTH_EMAIL_BACKEND="console",
            AUTH_COOKIE_SECURE="0",
        )
        with pytest.raises(RuntimeError, match="Argon2"):
            config.validate()

    def test_a_workable_deployment_is_accepted(self, monkeypatch):
        """Nothing to configure for mail any more: the product does not send
        any, so a deployment is workable with a cookie policy and a hasher."""
        config = load_config(
            monkeypatch,
            AUTH_COOKIE_SECURE="1",
            AUTH_COOKIE_SAMESITE="lax",
        )
        config.validate()
