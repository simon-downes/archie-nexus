import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from archie_cli import auth
from archie_cli.auth import _oauth_login, _response_error, _set_static_from_login, login, refresh
from archie_shared.plugins.manifest import load_manifests
from click.testing import CliRunner

from tests.config_fakes import plugin_documents


@pytest.fixture(autouse=True)
def _no_plugin_config(monkeypatch):
    """Every plugin stored as enabled, without asking an orchestrator."""
    enabled = {pid: {"enabled": True} for pid in load_manifests()}
    monkeypatch.setattr(auth, "_plugin_config", plugin_documents(enabled))


def _response():
    response = MagicMock()
    response.raise_for_status.return_value = None
    return response


def test_response_error_preserves_safe_orchestrator_detail():
    response = MagicMock()
    response.status_code = 400
    response.json.return_value = {
        "error": "OAuth provider 'google' requires a configured client_id"
    }
    assert _response_error(response) == "OAuth provider 'google' requires a configured client_id"


def test_response_error_falls_back_to_status():
    response = MagicMock()
    response.status_code = 502
    response.json.side_effect = ValueError
    assert _response_error(response) == "orchestrator returned HTTP 502"


def test_oauth_login_surfaces_orchestrator_configuration_error():
    request = httpx.Request("POST", "http://test/api/auth/login/google")
    response = httpx.Response(
        400,
        request=request,
        json={"error": "OAuth provider 'google' requires a configured client_id"},
    )
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch(
            "archie_cli.auth.httpx.post",
            side_effect=httpx.HTTPStatusError("bad", request=request, response=response),
        ),
    ):
        result = CliRunner().invoke(login, ["google"])
    assert result.exit_code != 0
    assert "requires a configured client_id" in result.output
    assert "Could not start orchestrator OAuth login" not in result.output


def test_github_login_reads_both_tokens_from_json_stdin(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "ignored")
    monkeypatch.setattr(
        "sys.stdin",
        MagicMock(
            isatty=lambda: False,
            read=lambda: json.dumps({"personal_token": "p-secret", "work_token": "w-secret"}),
        ),
    )
    response = _response()
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://127.0.0.1:7600"),
        patch("archie_cli.auth.httpx.put", return_value=response) as put,
    ):
        _set_static_from_login("github")
    put.assert_called_once_with(
        "http://127.0.0.1:7600/api/auth/credential/github",
        json={"personal_token": "p-secret", "work_token": "w-secret"},
        headers={},
        timeout=10,
    )


def test_github_login_prompts_for_both_tokens_hidden(monkeypatch):
    monkeypatch.setattr("sys.stdin", MagicMock(isatty=lambda: True))
    prompts = []

    def prompt(text, **kwargs):
        prompts.append((text, kwargs.get("hide_input")))
        return {"github personal_token": "p", "github work_token": "w"}[text]

    response = _response()
    with (
        patch("archie_cli.auth.click.prompt", side_effect=prompt),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=response) as put,
    ):
        _set_static_from_login("github")
    assert prompts == [("github personal_token", True), ("github work_token", True)]
    assert put.call_args.kwargs["json"] == {"personal_token": "p", "work_token": "w"}


def test_scalr_login_uses_environment(monkeypatch):
    monkeypatch.setenv("SCALR_HOSTNAME", "scalr.example")  # a setting now (D9); not read
    monkeypatch.setenv("SCALR_TOKEN", "scalr-secret")
    monkeypatch.setenv("SCALR_ACCOUNT", "account-1")
    response = _response()
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=response) as put,
    ):
        _set_static_from_login("scalr")
    assert put.call_args.kwargs["json"] == {"token": "scalr-secret"}


def test_cloudflare_login_uses_environment(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-secret")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")  # a setting; not read by login
    response = _response()
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=response) as put,
    ):
        _set_static_from_login("cloudflare")
    assert put.call_args.kwargs["json"] == {"api_token": "cf-secret"}


def test_static_login_passes_json_stdin(monkeypatch):
    monkeypatch.setattr(
        "sys.stdin",
        MagicMock(
            isatty=lambda: False,
            read=lambda: json.dumps(
                {"email": "a@example.com", "token": "secret", "cloud_id": "cloud"}
            ),
        ),
    )
    response = _response()
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=response) as put,
    ):
        _set_static_from_login("jira")
    assert put.call_args.kwargs["json"]["cloud_id"] == "cloud"


def test_static_login_prompts_when_stdin_is_empty(monkeypatch):
    monkeypatch.setattr("sys.stdin", MagicMock(isatty=lambda: True))
    response = _response()
    values = iter(["user@example.com", "secret", "cloud"])
    with (
        patch("archie_cli.auth.click.prompt", side_effect=lambda *args, **kwargs: next(values)),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=response) as put,
    ):
        _set_static_from_login("jira")
    assert put.call_args.kwargs["json"] == {
        "email": "user@example.com",
        "token": "secret",
        "cloud_id": "cloud",
    }


def test_login_datadog_takes_static_path():
    with (
        patch("archie_cli.auth._set_static_from_login") as static,
        patch("archie_cli.auth.httpx.post") as post,
    ):
        result = CliRunner().invoke(login, ["datadog"])
    assert result.exit_code == 0, result.output
    static.assert_called_once_with("datadog")
    post.assert_not_called()


def test_login_slack_takes_oauth_path():
    request = httpx.Request("POST", "http://test/api/auth/login/slack")
    with (
        patch("archie_cli.auth._set_static_from_login") as static,
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.post", side_effect=httpx.ConnectError("x", request=request)),
    ):
        result = CliRunner().invoke(login, ["slack"])
    assert result.exit_code != 0
    assert "Could not start OAuth login for slack" in result.output
    static.assert_not_called()


def _chain_session():
    frozen = MagicMock(access_key="AKIA", secret_key="secret", token="tok")
    session = MagicMock()
    session.get_credentials.return_value.get_frozen_credentials.return_value = frozen
    session.client.return_value.get_caller_identity.return_value = {"Account": "123"}
    return session


@pytest.mark.parametrize(
    ("service", "expected"),
    [
        (
            "aws",
            {"access_key_id": "AKIA", "secret_access_key": "secret", "session_token": "tok"},
        ),
        (
            "bedrock",
            {
                "aws_access_key_id": "AKIA",
                "aws_secret_access_key": "secret",
                "aws_session_token": "tok",
            },
        ),
    ],
)
def test_aws_chain_providers_store_chain_credentials_in_field_order(service, expected):
    boto3 = pytest.importorskip("boto3")
    with (
        patch.object(boto3, "Session", return_value=_chain_session()),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_response()) as put,
    ):
        _set_static_from_login(service)
    put.assert_called_once_with(
        f"http://test/api/auth/credential/{service}", json=expected, headers={}, timeout=10
    )


def test_aws_chain_login_is_selected_by_provider_login_not_name(monkeypatch):
    """A provider with login=aws_chain uses the chain regardless of its name."""
    from archie_shared.credentials.providers import PROVIDERS, StaticProvider

    boto3 = pytest.importorskip("boto3")
    custom = StaticProvider(name="custom", fields=["a", "b", "c"], login="aws_chain")
    monkeypatch.setitem(PROVIDERS, "custom", custom)
    with (
        patch.object(boto3, "Session", return_value=_chain_session()),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_response()) as put,
    ):
        result = CliRunner().invoke(login, ["custom"])
    assert result.exit_code == 0, result.output
    assert put.call_args.kwargs["json"] == {"a": "AKIA", "b": "secret", "c": "tok"}


def test_oauth_login_and_flow_poll_use_api_paths():
    login_response = MagicMock()
    login_response.json.return_value = {
        "flow_id": "f1",
        "authorization_url": "https://provider/authorize",
        "redirect_uri": "http://test/auth/callback/slack",
    }
    flow_response = MagicMock()
    flow_response.json.return_value = {"status": "succeeded"}
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.post", return_value=login_response) as post,
        patch("archie_cli.auth.httpx.get", return_value=flow_response) as get,
        patch("archie_shared.credentials.oauth.open_browser", return_value=True),
        patch("time.sleep"),
    ):
        _oauth_login("slack")
    assert post.call_args.args[0] == "http://test/api/auth/login/slack"
    assert get.call_args.args[0] == "http://test/api/auth/flow/f1"


def test_refresh_uses_api_path():
    response = MagicMock()
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.post", return_value=response) as post,
    ):
        result = CliRunner().invoke(refresh, ["slack"])
    assert result.exit_code == 0, result.output
    assert post.call_args.args[0] == "http://test/api/auth/refresh/slack"


def _error_response(method, path, status, error):
    request = httpx.Request(method, f"http://test{path}")
    return httpx.Response(status, request=request, json={"error": error})


def test_static_login_shows_server_error_body(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-secret")
    response = _error_response(
        "PUT", "/api/auth/credential/cloudflare", 503, "credentials key not set up"
    )
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=response),
    ):
        result = CliRunner().invoke(login, ["cloudflare"])
    assert result.exit_code != 0
    assert "Could not set credentials through orchestrator" in result.output
    assert "credentials key not set up" in result.output


def test_aws_chain_login_shows_server_error_body():
    boto3 = pytest.importorskip("boto3")
    response = _error_response("PUT", "/api/auth/credential/aws", 403, "admin required")
    with (
        patch.object(boto3, "Session", return_value=_chain_session()),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=response),
    ):
        result = CliRunner().invoke(login, ["aws"])
    assert result.exit_code != 0
    assert "admin required" in result.output


def test_refresh_shows_server_error_body():
    response = _error_response("POST", "/api/auth/refresh/slack", 503, "credentials key not set up")
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.post", return_value=response),
    ):
        result = CliRunner().invoke(refresh, ["slack"])
    assert result.exit_code != 0
    assert "Could not refresh credentials through orchestrator" in result.output
    assert "credentials key not set up" in result.output


def test_refresh_connection_error_keeps_generic_message():
    request = httpx.Request("POST", "http://test/api/auth/refresh/slack")
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.post", side_effect=httpx.ConnectError("x", request=request)),
    ):
        result = CliRunner().invoke(refresh, ["slack"])
    assert result.exit_code != 0
    assert "Could not refresh credentials through orchestrator\n" in result.output


# --- a disabled plugin (plan 127 D1) ---------------------------------------------


def test_login_of_a_disabled_plugin_saves_the_credential_then_enables_it(monkeypatch):
    monkeypatch.setattr(
        auth, "_plugin_config", plugin_documents({"jira": {"settings": {}, "enabled": False}})
    )
    piped = json.dumps({"email": "e", "token": "t", "cloud_id": "c"})
    with (
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_response()) as put,
    ):
        result = CliRunner().invoke(login, ["jira"], input=piped)
    assert result.exit_code == 0, result.output
    credential, enable = put.call_args_list
    assert credential.args == ("http://test/api/auth/credential/jira",)
    assert enable.args == ("http://test/api/config/plugins/jira",)
    assert enable.kwargs["json"] == {"revision": 1, "value": {"settings": {}, "enabled": True}}
    assert "✓ Enabled jira." in result.output


def test_login_of_a_never_stored_plugin_enables_it_at_revision_0(monkeypatch):
    monkeypatch.setattr(auth, "_plugin_config", plugin_documents())
    with (
        patch("archie_cli.auth._set_static_from_login"),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=_response()) as put,
    ):
        result = CliRunner().invoke(login, ["datadog"])
    assert result.exit_code == 0, result.output
    assert put.call_args.kwargs["json"] == {"revision": 0, "value": {"enabled": True}}


def test_login_of_an_enabled_plugin_does_not_enable_it_again():
    with (
        patch("archie_cli.auth._set_static_from_login"),
        patch("archie_cli.auth.httpx.put") as put,
    ):
        result = CliRunner().invoke(login, ["datadog"])
    assert result.exit_code == 0, result.output
    put.assert_not_called()
    assert "Enabled" not in result.output


def test_an_oauth_login_the_callback_enabled_is_reported_without_a_put(monkeypatch):
    before = plugin_documents({"slack": {"enabled": False}})
    after = plugin_documents({"slack": {"enabled": True}})
    reads = iter([before, after, after])
    monkeypatch.setattr(auth, "_plugin_config", lambda service: next(reads)(service))
    with (
        patch("archie_cli.auth._oauth_login"),
        patch("archie_cli.auth.httpx.put") as put,
    ):
        result = CliRunner().invoke(login, ["slack"])
    assert result.exit_code == 0, result.output
    put.assert_not_called()
    assert "✓ Enabled slack." in result.output


def test_a_refused_enable_says_the_credential_was_saved(monkeypatch):
    monkeypatch.setattr(auth, "_plugin_config", plugin_documents({"datadog": {}}))
    conflict = MagicMock(status_code=409)
    with (
        patch("archie_cli.auth._set_static_from_login"),
        patch("archie_cli.auth._orchestrator_url", return_value="http://test"),
        patch("archie_cli.auth.httpx.put", return_value=conflict),
    ):
        result = CliRunner().invoke(login, ["datadog"])
    assert result.exit_code != 0
    assert "The datadog credential is saved, but datadog couldn't be enabled" in result.output
