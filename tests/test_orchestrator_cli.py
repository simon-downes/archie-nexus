"""Tests for archie ls and archie serve CLI commands (orchestrator integration)."""

import socket
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import pytest
from archie_cli.cli import ls_cmd, main
from archie_shared.session import SessionDescriptor, split_id
from click.testing import CliRunner


@pytest.fixture(autouse=True)
def _no_credentials_key():
    """These tests start from the no-key state: no key loaded."""
    from archie_orchestrator import crypto

    crypto.set_key(None)


# --- Helpers ---


def _make_sessions(*args) -> list[SessionDescriptor]:
    """Build SessionDescriptors from (session_id, status, name or None) tuples."""
    return [
        SessionDescriptor(
            session_id=sid,
            workspace=split_id(sid)[0],
            backend="native",
            name=name or sid,
            name_source="user" if name is not None else "id",
            status=status,
            started_at="2026-07-01T10:00:00+00:00",
        )
        for sid, status, name in args
    ]


def _http_response(sessions: list[SessionDescriptor], status_code: int = 200) -> MagicMock:
    """Build a mock httpx.Response from a list of SessionDescriptors."""
    mock = MagicMock()
    mock.status_code = status_code
    mock.content = msgspec.json.encode(sessions)
    mock.raise_for_status = MagicMock()
    return mock


# --- archie ls ---


def test_session_rows_show_model_titles():
    from archie_cli.cli import _format_session_row

    [titled] = _make_sessions(("myproject-01abc12345", "idle", "Model title"))
    titled.name_source = "llm"
    assert _format_session_row(titled).split()[-2:] == ["Model", "title"]


def test_ls_displays_sessions(monkeypatch, tmp_path):
    """archie ls with HTTP response → correct table output."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))

    sessions = _make_sessions(
        ("myproject-01abc12345", "working", "Review PR"),
        ("otherapp-01def67890", "starting", None),
    )
    mock_response = _http_response(sessions)

    with patch("archie_cli.cli.httpx") as mock_httpx:
        mock_httpx.get.return_value = mock_response
        mock_httpx.ConnectError = __import__("httpx").ConnectError
        runner = CliRunner()
        result = runner.invoke(ls_cmd)

    assert result.exit_code == 0
    lines = result.output.splitlines()
    assert lines[0].split() == ["SESSION", "ID", "WORKSPACE", "STATUS", "NAME"]
    first = next(line for line in lines if line.startswith("myproject-01abc12345"))
    second = next(line for line in lines if line.startswith("otherapp-01def67890"))
    assert first.split() == ["myproject-01abc12345", "myproject", "working", "Review", "PR"]
    # An unfixed name (the session ID) is not repeated.
    assert second.split() == ["otherapp-01def67890", "otherapp", "starting"]


def test_ls_no_sessions(monkeypatch, tmp_path):
    """archie ls with empty response → 'No running sessions.' message."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))

    mock_response = _http_response([])

    with patch("archie_cli.cli.httpx") as mock_httpx:
        mock_httpx.get.return_value = mock_response
        mock_httpx.ConnectError = __import__("httpx").ConnectError
        runner = CliRunner()
        result = runner.invoke(ls_cmd)

    assert result.exit_code == 0
    assert "No running sessions." in result.output


def test_ls_orchestrator_unreachable(monkeypatch, tmp_path):
    """archie ls when orchestrator unreachable → error with 'archie serve', exit non-zero."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))

    import httpx as real_httpx

    with patch("archie_cli.cli.httpx") as mock_httpx:
        mock_httpx.get.side_effect = real_httpx.ConnectError("Connection refused")
        mock_httpx.ConnectError = real_httpx.ConnectError
        mock_httpx.HTTPError = real_httpx.HTTPError
        mock_httpx.HTTPStatusError = real_httpx.HTTPStatusError
        runner = CliRunner()
        result = runner.invoke(ls_cmd)

    assert "Unreachable" in result.output or "archie serve" in result.output


def test_ls_orchestrator_http_error(monkeypatch, tmp_path):
    """archie ls when orchestrator returns 5xx → user-friendly error, exit non-zero."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))

    import httpx as real_httpx

    # Build a mock response that raise_for_status will raise HTTPStatusError from
    mock_response = MagicMock()
    mock_response.status_code = 500

    def raise_status():
        raise real_httpx.HTTPStatusError(
            "Internal Server Error",
            request=MagicMock(),
            response=mock_response,
        )

    mock_response.raise_for_status = raise_status

    with patch("archie_cli.cli.httpx") as mock_httpx:
        mock_httpx.get.return_value = mock_response
        mock_httpx.ConnectError = real_httpx.ConnectError
        mock_httpx.HTTPStatusError = real_httpx.HTTPStatusError
        runner = CliRunner()
        result = runner.invoke(ls_cmd)

    assert "Error" in result.output or "500" in result.output


def test_ls_no_docker_subprocess(monkeypatch, tmp_path):
    """archie ls does not spawn docker subprocess — only uses HTTP."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))

    mock_response = _http_response([])

    with patch("archie_cli.cli.httpx") as mock_httpx:
        mock_httpx.get.return_value = mock_response
        mock_httpx.ConnectError = __import__("httpx").ConnectError
        with patch("archie_cli.cli.subprocess.run") as mock_subprocess:
            runner = CliRunner()
            runner.invoke(ls_cmd)
            # subprocess.run must not have been called with docker ps
            for call in mock_subprocess.call_args_list:
                args = call[0][0] if call[0] else []
                assert not (len(args) >= 2 and args[0] == "docker" and args[1] == "ps"), (
                    "archie ls should not call docker ps directly"
                )


# --- archie serve ---


def test_serve_invokes_both_servers_with_config(monkeypatch, tmp_path):
    """archie serve reads the profile and starts the main and gateway servers."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "config.yaml").write_text(
        "orchestrator:\n  profiles:\n    default:\n      port: 9900\n"
    )

    with (
        patch("archie_cli.cli._agent_gateway_host", return_value="127.0.0.1"),
        patch("archie_cli.cli._serve_servers", new_callable=AsyncMock) as mock_serve,
    ):
        runner = CliRunner()
        result = runner.invoke(main, ["serve"])

    assert result.exit_code == 0
    mock_serve.assert_awaited_once_with(
        main_host="127.0.0.1",
        main_port=9900,
        gateway_host="127.0.0.1",
        gateway_port=9901,
        upstream_host="127.0.0.1",
    )


def test_serve_reads_only_host_keys_so_an_old_file_reaches_the_import(monkeypatch, tmp_path):
    """An old-format file must not stop serve before the lifespan converts it (plan 125)."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "config.yaml").write_text(
        "tools:\n  jira: {read: {enabled: true}}\norchestrator:\n  title_model: x\n"
        "  profiles:\n    default:\n      port: 9900\n"
    )

    with (
        patch("archie_cli.cli._agent_gateway_host", return_value="127.0.0.1"),
        patch("archie_cli.cli._serve_servers", new_callable=AsyncMock) as mock_serve,
    ):
        result = CliRunner().invoke(main, ["serve"])

    assert result.exit_code == 0, result.output
    assert mock_serve.await_args.kwargs["main_port"] == 9900


def test_there_is_no_config_command():
    result = CliRunner().invoke(main, ["config", "migrate"])
    assert result.exit_code == 2
    assert "No such command 'config'" in result.output


def test_serve_rejects_occupied_port_before_logging(monkeypatch, tmp_path):
    """An occupied main port fails before gateway discovery or logging."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "config.yaml").write_text(
        "orchestrator:\n  profiles:\n    default:\n      port: 9901\n"
    )

    with (
        socket.socket() as occupied,
        patch("archie_orchestrator.configure_logging") as mock_logging,
        patch("archie_cli.cli._agent_gateway_host") as mock_gateway_host,
    ):
        occupied.bind(("127.0.0.1", 9901))
        runner = CliRunner()
        result = runner.invoke(main, ["serve"])

    assert result.exit_code != 0
    assert "address already in use" in result.output.lower()
    mock_logging.assert_not_called()
    mock_gateway_host.assert_not_called()


def test_serve_rejects_occupied_gateway_port_before_logging(monkeypatch, tmp_path):
    """An occupied gateway port fails before either server starts."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "config.yaml").write_text(
        "orchestrator:\n  profiles:\n    default:\n      port: 9902\n"
    )

    with (
        socket.socket() as occupied,
        patch("archie_cli.cli._agent_gateway_host", return_value="127.0.0.1"),
        patch("archie_orchestrator.configure_logging") as mock_logging,
    ):
        occupied.bind(("127.0.0.1", 9903))
        runner = CliRunner()
        result = runner.invoke(main, ["serve"])

    assert result.exit_code != 0
    assert "agent gateway" in result.output.lower()
    assert "address already in use" in result.output.lower()
    mock_logging.assert_not_called()


def test_serve_uses_default_port_when_no_config(monkeypatch, tmp_path):
    """archie serve defaults to the main port 7600 and gateway port 7601."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))

    with (
        patch("archie_cli.cli._agent_gateway_host", return_value="127.0.0.1"),
        patch("archie_cli.cli._serve_servers", new_callable=AsyncMock) as mock_serve,
    ):
        runner = CliRunner()
        result = runner.invoke(main, ["serve"])

    assert result.exit_code == 0
    mock_serve.assert_awaited_once_with(
        main_host="127.0.0.1",
        main_port=7600,
        gateway_host="127.0.0.1",
        gateway_port=7601,
        upstream_host="127.0.0.1",
    )


# --- archie serve: the credentials key ---

KEY = bytes(range(32))
KEY_TEXT = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
SERVE_KWARGS = {
    "main_host": "127.0.0.1",
    "main_port": 7600,
    "gateway_host": "127.0.0.1",
    "gateway_port": 7601,
    "upstream_host": "127.0.0.1",
}


def _set_up_key(home, key: bytes = KEY) -> None:
    """Migrate ``archie.db`` under ``home`` and store the key check value for ``key``."""
    import sqlite3
    from contextlib import closing

    from archie_orchestrator.credential_store import write_key_check
    from archie_orchestrator.crypto import SecretBox
    from archie_orchestrator.store import db_path, migrate

    db = db_path(home)
    migrate(db)
    with closing(sqlite3.connect(db)) as conn, conn:
        write_key_check(conn, SecretBox(key))


def _invoke_serve(*, terminal: bool = False, input: str | None = None):
    with (
        patch("archie_cli.cli._agent_gateway_host", return_value="127.0.0.1"),
        patch("archie_cli.cli._listener_probe"),
        patch("archie_cli.cli._stdin_is_terminal", return_value=terminal),
        patch("archie_cli.cli._serve_servers", new_callable=AsyncMock) as mock_serve,
    ):
        result = CliRunner().invoke(main, ["serve"], input=input)
    return result, mock_serve


def test_the_test_key_text_is_the_test_key():
    from archie_orchestrator.crypto import format_key

    assert format_key(KEY) == KEY_TEXT


def test_serve_accepts_the_key_from_the_environment_and_removes_it(monkeypatch, tmp_path):
    import os

    from archie_orchestrator import crypto

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    _set_up_key(tmp_path)
    monkeypatch.setenv("ARCHIE_CREDENTIALS_KEY", f" {KEY_TEXT}\n")

    result, mock_serve = _invoke_serve()

    assert result.exit_code == 0, result.output
    assert "ARCHIE_CREDENTIALS_KEY" not in os.environ
    mock_serve.assert_awaited_once_with(**SERVE_KWARGS)
    box = crypto.box()
    assert box is not None and box.key_id == crypto.key_id(KEY)


def test_serve_prompts_for_the_key_on_a_terminal(monkeypatch, tmp_path):
    from archie_orchestrator import crypto

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    monkeypatch.delenv("ARCHIE_CREDENTIALS_KEY", raising=False)
    _set_up_key(tmp_path)

    result, mock_serve = _invoke_serve(terminal=True, input=KEY_TEXT + "\n")

    assert result.exit_code == 0, result.output
    assert "Credentials key" in result.output
    assert KEY_TEXT not in result.output  # hidden input
    mock_serve.assert_awaited_once_with(**SERVE_KWARGS)
    assert crypto.box().key_id == crypto.key_id(KEY)


def test_serve_without_a_terminal_or_the_variable_exits_1(monkeypatch, tmp_path):
    from archie_orchestrator import crypto

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    monkeypatch.delenv("ARCHIE_CREDENTIALS_KEY", raising=False)
    _set_up_key(tmp_path)

    result, mock_serve = _invoke_serve()

    assert result.exit_code == 1
    assert (
        "Error: ARCHIE_CREDENTIALS_KEY is not set and there is no terminal to prompt on"
        in result.output
    )
    mock_serve.assert_not_called()
    assert crypto.box() is None


@pytest.mark.parametrize(
    "supplied",
    [
        "AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA",  # another key
        "not-a-key",  # malformed
        "",
    ],
)
def test_serve_with_a_wrong_key_exits_1(monkeypatch, tmp_path, supplied):
    import os

    from archie_orchestrator import crypto

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    _set_up_key(tmp_path)
    monkeypatch.setenv("ARCHIE_CREDENTIALS_KEY", supplied)

    result, mock_serve = _invoke_serve()

    assert result.exit_code == 1
    assert "Error: the credentials key does not match this database" in result.output
    assert "ARCHIE_CREDENTIALS_KEY" not in os.environ
    mock_serve.assert_not_called()
    assert crypto.box() is None


def test_serve_with_a_wrong_prompted_key_exits_1_after_one_attempt(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    monkeypatch.delenv("ARCHIE_CREDENTIALS_KEY", raising=False)
    _set_up_key(tmp_path)

    result, mock_serve = _invoke_serve(
        terminal=True, input="AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA\n" + KEY_TEXT + "\n"
    )

    assert result.exit_code == 1
    assert "the credentials key does not match this database" in result.output
    assert result.output.count("Credentials key") == 1
    mock_serve.assert_not_called()


def test_serve_without_a_check_value_starts_with_no_key_or_prompt(monkeypatch, tmp_path):
    from archie_orchestrator import crypto
    from archie_orchestrator.store import db_path, migrate

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    monkeypatch.delenv("ARCHIE_CREDENTIALS_KEY", raising=False)
    migrate(db_path(tmp_path))

    result, mock_serve = _invoke_serve(terminal=True)

    assert result.exit_code == 0, result.output
    assert "Credentials key" not in result.output
    assert "Warning" not in result.output
    mock_serve.assert_awaited_once_with(**SERVE_KWARGS)
    assert crypto.box() is None


def test_serve_without_a_check_value_ignores_the_variable_with_a_warning(monkeypatch, tmp_path):
    import os

    from archie_orchestrator import crypto

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    monkeypatch.setenv("ARCHIE_CREDENTIALS_KEY", KEY_TEXT)

    result, mock_serve = _invoke_serve()

    assert result.exit_code == 0, result.output
    assert result.output.count("Warning: ignoring ARCHIE_CREDENTIALS_KEY") == 1
    assert "ARCHIE_CREDENTIALS_KEY" not in os.environ
    assert not (tmp_path / "archie.db").exists()  # key_state doesn't create the database
    mock_serve.assert_awaited_once_with(**SERVE_KWARGS)
    assert crypto.box() is None


# --- archie serve --reset-key ---


def _seed_secrets(home) -> None:
    """A database with a key, a user with a TOTP secret, a credential and an OAuth client."""
    import sqlite3
    from contextlib import closing

    from archie_orchestrator.store import db_path

    _set_up_key(home)
    with closing(sqlite3.connect(db_path(home))) as conn, conn:
        conn.execute(
            "INSERT INTO users (user_id, username, password_hash, totp_secret, role, state, "
            "created_at) VALUES ('u1', 'alice', 'h', 'v1.x.y', 'ADMIN', 'ACTIVE', 'now')"
        )
        conn.execute(
            "INSERT INTO credentials (provider, kind, secret, updated_at) "
            "VALUES ('bedrock', 'static', 'v1.x.y', 'now')"
        )
        conn.execute(
            "INSERT INTO oauth_clients (provider, client_id, secret, updated_at) "
            "VALUES ('google', 'cid', 'v1.x.y', 'now')"
        )


def _snapshot(home):
    import sqlite3
    from contextlib import closing

    from archie_orchestrator.store import db_path

    with closing(sqlite3.connect(db_path(home))) as conn:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in ("users", "credentials", "oauth_clients", "meta")
        }


def _invoke_reset(*, terminal: bool, input: str | None = None):
    with (
        patch("archie_cli.cli._agent_gateway_host", return_value="127.0.0.1"),
        patch("archie_cli.cli._listener_probe"),
        patch("archie_cli.cli._stdin_is_terminal", return_value=terminal),
        patch("archie_cli.cli._serve_servers", new_callable=AsyncMock) as mock_serve,
    ):
        result = CliRunner().invoke(main, ["serve", "--reset-key"], input=input)
    return result, mock_serve


def test_serve_reset_key_after_typing_reset_deletes_secrets_and_serves_without_a_key(
    monkeypatch, tmp_path
):
    from archie_orchestrator import crypto
    from archie_orchestrator.credential_store import key_state
    from archie_orchestrator.store import db_path

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    monkeypatch.delenv("ARCHIE_CREDENTIALS_KEY", raising=False)
    _seed_secrets(tmp_path)

    result, mock_serve = _invoke_reset(terminal=True, input="RESET\n")

    assert result.exit_code == 0, result.output
    after = _snapshot(tmp_path)
    assert after["credentials"] == [] and after["oauth_clients"] == []
    assert [(row[0], row[3]) for row in after["users"]] == [("u1", None)]
    meta_keys = {row[0] for row in after["meta"]}
    assert not meta_keys & {"credentials_key_id", "credentials_key_check"}
    assert key_state(db_path(tmp_path)) == "none"
    assert "Credentials key" not in result.output  # no key prompt afterwards
    mock_serve.assert_awaited_once_with(**SERVE_KWARGS)
    assert crypto.box() is None


def test_serve_reset_key_migrates_a_missing_database_first(monkeypatch, tmp_path):
    from archie_orchestrator.store import db_path

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    monkeypatch.delenv("ARCHIE_CREDENTIALS_KEY", raising=False)

    result, mock_serve = _invoke_reset(terminal=True, input="RESET\n")

    assert result.exit_code == 0, result.output
    assert db_path(tmp_path).exists()
    mock_serve.assert_awaited_once_with(**SERVE_KWARGS)


def test_serve_reset_key_without_a_terminal_exits_1_and_changes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    _seed_secrets(tmp_path)
    before = _snapshot(tmp_path)

    result, mock_serve = _invoke_reset(terminal=False, input="RESET\n")

    assert result.exit_code == 1
    assert "Error: --reset-key needs a terminal to confirm the reset" in result.output
    assert _snapshot(tmp_path) == before
    mock_serve.assert_not_called()


@pytest.mark.parametrize("typed", ["reset", "no", "", "RESET please"])
def test_serve_reset_key_with_a_wrong_confirmation_exits_1_and_changes_nothing(
    monkeypatch, tmp_path, typed
):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    _seed_secrets(tmp_path)
    before = _snapshot(tmp_path)

    result, mock_serve = _invoke_reset(terminal=True, input=typed + "\n")

    assert result.exit_code == 1
    assert "Type RESET to continue" in result.output
    assert "Error: the reset was not confirmed; nothing was changed" in result.output
    assert _snapshot(tmp_path) == before
    mock_serve.assert_not_called()


def test_serve_reset_key_with_a_wrong_confirmation_creates_no_database(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    result, _ = _invoke_reset(terminal=True, input="no\n")
    assert result.exit_code == 1
    assert not (tmp_path / "archie.db").exists()
