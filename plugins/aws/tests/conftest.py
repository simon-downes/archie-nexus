"""Fixtures shared by the AWS plugin tests: a temporary HOME and an installed context."""

from dataclasses import replace

import pytest
from archie_agent.exec.plugin import CredentialSource, install_context
from archie_agent.exec.plugin_testing import make_plugin_context


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    yield home
    install_context(None)


@pytest.fixture
def credential_calls():
    return []


@pytest.fixture
def use_settings(tmp_path, credential_calls):
    """Install an AWS context with ``settings``; record any credential read."""

    def install(settings):
        ctx = make_plugin_context("aws", tmp_path=tmp_path / "ctx", settings=settings)
        loader = lambda: credential_calls.append(1) or "secret"  # noqa: E731
        install_context(replace(ctx, credentials=CredentialSource("aws", loader=loader)))

    return install
