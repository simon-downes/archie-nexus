"""`archie auth login` prompts for missing credential fields and required settings."""

from unittest.mock import MagicMock, patch

import click
import httpx
import pytest
from archie_cli import auth
from archie_cli.auth import _missing_settings, _prompt_settings, _set_static_from_login, login
from click.testing import CliRunner

from tests.config_fakes import plugin_documents

SCALR = {"scalr": {"enabled": True, "settings": {"hostname": "scalr.example"}}}
REAL_PLUGIN_CONFIG = auth._plugin_config


@pytest.fixture(autouse=True)
def _documents(monkeypatch):
    """The orchestrator's plugin documents: scalr has a hostname and no account."""
    monkeypatch.setattr(auth, "_plugin_config", plugin_documents(SCALR))


def _response():
    response = MagicMock()
    response.raise_for_status.return_value = None
    return response


def _tty(monkeypatch):
    monkeypatch.setattr("sys.stdin", MagicMock(isatty=lambda: True))


def test_mapped_env_missing_prompts_hidden_on_terminal(monkeypatch):
    monkeypatch.delenv("SCALR_TOKEN", raising=False)
    _tty(monkeypatch)
    prompts = []

    def prompt(text, **kwargs):
        prompts.append((text, kwargs.get("hide_input")))
        return "typed-token"

    with (
        patch("archie_cli.auth.click.prompt", side_effect=prompt),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_response()) as put,
    ):
        _set_static_from_login("scalr")
    assert prompts == [("scalr token", True)]
    assert put.call_args.kwargs["json"] == {"token": "typed-token"}


def test_mapped_env_set_skips_prompt(monkeypatch):
    monkeypatch.setenv("SCALR_TOKEN", "env-token")
    _tty(monkeypatch)
    with (
        patch("archie_cli.auth.click.prompt") as prompt,
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_response()) as put,
    ):
        _set_static_from_login("scalr")
    prompt.assert_not_called()
    assert put.call_args.kwargs["json"] == {"token": "env-token"}


def test_missing_values_without_terminal_or_stdin_fail_with_env_names(monkeypatch):
    monkeypatch.delenv("SCALR_TOKEN", raising=False)
    monkeypatch.setattr("sys.stdin", MagicMock(isatty=lambda: False, read=lambda: ""))
    with patch("archie_cli.auth.httpx.put") as put, pytest.raises(Exception, match="SCALR_TOKEN"):
        _set_static_from_login("scalr")
    put.assert_not_called()


def test_missing_settings_lists_only_unset_scalars_without_default():
    documents = plugin_documents(SCALR)
    assert _missing_settings("scalr", documents("scalr")["effective"]) == {"account": "str"}
    assert _missing_settings("datadog", documents("datadog")["effective"]) == {}  # a default
    assert _missing_settings("github", documents("github")["effective"]) == {}  # a list
    assert _missing_settings("bedrock", {}) == {}  # core provider, no manifest


def _put_reply(status: int, body: dict | None = None) -> httpx.Response:
    request = httpx.Request("PUT", "http://test/api/config/plugins/scalr")
    return httpx.Response(status, json=body or {}, request=request)


def test_prompt_settings_saves_merged_settings_at_the_read_revision(monkeypatch):
    _tty(monkeypatch)
    with (
        patch("archie_cli.auth.click.prompt", return_value="acct-1"),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_put_reply(200)) as put,
    ):
        _prompt_settings("scalr")
    assert put.call_args.args == ("http://test/api/config/plugins/scalr",)
    assert put.call_args.kwargs["json"] == {
        "revision": 1,
        "value": {
            "enabled": True,
            "settings": {"hostname": "scalr.example", "account": "acct-1"},
        },
    }


def test_prompt_settings_for_a_plugin_never_saved_uses_revision_0(monkeypatch):
    monkeypatch.setattr(auth, "_plugin_config", plugin_documents())
    _tty(monkeypatch)
    answers = iter(["h.example", "acct"])
    with (
        patch("archie_cli.auth.click.prompt", side_effect=lambda *a, **k: next(answers)),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_put_reply(200)) as put,
    ):
        _prompt_settings("scalr")
    assert put.call_args.kwargs["json"] == {
        "revision": 0,
        "value": {"settings": {"hostname": "h.example", "account": "acct"}},
    }


def test_prompt_settings_blank_answer_saves_nothing(monkeypatch):
    _tty(monkeypatch)
    with (
        patch("archie_cli.auth.click.prompt", return_value=""),
        patch("archie_cli.auth.httpx.put") as put,
    ):
        _prompt_settings("scalr")
    put.assert_not_called()


def test_a_conflict_asks_to_run_login_again(monkeypatch):
    _tty(monkeypatch)
    with (
        patch("archie_cli.auth.click.prompt", return_value="acct-1"),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_put_reply(409, {"revision": 2})),
        pytest.raises(click.ClickException, match="Run `archie auth login scalr` again"),
    ):
        _prompt_settings("scalr")


def test_field_errors_are_shown(monkeypatch):
    _tty(monkeypatch)
    reply = _put_reply(
        422,
        {"error": "Not saved", "errors": [{"path": "settings.account", "message": "Enter text."}]},
    )
    with (
        patch("archie_cli.auth.click.prompt", return_value="acct-1"),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=reply),
        pytest.raises(click.ClickException, match="settings.account: Enter text."),
    ):
        _prompt_settings("scalr")


def test_login_without_terminal_reports_missing_settings(monkeypatch):
    monkeypatch.setenv("SCALR_TOKEN", "env-token")
    monkeypatch.setattr(auth, "_plugin_config", plugin_documents())
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_response()) as put,
    ):
        result = CliRunner().invoke(login, ["scalr"])
    assert result.exit_code == 0, result.output
    assert "plugins.scalr.settings.hostname" in result.output
    assert "plugins.scalr.settings.account" in result.output
    assert "Settings › Plugins › scalr" in result.output
    # The credential, then enabling scalr (nothing stored, so disabled); no settings.
    assert put.call_count == 2
    assert put.call_args.kwargs["json"] == {"revision": 0, "value": {"enabled": True}}


def test_prompt_settings_reprompts_on_invalid_typed_value(monkeypatch):
    _tty(monkeypatch)
    monkeypatch.setattr(auth, "_missing_settings", lambda service, effective: {"port": "int"})
    answers = iter(["not-a-number", "8080"])
    with (
        patch("archie_cli.auth.click.prompt", side_effect=lambda *a, **k: next(answers)),
        patch("archie_cli.auth._save_settings") as save,
    ):
        _prompt_settings("scalr")
    save.assert_called_once()
    assert save.call_args.args[2] == {"port": 8080}


def test_plugin_config_reads_the_plugin_document():
    request = httpx.Request("GET", "http://test/api/config/plugins/scalr")
    document = plugin_documents(SCALR)("scalr")
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch(
            "archie_cli.auth.httpx.get",
            return_value=httpx.Response(200, json=document, request=request),
        ) as get,
    ):
        assert REAL_PLUGIN_CONFIG("scalr") == document
        assert REAL_PLUGIN_CONFIG("bedrock") is None
    assert get.call_count == 1
    assert get.call_args.args == ("http://test/api/config/plugins/scalr",)
